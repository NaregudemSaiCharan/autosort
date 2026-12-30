"""Runtime environment helpers for source and standalone packaged builds."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import APP_NAME

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def is_frozen() -> bool:
    """Return True when running from a PyInstaller/frozen standalone executable."""
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """Return the root directory containing bundled read-only data files."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return PROJECT_ROOT


def executable_path() -> str:
    """Return the stable executable path to invoke for background jobs/autostart.

    When packaged as a Linux AppImage, prefers $APPIMAGE over the ephemeral
    /tmp/.mount_* mount path.
    """
    if is_frozen():
        appimage = os.environ.get("APPIMAGE")
        if appimage and Path(appimage).exists():
            return appimage
    return sys.executable


def clean_subprocess_env() -> dict[str, str]:
    """Return an environment dictionary safe for launching external commands.

    PyInstaller Linux onefile binaries rewrite LD_LIBRARY_PATH to point at the
    temporary _MEIPASS directory. Inheriting that breaks external system tools
    such as xdg-open or systemctl, so we restore the original value if present.
    """
    env = os.environ.copy()
    if is_frozen():
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
        elif "LD_LIBRARY_PATH" in env:
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                kept = [
                    part
                    for part in env["LD_LIBRARY_PATH"].split(os.pathsep)
                    if part and not part.startswith(str(meipass))
                ]
                if kept:
                    env["LD_LIBRARY_PATH"] = os.pathsep.join(kept)
                else:
                    env.pop("LD_LIBRARY_PATH", None)
    return env


def build_self_command(args: list[str]) -> tuple[list[str], dict[str, str], Path | None]:
    """Build (argv, env, cwd) to re-invoke AutoSort from source or frozen binary."""
    if is_frozen():
        exe = executable_path()
        env = clean_subprocess_env()
        return [exe, *args], env, Path(exe).resolve().parent

    src_dir = str(PROJECT_ROOT / "src")
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir
    return [sys.executable, "-m", "download_sorter", *args], env, PROJECT_ROOT


def ensure_safe_streams() -> None:
    """Prevent crashes when running windowed frozen apps with stdout/stderr=None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def asset_path(filename: str) -> Path:
    """Locate a bundled asset such as the application icon."""
    return bundle_root() / "assets" / filename


def open_path_with_default_app(path: Path) -> None:
    """Open a folder or file using the operating system's default application."""
    env = clean_subprocess_env()
    if sys.platform.startswith("linux"):
        subprocess.Popen(
            ["xdg-open", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)], env=env)
    elif os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        raise RuntimeError(f"Unsupported platform for opening paths: {sys.platform}")


def send_notification(title: str, message: str) -> bool:
    """Send a best-effort native desktop notification with zero external dependencies."""
    env = clean_subprocess_env()
    try:
        if sys.platform.startswith("linux") and shutil.which("notify-send"):
            subprocess.Popen(
                ["notify-send", "-a", APP_NAME, title, message],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            return True
        if sys.platform == "darwin" and shutil.which("osascript"):
            safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
            safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.Popen(
                ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            return True
        if os.name == "nt":
            safe_title = title.replace("'", "''")
            safe_msg = message.replace("'", "''")
            ps_script = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
                "ContentType = WindowsRuntime] > $null; "
                "$tpl = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
                "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
                "$txt = $tpl.GetElementsByTagName('text'); "
                f"$txt.Item(0).AppendChild($tpl.CreateTextNode('{safe_title}')) > $null; "
                f"$txt.Item(1).AppendChild($tpl.CreateTextNode('{safe_msg}')) > $null; "
                "$toast = [Windows.UI.Notifications.ToastNotification]::new($tpl); "
                f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_NAME}').Show($toast)"
            )
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return True
    except OSError:
        return False
    return False
