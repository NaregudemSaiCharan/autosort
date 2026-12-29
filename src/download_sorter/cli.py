"""Command-line interface for Download Sorter."""

from __future__ import annotations

import argparse
import sys
from collections import deque
from pathlib import Path

from .autostart import disable_autostart, enable_autostart, get_autostart_status
from .config import DEFAULT_INTERVAL_SECONDS, load_config, save_settings
from .daemon import (
    DownloadSorterDaemon,
    configure_logging,
    read_pid,
    start_background_process,
    stop_background_process,
)
from .organizer import sort_downloads


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="Target folder to organize (default: ~/Downloads).",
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
        help="Directory for PID and log files (default: ~/.local/state/download-sorter).",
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
        prog="download-sorter",
        description="Sort downloaded files into category subfolders every hour.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_once_p = subparsers.add_parser("run-once", help="Sort files once and exit.")
    _add_common_args(run_once_p)

    start_p = subparsers.add_parser("start", help="Run the hourly daemon.")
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

    status_p = subparsers.add_parser("status", help="Show background daemon status.")
    status_p.add_argument("--state-dir", type=Path, default=None)

    logs_p = subparsers.add_parser("logs", help="Display recent log lines.")
    logs_p.add_argument("--state-dir", type=Path, default=None)
    logs_p.add_argument("--lines", "-n", type=int, default=30, help="Number of lines to show.")

    gui_p = subparsers.add_parser("gui", help="Launch the Tkinter desktop application.")
    gui_p.add_argument("--dir", type=Path, default=None, help="Target folder (default: ~/Downloads).")
    gui_p.add_argument("--config", type=Path, default=None, help="Path to custom rules.json file.")
    gui_p.add_argument("--state-dir", type=Path, default=None, help="Directory for PID and log files.")
    gui_p.add_argument(
        "--interval",
        type=int,
        default=None,
        help=f"Default interval in seconds (default: saved setting or {DEFAULT_INTERVAL_SECONDS}).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "gui":
        from .gui import launch_gui

        try:
            return launch_gui(
                target_dir=args.dir,
                config_path=args.config,
                state_dir=args.state_dir,
                interval_seconds=args.interval,
            )
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if args.command == "run-once":
        config = load_config(
            config_path=args.config,
            target_dir=args.dir,
            state_dir=args.state_dir,
            use_saved_settings=True,
        )
        configure_logging(config.log_file, verbose=args.verbose, to_console=True)
        report = sort_downloads(config, dry_run=args.dry_run)
        print(report.summary(dry_run=args.dry_run))
        return 1 if report.errors else 0

    if args.command == "enable":
        config = load_config(
            config_path=args.config,
            target_dir=args.dir,
            interval_seconds=args.interval,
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
            f"Watching: {config.target_dir} every {config.interval_seconds}s\n"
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
            target_dir=args.dir,
            interval_seconds=args.interval,
            state_dir=args.state_dir,
            use_saved_settings=True,
        )
        if args.dir is not None or args.interval is not None or args.config is not None:
            save_settings(config, config_path=args.config, dry_run=args.dry_run)
        if args.background:
            try:
                pid = start_background_process(
                    config,
                    config_path=args.config,
                    dry_run=args.dry_run,
                )
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            print(
                f"Download sorter started in background (PID {pid}).\n"
                f"Watching: {config.target_dir} every {config.interval_seconds}s\n"
                f"Log file: {config.log_file}"
            )
            return 0

        configure_logging(
            config.log_file,
            verbose=args.verbose,
            to_console=not args.no_console,
        )
        daemon = DownloadSorterDaemon(config, dry_run=args.dry_run)
        daemon.run_forever()
        return 0

    config = load_config(state_dir=args.state_dir)

    if args.command == "stop":
        stopped = stop_background_process(config.pid_file)
        if stopped:
            print("Stopped download sorter daemon.")
            return 0
        print("Download sorter daemon is not running.")
        return 0

    if args.command == "status":
        config = load_config(state_dir=args.state_dir, use_saved_settings=True)
        pid = read_pid(config.pid_file)
        auto = get_autostart_status()
        if pid is not None:
            print(f"RUNNING (PID {pid})")
        else:
            print("STOPPED")
        print(f"Auto-start on boot/login: {'ENABLED' if auto.enabled else 'DISABLED'} ({auto.mechanism})")
        if auto.detail:
            print(f"Auto-start detail: {auto.detail}")
        print(f"Watching: {config.target_dir} every {config.interval_seconds}s")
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
