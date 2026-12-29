"""Daemon thread scheduler and background process management."""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import SorterConfig
from .organizer import sort_downloads

logger = logging.getLogger("download_sorter")


def configure_logging(log_file: Path, verbose: bool = False, to_console: bool = True) -> None:
    """Configure rotating file logging (and optional console output)."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_048_576,  # 1 MiB
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if to_console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)


class DownloadSorterDaemon:
    """Runs sort_downloads() immediately and then once every interval_seconds on a daemon thread."""

    def __init__(self, config: SorterConfig, dry_run: bool = False) -> None:
        self.config = config
        self.dry_run = dry_run
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _run_loop(self) -> None:
        logger.info(
            "Daemon thread started: watching '%s' every %d seconds (dry_run=%s)",
            self.config.target_dir,
            self.config.interval_seconds,
            self.dry_run,
        )
        while not self._stop_event.is_set():
            try:
                sort_downloads(self.config, dry_run=self.dry_run)
            except Exception:
                logger.exception("Unhandled error during sorting pass")

            # Wait responsively until next interval or stop signal.
            self._stop_event.wait(self.config.interval_seconds)

        logger.info("Daemon thread stopped.")

    def start(self) -> None:
        """Start the background daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="DownloadSorterWorker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the daemon thread to stop and wait briefly for it to exit."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def run_forever(self) -> None:
        """Write PID file, start daemon thread, and block until SIGINT/SIGTERM."""
        self.config.state_dir.mkdir(parents=True, exist_ok=True)
        self.config.pid_file.write_text(str(os.getpid()), encoding="utf-8")

        def _handle_signal(signum: int, _frame: object) -> None:
            logger.info("Received signal %d; shutting down gracefully...", signum)
            self._stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _handle_signal)

        try:
            self.start()
            while not self._stop_event.is_set():
                self._stop_event.wait(0.5)
        finally:
            self.stop()
            try:
                if self.config.pid_file.exists():
                    stored = int(self.config.pid_file.read_text(encoding="utf-8").strip())
                    if stored == os.getpid():
                        self.config.pid_file.unlink()
            except (OSError, ValueError):
                pass


def is_pid_running(pid: int) -> bool:
    """Check whether a process with the given PID is currently running (cross-platform)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_pid(pid_file: Path) -> int | None:
    """Return running PID from pid_file, or None if not running / stale."""
    if not pid_file.is_file():
        return None
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None
    return pid if is_pid_running(pid) else None


def start_background_process(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> int:
    """Spawn a detached background process running the sorter daemon."""
    existing = read_pid(config.pid_file)
    if existing is not None:
        raise RuntimeError(f"Download sorter is already running (PID {existing}).")

    config.state_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "download_sorter",
        "start",
        "--dir",
        str(config.target_dir),
        "--interval",
        str(config.interval_seconds),
        "--state-dir",
        str(config.state_dir),
        "--no-console",
    ]
    if config_path is not None:
        cmd.extend(["--config", str(config_path)])
    if dry_run:
        cmd.append("--dry-run")

    env = os.environ.copy()
    src_dir = str(Path(__file__).resolve().parents[1])
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir

    popen_kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True
        popen_kwargs["close_fds"] = True

    with config.log_file.open("a", encoding="utf-8") as log_handle:
        popen_kwargs["stdout"] = log_handle
        popen_kwargs["stderr"] = log_handle
        proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]

    config.pid_file.write_text(str(proc.pid), encoding="utf-8")
    return proc.pid


def stop_background_process(pid_file: Path) -> bool:
    """Stop the running background daemon process. Returns True if stopped."""
    pid = read_pid(pid_file)
    if pid is None:
        if pid_file.exists():
            pid_file.unlink(missing_ok=True)
        return False

    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode != 0:
            os.kill(pid, signal.SIGTERM)
    else:
        os.kill(pid, signal.SIGTERM)

    deadline = time.time() + 3.0
    while time.time() < deadline and is_pid_running(pid):
        time.sleep(0.05)
    return True
