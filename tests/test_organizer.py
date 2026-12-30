"""Unit tests for AutoSort (core engine, multi-folder, history/undo, rules, CLI, packaging)."""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from download_sorter import __version__  # noqa: E402
from download_sorter.autostart import (  # noqa: E402
    render_launchd_plist,
    render_systemd_unit,
    render_windows_register_script,
    render_xdg_desktop,
)
from download_sorter.cli import build_parser, main as cli_main  # noqa: E402
from download_sorter.config import (  # noqa: E402
    FolderRule,
    export_profile,
    get_default_state_dir,
    import_profile,
    load_config,
    load_raw_rules,
    reset_rules_to_default,
    save_rules,
    save_settings,
)
from download_sorter.daemon import DownloadSorterDaemon, is_pid_running, read_pid  # noqa: E402
from download_sorter.gui import _format_countdown, _format_timestamp, _parse_csv  # noqa: E402
from download_sorter.history import (  # noqa: E402
    clean_empty_folders,
    load_history,
    load_stats,
    undo_batch,
)
from download_sorter.organizer import (  # noqa: E402
    sanitize_folder_name,
    sort_all_folders,
    sort_downloads,
    unique_destination,
)
from download_sorter.runtime import build_self_command, clean_subprocess_env  # noqa: E402


