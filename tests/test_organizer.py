"""Unit tests for Download Sorter."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from download_sorter.autostart import (  # noqa: E402
    render_launchd_plist,
    render_systemd_unit,
    render_xdg_desktop,
)
from download_sorter.cli import build_parser  # noqa: E402
from download_sorter.config import get_default_state_dir, load_config, save_settings  # noqa: E402
from download_sorter.daemon import DownloadSorterDaemon, is_pid_running, read_pid  # noqa: E402
from download_sorter.organizer import sort_downloads, unique_destination  # noqa: E402


class TestOrganizer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.downloads = self.tmp_dir / "Downloads"
        self.downloads.mkdir()
        self.state_dir = self.tmp_dir / "state"
        self.old_mtime = time.time() - 60

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _create_file(self, name: str, content: str = "data", age_seconds: float = 60.0) -> Path:
        path = self.downloads / name
        path.write_text(content, encoding="utf-8")
        ts = time.time() - age_seconds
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

    def test_skips_folders_hidden_and_temp_downloads(self) -> None:
        subfolder = self.downloads / "MyProject"
        subfolder.mkdir()
        nested = subfolder / "notes.txt"
        nested.write_text("keep me", encoding="utf-8")

        self._create_file(".hidden.txt")
        self._create_file("movie.mp4.crdownload")
        self._create_file("archive.zip.part")
        self._create_file("fresh.pdf", age_seconds=0.0)

        cfg = load_config(target_dir=self.downloads, state_dir=self.state_dir)
        report = sort_downloads(cfg)

        self.assertEqual(len(report.moved), 0)
        self.assertTrue(nested.is_file())
        self.assertTrue((self.downloads / ".hidden.txt").is_file())
        self.assertTrue((self.downloads / "movie.mp4.crdownload").is_file())
        self.assertTrue((self.downloads / "archive.zip.part").is_file())
        self.assertTrue((self.downloads / "fresh.pdf").is_file())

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

        self.assertEqual(
            unique_destination(images_dir, "cat.png").name,
            "cat (1).png" if not (images_dir / "cat (1).png").exists() else "cat (2).png",
        )

    def test_dry_run_makes_no_changes(self) -> None:
        self._create_file("song.mp3")

        cfg = load_config(target_dir=self.downloads, state_dir=self.state_dir)
        report = sort_downloads(cfg, dry_run=True)

        self.assertEqual(len(report.moved), 1)
        self.assertEqual(len(report.created_folders), 1)
        self.assertTrue((self.downloads / "song.mp3").is_file())
        self.assertFalse((self.downloads / "Audio").exists())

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

    def test_settings_persistence_roundtrip(self) -> None:
        cfg = load_config(target_dir=self.downloads, interval_seconds=900, state_dir=self.state_dir)
        settings_path = save_settings(cfg, dry_run=True)
        self.assertTrue(settings_path.is_file())

        reloaded = load_config(state_dir=self.state_dir, use_saved_settings=True)
        self.assertEqual(reloaded.target_dir, self.downloads.resolve())
        self.assertEqual(reloaded.interval_seconds, 900)

    def test_autostart_renderers_and_cli_commands(self) -> None:
        cfg = load_config(target_dir=self.downloads, interval_seconds=1800, state_dir=self.state_dir)
        unit = render_systemd_unit(cfg)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("download_sorter start", unit)
        self.assertIn("1800", unit)

        desktop = render_xdg_desktop(cfg)
        self.assertIn("[Desktop Entry]", desktop)
        self.assertIn("X-GNOME-Autostart-enabled=true", desktop)

        plist = render_launchd_plist(cfg)
        self.assertIn("<key>RunAtLoad</key>", plist)
        self.assertIn("com.downloadsorter.agent", plist)

        parser = build_parser()
        enable_args = parser.parse_args(["enable", "--dir", str(self.downloads), "--interval", "1800"])
        self.assertEqual(enable_args.command, "enable")
        self.assertEqual(enable_args.interval, 1800)

        disable_args = parser.parse_args(["disable"])
        self.assertEqual(disable_args.command, "disable")


if __name__ == "__main__":
    unittest.main()
