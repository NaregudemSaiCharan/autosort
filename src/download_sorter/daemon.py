"""Daemon thread scheduler and cross-platform background process management."""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import subprocess
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import APP_NAME
from .config import SorterConfig, load_config
from .history import set_next_run_timestamp
from .organizer import sort_all_folders
from .runtime import build_self_command, send_notification

logger = logging.getLogger("download_sorter")


def configure_logging(log_file: Path, verbose: bool = False, to_console: bool = True) -> None:
    """Configure rotating file logging (and optional console output)."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    for existing in list(logger.handlers):
        try:
            existing.close()
        except OSError:
            pass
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
    """Runs sorting immediately and then once every interval_seconds on a daemon thread."""

    def __init__(
        self,
        config: SorterConfig,
        dry_run: bool = False,
        use_saved_settings: bool = False,
        config_path: Path | None = None,
    ) -> None:
        self.config = config
        self.dry_run = dry_run
        self.use_saved_settings = use_saved_settings
        self.config_path = config_path
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _active_config(self) -> SorterConfig:
        if not self.use_saved_settings:
            return self.config
        try:
            refreshed = load_config(
                config_path=self.config_path,
                state_dir=self.config.state_dir,
                use_saved_settings=True,
            )
            return refreshed
        except Exception as exc:
            logger.warning("Failed to reload saved settings; using previous config: %s", exc)
            return self.config

    def _run_loop(self) -> None:
        logger.info(
            "Daemon thread started: watching %d folder(s) every %d seconds (dry_run=%s, reload=%s)",
            len(self.config.enabled_folders()),
            self.config.interval_seconds,
            self.dry_run,
            self.use_saved_settings,
        )
        while not self._stop_event.is_set():
            active = self._active_config()
            self.config = active
            try:
                report = sort_all_folders(active, dry_run=self.dry_run)
                total_changed = len(report.moved) + len(report.duplicates)
                if active.notify_on_sort and not self.dry_run and total_changed > 0:
                    send_notification(
                        f"{APP_NAME} Organized Files",
                        f"Sorted {total_changed} file(s) across {len(active.enabled_folders())} folder(s).",
                    )
            except Exception:
                logger.exception("Unhandled error during sorting pass")

            next_run = time.time() + active.interval_seconds
            try:
                set_next_run_timestamp(active.stats_file, next_run)
            except OSError:
                pass

            # Wait responsively until next interval or stop signal.
            self._stop_event.wait(active.interval_seconds)

        try:
            set_next_run_timestamp(self.config.stats_file, None)
        except OSError:
            pass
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
    use_saved_settings: bool = False,
) -> int:
    """Spawn a detached background process running the sorter daemon (source or frozen)."""
    existing = read_pid(config.pid_file)
    if existing is not None:
        raise RuntimeError(f"AutoSort is already running (PID {existing}).")

    config.state_dir.mkdir(parents=True, exist_ok=True)
    cli_args = [
        "start",
        "--state-dir",
        str(config.state_dir),
        "--no-console",
    ]
    if use_saved_settings:
        cli_args.append("--use-saved-settings")
    else:
        assert config.folders is not None
        for folder in config.folders:
            if folder.enabled:
                cli_args.extend(["--dir", str(folder.path)])
        cli_args.extend(["--interval", str(config.interval_seconds)])

    if config_path is not None:
        cli_args.extend(["--config", str(Path(config_path).expanduser().resolve())])
    if dry_run:
        cli_args.append("--dry-run")

    cmd, env, cwd = build_self_command(cli_args)

    popen_kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if cwd is not None:
        popen_kwargs["cwd"] = str(cwd)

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


def restart_background_process(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
    use_saved_settings: bool = True,
) -> int:
    """Stop any running background daemon and start a fresh one."""
    stop_background_process(config.pid_file)
    return start_background_process(
        config,
        config_path=config_path,
        dry_run=dry_run,
        use_saved_settings=use_saved_settings,
    )