class TestOrganizer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.downloads = self.tmp_dir / "Downloads"
        self.downloads.mkdir()
        self.desktop = self.tmp_dir / "Desktop"
        self.desktop.mkdir()
        self.state_dir = self.tmp_dir / "state"

    def tearDown(self) -> None:
        logger = logging.getLogger("download_sorter")
        for handler in list(logger.handlers):
            try:
                handler.close()
            except OSError:
                pass
            logger.removeHandler(handler)
        self._tmp.cleanup()

    def _create_file(
        self,
        name: str,
        content: str = "data",
        age_seconds: float = 60.0,
        base_dir: Path | None = None,
        mtime: float | None = None,
    ) -> Path:
        root = base_dir if base_dir is not None else self.downloads
        path = root / name
        path.write_text(content, encoding="utf-8")
        ts = mtime if mtime is not None else (time.time() - age_seconds)
        os.utime(path, (ts, ts))
        return path

    def test_sorts_files_and_creates_subfolders(self) -> None:
        self._create_file("photo.JPG")
        self._create_file("report.pdf")
        self._create_file("archive.tar.gz")
        self._create_file("script.py")
        self._create_file("mystery.xyz123")

        cfg = load_config(target_dir=self.downloads, state_dir=self.state_dir)
        report = sort_downloads(cfg)

        self.assertEqual(len(report.errors), 0)
        self.assertEqual(len(report.moved), 5)
        self.assertTrue((self.downloads / "Images" / "photo.JPG").is_file())
        self.assertTrue((self.downloads / "Documents" / "report.pdf").is_file())
        self.assertTrue((self.downloads / "Archives" / "archive.tar.gz").is_file())
        self.assertTrue((self.downloads / "Code" / "script.py").is_file())
        self.assertTrue((self.downloads / "Other" / "mystery.xyz123").is_file())

    def test_skips_folders_hidden_temp_and_lock_files(self) -> None:
        subfolder = self.downloads / "MyProject"
        subfolder.mkdir()
        nested = subfolder / "notes.txt"
        nested.write_text("keep me", encoding="utf-8")

        self._create_file(".hidden.txt")
        self._create_file("movie.mp4.crdownload")
        self._create_file("archive.zip.part")
        self._create_file("fresh.pdf", age_seconds=0.0)
        self._create_file("~$budget.docx")
        self._create_file(".~lock.plan.ods#")
        self._create_file("thumbs.db")

        cfg = load_config(target_dir=self.downloads, state_dir=self.state_dir)
        report = sort_downloads(cfg)

        self.assertEqual(len(report.moved), 0)
        self.assertTrue(nested.is_file())
        self.assertTrue((self.downloads / ".hidden.txt").is_file())
        self.assertTrue((self.downloads / "movie.mp4.crdownload").is_file())
        self.assertTrue((self.downloads / "archive.zip.part").is_file())
        self.assertTrue((self.downloads / "fresh.pdf").is_file())
        self.assertTrue((self.downloads / "~$budget.docx").is_file())
        self.assertTrue((self.downloads / ".~lock.plan.ods#").is_file())
        self.assertTrue((self.downloads / "thumbs.db").is_file())

    def test_handles_filename_collisions(self) -> None:
        images_dir = self.downloads / "Images"
        images_dir.mkdir()
        (images_dir / "cat.png").write_text("existing", encoding="utf-8")
        self._create_file("cat.png", content="new")

        cfg = load_config(target_dir=self.downloads, state_dir=self.state_dir)
        report = sort_downloads(cfg)

        self.assertEqual(len(report.moved), 1)
        self.assertEqual((images_dir / "cat.png").read_text(encoding="utf-8"), "existing")
        self.assertEqual((images_dir / "cat (1).png").read_text(encoding="utf-8"), "new")

    def test_dry_run_makes_no_changes_or_history(self) -> None:
        self._create_file("song.mp3")

        cfg = load_config(target_dir=self.downloads, state_dir=self.state_dir)
        report = sort_downloads(cfg, dry_run=True)

        self.assertEqual(len(report.moved), 1)
        self.assertEqual(len(report.created_folders), 1)
        self.assertTrue((self.downloads / "song.mp3").is_file())
        self.assertFalse((self.downloads / "Audio").exists())
        self.assertFalse(cfg.history_file.exists())
        self.assertFalse(cfg.stats_file.exists())

    def test_multi_folder_enabled_disabled_and_error_isolation(self) -> None:
        missing = self.tmp_dir / "MissingDrive"
        self._create_file("a.jpg", base_dir=self.downloads)
        self._create_file("b.pdf", base_dir=self.desktop)
        paused_dir = self.tmp_dir / "Paused"
        paused_dir.mkdir()
        self._create_file("keep.txt", base_dir=paused_dir)

        folders = [
            FolderRule(path=missing, enabled=True, label="Missing"),
            FolderRule(path=self.downloads, enabled=True, label="Downloads"),
            FolderRule(path=self.desktop, enabled=True, label="Desktop"),
            FolderRule(path=paused_dir, enabled=False, label="Paused"),
        ]
        cfg = load_config(folders=folders, state_dir=self.state_dir)
        report = sort_all_folders(cfg)

        self.assertEqual(len(report.errors), 1)
        self.assertEqual(len(report.moved), 2)
        self.assertTrue((self.downloads / "Images" / "a.jpg").is_file())
        self.assertTrue((self.desktop / "Documents" / "b.pdf").is_file())
        self.assertTrue((paused_dir / "keep.txt").is_file())

    def test_folder_modes_destination_and_per_folder_filters(self) -> None:
        fixed_ts = dt.datetime(2025, 3, 15, 10, 30, 0).timestamp()
        dest_root = self.tmp_dir / "SortedOut"

        self._create_file("pic.png", mtime=fixed_ts, base_dir=self.downloads)
        self._create_file("keep_me.png", mtime=fixed_ts, base_dir=self.downloads)
        self._create_file("notes.md", mtime=fixed_ts, base_dir=self.desktop)

        folders = [
            FolderRule(
                path=self.downloads,
                sort_mode="date",
                ignore_patterns=("keep_*",),
            ),
            FolderRule(
                path=self.desktop,
                sort_mode="category_date",
                destination_dir=dest_root,
            ),
        ]
        cfg = load_config(folders=folders, state_dir=self.state_dir)
        report = sort_all_folders(cfg)

        self.assertEqual(len(report.errors), 0)
        self.assertTrue((self.downloads / "2025" / "03" / "pic.png").is_file())
        self.assertTrue((self.downloads / "keep_me.png").is_file())
        self.assertTrue((dest_root / "Documents" / "2025-03" / "notes.md").is_file())

    def test_duplicate_skip_and_duplicates_folder(self) -> None:
        docs = self.downloads / "Documents"
        docs.mkdir()
        (docs / "same.txt").write_text("identical-bytes", encoding="utf-8")
        (docs / "diff.txt").write_text("old-content", encoding="utf-8")

        self._create_file("same.txt", content="identical-bytes")
        self._create_file("diff.txt", content="new-content")

        cfg_skip = load_config(target_dir=self.downloads, duplicate_mode="skip", state_dir=self.state_dir)
        report_skip = sort_downloads(cfg_skip)
        self.assertTrue((self.downloads / "same.txt").is_file())
        self.assertTrue((docs / "diff (1).txt").is_file())
        self.assertEqual(len(report_skip.moved), 1)
        self.assertTrue(any(item.action == "duplicate_skip" for item in report_skip.items))

        cfg_dup = load_config(
            target_dir=self.downloads,
            duplicate_mode="duplicates_folder",
            state_dir=self.state_dir,
        )
        report_dup = sort_downloads(cfg_dup)
        self.assertEqual(len(report_dup.duplicates), 1)
        self.assertTrue((self.downloads / "Duplicates" / "same.txt").is_file())

    def test_history_undo_and_collision_safety(self) -> None:
        fixed_ts = dt.datetime(2024, 11, 2, 12, 0, 0).timestamp()
        self._create_file("invoice.pdf", content="original", mtime=fixed_ts)
        self._create_file("clip.mp4", content="video", mtime=fixed_ts)

        cfg = load_config(
            folders=(FolderRule(path=self.downloads, sort_mode="category_date"),),
            state_dir=self.state_dir,
        )
        report = sort_all_folders(cfg)
        self.assertEqual(len(report.moved), 2)

        batches = load_history(cfg.history_file)
        self.assertEqual(len(batches), 1)
        stats = load_stats(cfg.stats_file)
        self.assertEqual(stats.total_moved, 2)
        self.assertEqual(stats.total_batches, 1)

        # Simulate a new file now occupying invoice.pdf before undo
        (self.downloads / "invoice.pdf").write_text("newer", encoding="utf-8")

        dry_undo = undo_batch(cfg.history_file, dry_run=True)
        self.assertEqual(len(dry_undo.restored), 2)
        self.assertTrue((self.downloads / "Documents" / "2024-11" / "invoice.pdf").is_file())

        undo_report = undo_batch(cfg.history_file)
        self.assertEqual(len(undo_report.errors), 0)
        self.assertEqual(len(undo_report.restored), 2)
        self.assertEqual((self.downloads / "invoice.pdf").read_text(encoding="utf-8"), "newer")
        self.assertEqual((self.downloads / "invoice (restored 1).pdf").read_text(encoding="utf-8"), "original")
        self.assertTrue((self.downloads / "clip.mp4").is_file())
        self.assertFalse((self.downloads / "Documents").exists())
        self.assertFalse((self.downloads / "Videos").exists())
        self.assertEqual(len(load_history(cfg.history_file)), 0)

    def test_clean_empty_folders_ignores_hidden_and_root(self) -> None:
        (self.downloads / "Images" / "2024").mkdir(parents=True)
        (self.downloads / ".hidden_empty").mkdir()
        keep_dir = self.downloads / "Documents"
        keep_dir.mkdir()
        (keep_dir / "keep.txt").write_text("stay", encoding="utf-8")

        removed = clean_empty_folders([self.downloads])
        self.assertEqual(len(removed), 2)
        self.assertFalse((self.downloads / "Images").exists())
        self.assertTrue((self.downloads / ".hidden_empty").is_dir())
        self.assertTrue(keep_dir.is_dir())
        self.assertTrue(self.downloads.is_dir())

    def test_sanitize_folder_name_and_state_dir_guard(self) -> None:
        self.assertEqual(sanitize_folder_name("../evil"), "_evil")
        self.assertEqual(sanitize_folder_name("..."), "Other")

        state_inside = self.downloads / ".state"
        state_inside.mkdir()
        # A file placed directly inside state_dir should be skipped.
        self._create_file("settings.json", base_dir=state_inside)
        cfg = load_config(target_dir=state_inside, state_dir=state_inside)
        report = sort_downloads(cfg)
        self.assertEqual(len(report.moved), 0)

    def test_daemon_thread_runs_and_stops_cleanly(self) -> None:
        self._create_file("doc.txt")

        cfg = load_config(target_dir=self.downloads, interval_seconds=1, state_dir=self.state_dir)
        daemon = DownloadSorterDaemon(cfg)
        daemon.start()

        deadline = time.time() + 3.0
        while time.time() < deadline and not (self.downloads / "Documents" / "doc.txt").exists():
            time.sleep(0.05)

        daemon.stop(timeout=2.0)

        self.assertFalse(daemon.is_running())
        self.assertTrue((self.downloads / "Documents" / "doc.txt").is_file())

    def test_cross_platform_state_dir_and_pid_checks(self) -> None:
        state_dir = get_default_state_dir()
        self.assertEqual(state_dir.name, "download-sorter")
        self.assertTrue(is_pid_running(os.getpid()))
        self.assertFalse(is_pid_running(-1))

        pid_file = self.state_dir / "test.pid"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        self.assertEqual(read_pid(pid_file), os.getpid())

        pid_file.write_text("not-a-pid", encoding="utf-8")
        self.assertIsNone(read_pid(pid_file))

    def test_compound_extension_collision_naming(self) -> None:
        archives = self.downloads / "Archives"
        archives.mkdir()
        (archives / "backup.tar.gz").write_text("existing", encoding="utf-8")
        dest = unique_destination(archives, "backup.tar.gz")
        self.assertEqual(dest.name, "backup (1).tar.gz")

    def test_settings_migration_rules_and_profile_backup(self) -> None:
        # Legacy single target_dir migration
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "settings.json").write_text(
            json.dumps({"target_dir": str(self.desktop), "interval_seconds": 600}),
            encoding="utf-8",
        )
        migrated = load_config(state_dir=self.state_dir, use_saved_settings=True)
        self.assertEqual(len(migrated.folders or ()), 1)
        self.assertEqual(migrated.target_dir, self.desktop.resolve())
        self.assertEqual(migrated.interval_seconds, 600)

        # Explicit empty folders stays empty
        empty_cfg = load_config(folders=(), state_dir=self.state_dir)
        save_settings(empty_cfg)
        reloaded_empty = load_config(state_dir=self.state_dir, use_saved_settings=True)
        self.assertEqual(reloaded_empty.folders, ())

        # Rules save/load/reset
        rules_file = self.state_dir / "rules.json"
        save_rules(
            rules_file,
            categories={"Notes": [".note", "md"]},
            fallback_category="Unsorted",
            ignore_patterns=["*.bak"],
            min_file_age_seconds=12,
        )
        raw = load_raw_rules(rules_file)
        self.assertEqual(raw["categories"], {"Notes": [".note", ".md"]})
        self.assertEqual(raw["fallback_category"], "Unsorted")

        # Export & import profile
        multi_cfg = load_config(
            config_path=rules_file,
            folders=(
                FolderRule(path=self.downloads, sort_mode="category"),
                FolderRule(path=self.desktop, sort_mode="date", enabled=False),
            ),
            interval_seconds=900,
            duplicate_mode="duplicates_folder",
            notify_on_sort=True,
            state_dir=self.state_dir,
        )
        backup_path = self.tmp_dir / "backup.json"
        export_profile(backup_path, multi_cfg, rules_path=rules_file)

        other_state = self.tmp_dir / "state2"
        imported = import_profile(backup_path, state_dir=other_state)
        self.assertEqual(len(imported.folders or ()), 2)
        self.assertEqual(imported.interval_seconds, 900)
        self.assertEqual(imported.duplicate_mode, "duplicates_folder")
        self.assertTrue(imported.notify_on_sort)
        self.assertEqual(imported.fallback_category, "Unsorted")

        reset_rules_to_default(rules_file)
        self.assertIn("Images", load_raw_rules(rules_file)["categories"])  # type: ignore[operator]

    def test_autostart_renderers_source_and_frozen(self) -> None:
        cfg = load_config(
            folders=(FolderRule(path=self.downloads), FolderRule(path=self.desktop)),
            interval_seconds=1800,
            state_dir=self.state_dir,
        )
        unit = render_systemd_unit(cfg)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("download_sorter start", unit)
        self.assertIn("--use-saved-settings", unit)

        desktop = render_xdg_desktop(cfg)
        self.assertIn("[Desktop Entry]", desktop)
        self.assertIn("X-GNOME-Autostart-enabled=true", desktop)

        plist = render_launchd_plist(cfg)
        self.assertIn("<key>RunAtLoad</key>", plist)
        self.assertIn("com.downloadsorter.agent", plist)

        # Frozen executable mode (no python -m or PYTHONPATH)
        fake_exe = "/opt/AutoSort/O'Brien/AutoSort"
        with mock.patch("sys.frozen", True, create=True), mock.patch("sys.executable", fake_exe):
            argv, _env, _cwd = build_self_command(["start", "--use-saved-settings"])
            self.assertEqual(argv, [fake_exe, "start", "--use-saved-settings"])

            f_unit = render_systemd_unit(cfg)
            self.assertNotIn("PYTHONPATH", f_unit)
            self.assertNotIn("download_sorter start", f_unit)
            self.assertIn("AutoSort", f_unit)

            f_ps = render_windows_register_script(cfg)
            self.assertIn("O''Brien", f_ps)
            self.assertNotIn("pythonw.exe", f_ps)

        # LD_LIBRARY_PATH restoration for frozen Linux binaries
        with (
            mock.patch("sys.frozen", True, create=True),
            mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/tmp/_MEI/lib", "LD_LIBRARY_PATH_ORIG": "/usr/lib"}),
        ):
            cleaned = clean_subprocess_env()
            self.assertEqual(cleaned["LD_LIBRARY_PATH"], "/usr/lib")

    def test_cli_multi_folder_history_undo_and_version(self) -> None:
        buf = io.StringIO()
        with self.assertRaises(SystemExit) as ctx, redirect_stdout(buf):
            cli_main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(__version__, buf.getvalue())

        self._create_file("one.jpg", base_dir=self.downloads)
        self._create_file("two.pdf", base_dir=self.desktop)

        # Seed empty folders so this test never scans the host's real ~/Downloads.
        sd = str(self.state_dir)
        save_settings(load_config(folders=(), state_dir=self.state_dir))
        self.assertEqual(cli_main(["folders", "add", str(self.downloads), "--state-dir", sd]), 0)
        self.assertEqual(cli_main(["folders", "add", str(self.desktop), "--mode", "date", "--state-dir", sd]), 0)
        self.assertEqual(cli_main(["folders", "disable", str(self.desktop), "--state-dir", sd]), 0)
        self.assertEqual(cli_main(["folders", "enable", str(self.desktop), "--state-dir", sd]), 0)

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli_main(["folders", "list", "--state-dir", sd]), 0)
        self.assertIn("Downloads", out.getvalue())
        self.assertIn("Desktop", out.getvalue())

        self.assertEqual(cli_main(["run-once", "--state-dir", sd]), 0)
        self.assertTrue((self.downloads / "Images" / "one.jpg").is_file())
        self.assertTrue(any(self.desktop.rglob("two.pdf")))

        hist_out = io.StringIO()
        with redirect_stdout(hist_out):
            self.assertEqual(cli_main(["history", "--state-dir", sd]), 0)
        self.assertIn("moved=2", hist_out.getvalue())

        self.assertEqual(cli_main(["undo", "--state-dir", sd]), 0)
        self.assertTrue((self.downloads / "one.jpg").is_file())
        self.assertTrue((self.desktop / "two.pdf").is_file())

        parser = build_parser()
        enable_args = parser.parse_args(["enable", "--dir", str(self.downloads), "--dir", str(self.desktop), "--interval", "1800"])
        self.assertEqual(enable_args.command, "enable")
        self.assertEqual(len(enable_args.dirs), 2)

    def test_gui_helper_formatting(self) -> None:
        self.assertEqual(_format_timestamp(None), "Never")
        self.assertEqual(_format_countdown(None), "Idle")
        self.assertEqual(_parse_csv(" .pdf, .doc , ,.txt "), [".pdf", ".doc", ".txt"])


if __name__ == "__main__":
    unittest.main()
