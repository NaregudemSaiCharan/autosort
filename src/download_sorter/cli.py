"""Command-line interface for AutoSort (launches GUI when invoked with no arguments)."""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections import deque
from pathlib import Path

from . import APP_NAME, __version__
from .autostart import disable_autostart, enable_autostart, get_autostart_status
from .config import (
    DEFAULT_INTERVAL_SECONDS,
    DUPLICATE_MODES,
    SORT_MODES,
    FolderRule,
    export_profile,
    import_profile,
    load_config,
    save_settings,
)
from .daemon import (
    DownloadSorterDaemon,
    configure_logging,
    read_pid,
    start_background_process,
    stop_background_process,
)
from .history import clean_empty_folders, load_history, load_stats, undo_batch
from .organizer import sort_all_folders
from .runtime import ensure_safe_streams


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dir",
        dest="dirs",
        action="append",
        type=Path,
        default=None,
        help="Target folder to organize (repeatable for multiple folders; default: saved list or ~/Downloads).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to custom rules.json file.",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help="Directory for settings, history, PID, and log files.",
    )
    parser.add_argument(
        "--duplicates",
        choices=DUPLICATE_MODES,
        default=None,
        help="How to handle identical files on name collision.",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        default=None,
        help="Send a desktop notification when files are sorted.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without creating folders or moving files.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autosort",
        description=f"{APP_NAME} — automatically organize selected folders into category/date subfolders.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{APP_NAME} {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_once_p = subparsers.add_parser("run-once", help="Sort enabled folders once and exit.")
    _add_common_args(run_once_p)

    start_p = subparsers.add_parser("start", help="Run the background sorting daemon.")
    _add_common_args(start_p)
    start_p.add_argument(
        "--interval",
        type=int,
        default=None,
        help=f"Interval between sorts in seconds (default: saved setting or {DEFAULT_INTERVAL_SECONDS}).",
    )
    start_p.add_argument(
        "--background",
        "-d",
        action="store_true",
        help="Launch detached in the background.",
    )
    start_p.add_argument(
        "--use-saved-settings",
        action="store_true",
        help="Reload selected folders and options dynamically from settings.json.",
    )
    start_p.add_argument(
        "--no-console",
        action="store_true",
        help=argparse.SUPPRESS,
    )

    enable_p = subparsers.add_parser(
        "enable",
        help="One-time setup: enable auto-start on boot/login and start immediately.",
    )
    _add_common_args(enable_p)
    enable_p.add_argument(
        "--interval",
        type=int,
        default=None,
        help=f"Interval between sorts in seconds (default: saved setting or {DEFAULT_INTERVAL_SECONDS}).",
    )

    disable_p = subparsers.add_parser(
        "disable",
        help="Disable auto-start on boot/login and stop the daemon.",
    )
    disable_p.add_argument("--state-dir", type=Path, default=None)

    stop_p = subparsers.add_parser("stop", help="Stop the background daemon.")
    stop_p.add_argument("--state-dir", type=Path, default=None)

    status_p = subparsers.add_parser("status", help="Show daemon, auto-start, folders, and stats.")
    status_p.add_argument("--state-dir", type=Path, default=None)

    logs_p = subparsers.add_parser("logs", help="Display recent log lines.")
    logs_p.add_argument("--state-dir", type=Path, default=None)
    logs_p.add_argument("--lines", "-n", type=int, default=30, help="Number of lines to show.")

    # Multi-folder management
    folders_p = subparsers.add_parser("folders", help="Manage selected folders to organize.")
    folders_sub = folders_p.add_subparsers(dest="folders_action", required=True)

    f_list = folders_sub.add_parser("list", help="List configured folders.")
    f_list.add_argument("--state-dir", type=Path, default=None)

    f_add = folders_sub.add_parser("add", help="Add (or update) a folder to watch.")
    f_add.add_argument("path", type=Path, help="Folder path to add.")
    f_add.add_argument("--label", default="", help="Optional friendly display label.")
    f_add.add_argument("--mode", choices=SORT_MODES, default="category", help="Folder sort mode.")
    f_add.add_argument("--dest", type=Path, default=None, help="Optional destination folder (default: sort in-place).")
    f_add.add_argument("--ignore", action="append", default=[], help="Extra ignore glob pattern (repeatable).")
    f_add.add_argument("--min-age", type=int, default=None, help="Optional per-folder min file age in seconds.")
    f_add.add_argument("--disabled", action="store_true", help="Add folder in disabled state.")
    f_add.add_argument("--state-dir", type=Path, default=None)

    for act_name, act_help in (
        ("remove", "Remove a folder from the watch list."),
        ("enable", "Enable watching for a folder."),
        ("disable", "Pause watching for a folder."),
    ):
        act_p = folders_sub.add_parser(act_name, help=act_help)
        act_p.add_argument("path", type=Path, help="Folder path.")
        act_p.add_argument("--state-dir", type=Path, default=None)

    # History & Undo
    hist_p = subparsers.add_parser("history", help="Show recent sorting batches.")
    hist_p.add_argument("--state-dir", type=Path, default=None)
    hist_p.add_argument("--limit", "-n", type=int, default=10, help="Maximum batches to display.")

    undo_p = subparsers.add_parser("undo", help="Undo the last sorting batch (or a specific batch ID).")
    undo_p.add_argument("--state-dir", type=Path, default=None)
    undo_p.add_argument("--batch", default=None, help="Specific batch ID from 'history'.")
    undo_p.add_argument("--dry-run", action="store_true", help="Preview undo without moving files.")

    # Maintenance & backups
    clean_p = subparsers.add_parser("clean-empty", help="Remove empty subfolders inside watched folders.")
    clean_p.add_argument("--state-dir", type=Path, default=None)
    clean_p.add_argument("--dir", dest="dirs", action="append", type=Path, default=None)
    clean_p.add_argument("--dry-run", action="store_true")

    export_p = subparsers.add_parser("export-config", help="Export folders, settings, and rules to a JSON backup.")
    export_p.add_argument("output", type=Path)
    export_p.add_argument("--state-dir", type=Path, default=None)
    export_p.add_argument("--config", type=Path, default=None)

    import_p = subparsers.add_parser("import-config", help="Import folders, settings, and rules from a JSON backup.")
    import_p.add_argument("input", type=Path)
    import_p.add_argument("--state-dir", type=Path, default=None)
    import_p.add_argument("--config", type=Path, default=None)

    gui_p = subparsers.add_parser("gui", help="Launch the desktop application.")
    gui_p.add_argument("--dir", dest="dirs", action="append", type=Path, default=None, help="Target folder(s).")
    gui_p.add_argument("--config", type=Path, default=None, help="Path to custom rules.json file.")
    gui_p.add_argument("--state-dir", type=Path, default=None, help="Directory for state and log files.")
    gui_p.add_argument(
        "--interval",
        type=int,
        default=None,
        help=f"Default interval in seconds (default: saved setting or {DEFAULT_INTERVAL_SECONDS}).",
    )

    return parser


def _format_ts(ts: float | None) -> str:
    if not ts:
        return "Never"
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _handle_folders_command(args: argparse.Namespace) -> int:
    cfg = load_config(state_dir=args.state_dir, use_saved_settings=True)
    current = list(cfg.folders or ())

    if args.folders_action == "list":
        if not current:
            print("No folders configured. Use 'autosort folders add <path>'.")
            return 0
        for idx, folder in enumerate(current, start=1):
            state = "ON " if folder.enabled else "OFF"
            exists = "OK" if folder.path.exists() else "MISSING"
            dest = f" -> {folder.destination_dir}" if folder.destination_dir else ""
            print(f"{idx}. [{state}] {folder.display_label} ({folder.sort_mode}) [{exists}]: {folder.path}{dest}")
        return 0

    target = args.path.expanduser().resolve()

    if args.folders_action == "add":
        new_rule = FolderRule(
            path=target,
            enabled=not args.disabled,
            label=args.label,
            sort_mode=args.mode,
            destination_dir=args.dest,
            ignore_patterns=tuple(args.ignore or ()),
            min_file_age_seconds=args.min_age,
        )
        updated = [f for f in current if f.path != target]
        updated.append(new_rule)
        new_cfg = load_config(folders=updated, state_dir=cfg.state_dir, use_saved_settings=True)
        save_settings(new_cfg)
        print(f"Saved folder: {new_rule.display_label} -> {new_rule.path} (mode={new_rule.sort_mode}, enabled={new_rule.enabled})")
        return 0

    if args.folders_action == "remove":
        updated = [f for f in current if f.path != target]
        if len(updated) == len(current):
            print(f"Folder not found in list: {target}", file=sys.stderr)
            return 1
        new_cfg = load_config(folders=updated, state_dir=cfg.state_dir, use_saved_settings=True)
        save_settings(new_cfg)
        print(f"Removed folder: {target}")
        return 0

    want_enabled = args.folders_action == "enable"
    found = False
    updated_list: list[FolderRule] = []
    for folder in current:
        if folder.path == target:
            found = True
            updated_list.append(
                FolderRule(
                    path=folder.path,
                    enabled=want_enabled,
                    label=folder.label,
                    sort_mode=folder.sort_mode,
                    destination_dir=folder.destination_dir,
                    ignore_patterns=folder.ignore_patterns,
                    min_file_age_seconds=folder.min_file_age_seconds,
                )
            )
        else:
            updated_list.append(folder)
    if not found:
        print(f"Folder not found in list: {target}", file=sys.stderr)
        return 1
    new_cfg = load_config(folders=updated_list, state_dir=cfg.state_dir, use_saved_settings=True)
    save_settings(new_cfg)
    print(f"{'Enabled' if want_enabled else 'Disabled'} folder: {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ensure_safe_streams()
    raw_args = sys.argv[1:] if argv is None else argv

    # Double-clicking the standalone executable (no arguments) opens the desktop UI.
    if not raw_args:
        from .gui import launch_gui

        try:
            return launch_gui()
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    parser = build_parser()
    args = parser.parse_args(raw_args)

    if args.command == "gui":
        from .gui import launch_gui

        try:
            return launch_gui(
                target_dirs=args.dirs,
                config_path=args.config,
                state_dir=args.state_dir,
                interval_seconds=args.interval,
            )
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if args.command == "folders":
        return _handle_folders_command(args)

    if args.command == "run-once":
        config = load_config(
            config_path=args.config,
            target_dirs=args.dirs,
            duplicate_mode=args.duplicates,
            notify_on_sort=args.notify,
            state_dir=args.state_dir,
            use_saved_settings=True,
        )
        configure_logging(config.log_file, verbose=args.verbose, to_console=True)
        report = sort_all_folders(config, dry_run=args.dry_run)
        print(report.summary(dry_run=args.dry_run))
        return 1 if report.errors else 0

    if args.command == "enable":
        config = load_config(
            config_path=args.config,
            target_dirs=args.dirs,
            interval_seconds=args.interval,
            duplicate_mode=args.duplicates,
            notify_on_sort=args.notify,
            state_dir=args.state_dir,
            use_saved_settings=True,
        )
        try:
            auto = enable_autostart(config, config_path=args.config, dry_run=args.dry_run)
        except Exception as exc:
            print(f"Failed to enable auto-start: {exc}", file=sys.stderr)
            return 1
        print(
            f"Auto-start ENABLED ({auto.mechanism}).\n"
            f"Detail:   {auto.detail}\n"
            f"Watching: {len(config.enabled_folders())} active folder(s) every {config.interval_seconds}s\n"
            f"Log file: {config.log_file}"
        )
        if auto.location is not None:
            print(f"Unit:     {auto.location}")
        return 0

    if args.command == "disable":
        auto = disable_autostart(state_dir=args.state_dir)
        print(f"Auto-start DISABLED ({auto.mechanism}). {auto.detail}")
        return 0

    if args.command == "start":
        config = load_config(
            config_path=args.config,
            target_dirs=args.dirs,
            interval_seconds=args.interval,
            duplicate_mode=args.duplicates,
            notify_on_sort=args.notify,
            state_dir=args.state_dir,
            use_saved_settings=True,
        )
        if (
            args.dirs is not None
            or args.interval is not None
            or args.config is not None
            or args.duplicates is not None
            or args.notify is not None
        ):
            save_settings(config, config_path=args.config, dry_run=args.dry_run)
        if args.background:
            try:
                pid = start_background_process(
                    config,
                    config_path=args.config,
                    dry_run=args.dry_run,
                    use_saved_settings=args.use_saved_settings or not args.dirs,
                )
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            print(
                f"{APP_NAME} started in background (PID {pid}).\n"
                f"Watching: {len(config.enabled_folders())} active folder(s) every {config.interval_seconds}s\n"
                f"Log file: {config.log_file}"
            )
            return 0

        configure_logging(
            config.log_file,
            verbose=args.verbose,
            to_console=not args.no_console,
        )
        daemon = DownloadSorterDaemon(
            config,
            dry_run=args.dry_run,
            use_saved_settings=args.use_saved_settings,
            config_path=args.config,
        )
        daemon.run_forever()
        return 0

    if args.command == "history":
        config = load_config(state_dir=args.state_dir, use_saved_settings=True)
        batches = load_history(config.history_file)[: max(1, args.limit)]
        if not batches:
            print("No sort history recorded yet.")
            return 0
        for batch in batches:
            print(
                f"[{batch.batch_id}] {_format_ts(batch.timestamp)} — "
                f"moved={batch.moved_count}, duplicates={batch.duplicate_count}, "
                f"folders={len(batch.folder_paths)}"
            )
        return 0

    if args.command == "undo":
        config = load_config(state_dir=args.state_dir, use_saved_settings=True)
        report = undo_batch(config.history_file, batch_id=args.batch, dry_run=args.dry_run)
        print(report.summary(dry_run=args.dry_run))
        for path, msg in report.errors:
            print(f"ERROR: {path}: {msg}", file=sys.stderr)
        return 1 if report.errors else 0

    if args.command == "clean-empty":
        config = load_config(
            target_dirs=args.dirs,
            state_dir=args.state_dir,
            use_saved_settings=True,
        )
        roots = [f.effective_destination for f in (config.folders or ())]
        removed = clean_empty_folders(roots, dry_run=args.dry_run)
        prefix = "[DRY RUN] " if args.dry_run else ""
        print(f"{prefix}Removed {len(removed)} empty subfolder(s).")
        for path in removed:
            print(f"  {path}")
        return 0

    if args.command == "export-config":
        config = load_config(config_path=args.config, state_dir=args.state_dir, use_saved_settings=True)
        out = export_profile(args.output, config, rules_path=args.config)
        print(f"Exported backup to: {out}")
        return 0

    if args.command == "import-config":
        cfg = import_profile(args.input, state_dir=args.state_dir, rules_path=args.config)
        print(f"Imported backup: {len(cfg.folders or ())} folder(s), interval={cfg.interval_seconds}s")
        return 0

    config = load_config(state_dir=args.state_dir, use_saved_settings=True)

    if args.command == "stop":
        stopped = stop_background_process(config.pid_file)
        if stopped:
            print(f"Stopped {APP_NAME} daemon.")
            return 0
        print(f"{APP_NAME} daemon is not running.")
        return 0

    if args.command == "status":
        pid = read_pid(config.pid_file)
        auto = get_autostart_status()
        stats = load_stats(config.stats_file)
        print(f"RUNNING (PID {pid})" if pid is not None else "STOPPED")
        print(f"Auto-start on boot/login: {'ENABLED' if auto.enabled else 'DISABLED'} ({auto.mechanism})")
        if auto.detail:
            print(f"Auto-start detail: {auto.detail}")
        print(f"Interval: {config.interval_seconds}s | Duplicates: {config.duplicate_mode} | Notify: {config.notify_on_sort}")
        print(f"Lifetime sorted: {stats.total_moved} moved, {stats.total_duplicates} duplicates | Last run: {_format_ts(stats.last_sort_timestamp)}")
        if pid is not None and stats.next_run_timestamp:
            print(f"Next run: {_format_ts(stats.next_run_timestamp)}")
        print(f"Folders ({len(config.enabled_folders())} active / {len(config.folders or ())} total):")
        for folder in config.folders or ():
            flag = "ON " if folder.enabled else "OFF"
            print(f"  [{flag}] {folder.display_label} ({folder.sort_mode}): {folder.path}")
        print(f"Log file: {config.log_file}")
        return 0

    if args.command == "logs":
        if not config.log_file.is_file():
            print(f"No log file yet at {config.log_file}")
            return 0
        with config.log_file.open("r", encoding="utf-8") as fh:
            tail = deque(fh, maxlen=max(1, args.lines))
        print("".join(tail), end="")
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2
