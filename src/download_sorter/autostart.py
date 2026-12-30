"""Cross-platform one-time auto-start management (source and standalone executables)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from .config import DEFAULT_STATE_DIR, SorterConfig, save_settings
from .daemon import start_background_process, stop_background_process
from .runtime import (
    PROJECT_ROOT,
    clean_subprocess_env,
    executable_path,
    is_frozen,
)

SERVICE_NAME = "download-sorter.service"
LAUNCHD_LABEL = "com.downloadsorter.agent"
WINDOWS_TASK_NAME = "DownloadSorterDaemon"


@dataclass(frozen=True)
class AutostartStatus:
    """Current auto-start registration status."""

    enabled: bool
    mechanism: str
    location: Path | None
    detail: str = ""


def _src_dir() -> Path:
    return PROJECT_ROOT / "src"


def _ps_quote(value: str) -> str:
    """Escape a value safely as a PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def _systemd_service_path() -> Path:
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "systemd" / "user" / SERVICE_NAME


def _xdg_desktop_path() -> Path:
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "autostart" / "download-sorter.desktop"


def _launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _sorter_cli_args(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> list[str]:
    """Build AutoSort CLI args that dynamically reload all selected folders from settings.json."""
    args = [
        "start",
        "--state-dir",
        str(config.state_dir),
        "--use-saved-settings",
        "--no-console",
    ]
    if config_path is not None:
        args.extend(["--config", str(Path(config_path).expanduser().resolve())])
    if dry_run:
        args.append("--dry-run")
    return args


def _sorter_args(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> list[str]:
    cli_args = _sorter_cli_args(config, config_path=config_path, dry_run=dry_run)
    if is_frozen():
        return [executable_path(), *cli_args]
    return [sys.executable, "-m", "download_sorter", *cli_args]


def _working_dir() -> Path:
    if is_frozen():
        return Path(executable_path()).resolve().parent
    return PROJECT_ROOT


def render_systemd_unit(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> str:
    """Render a systemd user unit file for persistent background sorting."""
    exec_start = " ".join(shlex.quote(arg) for arg in _sorter_args(config, config_path=config_path, dry_run=dry_run))
    env_line = "" if is_frozen() else f'Environment="PYTHONPATH={_src_dir()}"\n'
    return (
        "[Unit]\n"
        "Description=AutoSort Background File Organizer\n"
        "After=default.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={_working_dir()}\n"
        f"{env_line}"
        f"ExecStart={exec_start}\n"
        "Restart=on-failure\n"
        "RestartSec=10\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def render_xdg_desktop(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> str:
    """Render an XDG autostart .desktop entry as a fallback on Linux desktops."""
    args = _sorter_args(config, config_path=config_path, dry_run=dry_run)
    inner = " ".join(shlex.quote(a) for a in args)
    if is_frozen():
        exec_line = inner
    else:
        exec_line = f'sh -c "PYTHONPATH={shlex.quote(str(_src_dir()))} exec {inner}"'
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=AutoSort\n"
        "Comment=Automatically organize selected folders into subfolders\n"
        f"Exec={exec_line}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def render_launchd_plist(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> str:
    """Render a macOS LaunchAgent plist file."""
    args_xml = "\n".join(
        f"    <string>{xml_escape(arg)}</string>"
        for arg in _sorter_args(config, config_path=config_path, dry_run=dry_run)
    )
    log_dir = xml_escape(str(config.state_dir))
    env_block = ""
    if not is_frozen():
        env_block = (
            "  <key>EnvironmentVariables</key>\n"
            "  <dict>\n"
            "    <key>PYTHONPATH</key>\n"
            f"    <string>{xml_escape(str(_src_dir()))}</string>\n"
            "  </dict>\n\n"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"\n'
        '  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "  <key>Label</key>\n"
        f"  <string>{xml_escape(LAUNCHD_LABEL)}</string>\n"
        "\n"
        "  <key>ProgramArguments</key>\n"
        "  <array>\n"
        f"{args_xml}\n"
        "  </array>\n"
        "\n"
        "  <key>WorkingDirectory</key>\n"
        f"  <string>{xml_escape(str(_working_dir()))}</string>\n"
        "\n"
        f"{env_block}"
        "  <key>RunAtLoad</key>\n"
        "  <true/>\n"
        "\n"
        "  <key>KeepAlive</key>\n"
        "  <true/>\n"
        "\n"
        "  <key>StandardOutPath</key>\n"
        f"  <string>{log_dir}/launchd.out.log</string>\n"
        "\n"
        "  <key>StandardErrorPath</key>\n"
        f"  <string>{log_dir}/launchd.err.log</string>\n"
        "</dict>\n"
        "</plist>\n"
    )


def render_windows_register_script(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> str:
    """Render a PowerShell script to register and start the Windows Scheduled Task."""
    cli_args = _sorter_cli_args(config, config_path=config_path, dry_run=dry_run)
    quoted_cli_args = " ".join(
        f'"{arg.replace(chr(34), chr(96) + chr(34))}"' if (" " in arg or "\t" in arg) else arg
        for arg in cli_args
    )
    work_dir = _ps_quote(str(_working_dir()))
    task_name = _ps_quote(WINDOWS_TASK_NAME)

    if is_frozen():
        exe = _ps_quote(executable_path())
        action_line = (
            f"$Action = New-ScheduledTaskAction -Execute {exe} "
            f"-Argument {_ps_quote(quoted_cli_args)} -WorkingDirectory {work_dir}; "
        )
    else:
        src_dir = _ps_quote(str(_src_dir()))
        args_literal = _ps_quote(f"-m download_sorter {quoted_cli_args}")
        action_line = (
            f"$SrcDir = {src_dir}; "
            f"$ArgsList = {args_literal}; "
            "$Python = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source; "
            "if (-not $Python) { $Python = (Get-Command python.exe).Source }; "
            '$EnvWrap = "set `"PYTHONPATH=$SrcDir`"&& `"$Python`" $ArgsList"; '
            f"$Action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument \"/c `\"$EnvWrap`\"\" -WorkingDirectory {work_dir}; "
        )

    return (
        "$ErrorActionPreference = 'Stop'; "
        f"{action_line}"
        "$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
        "$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable; "
        f"Register-ScheduledTask -TaskName {task_name} -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null; "
        f"Start-ScheduledTask -TaskName {task_name}"
    )


def _has_systemctl_user() -> bool:
    if not shutil.which("systemctl"):
        return False
    res = subprocess.run(
        ["systemctl", "--user", "status"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=clean_subprocess_env(),
        check=False,
    )
    return res.returncode in (0, 1)


def get_autostart_status() -> AutostartStatus:
    """Inspect whether persistent auto-start is enabled on the current OS."""
    env = clean_subprocess_env()
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", WINDOWS_TASK_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            check=False,
        )
        enabled = res.returncode == 0
        return AutostartStatus(
            enabled=enabled,
            mechanism="windows-task-scheduler",
            location=None,
            detail=f"Task '{WINDOWS_TASK_NAME}'" if enabled else "Not registered",
        )

    if sys.platform == "darwin":
        plist_path = _launchd_plist_path()
        enabled = plist_path.is_file()
        return AutostartStatus(
            enabled=enabled,
            mechanism="macos-launchd",
            location=plist_path,
            detail="LaunchAgent installed" if enabled else "Not installed",
        )

    service_path = _systemd_service_path()
    if service_path.is_file() and shutil.which("systemctl"):
        res = subprocess.run(
            ["systemctl", "--user", "is-enabled", SERVICE_NAME],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
            check=False,
        )
        state = res.stdout.strip()
        if state in ("enabled", "static", "indirect", "alias"):
            return AutostartStatus(
                enabled=True,
                mechanism="systemd-user",
                location=service_path,
                detail=f"systemd user service ({state})",
            )

    desktop_path = _xdg_desktop_path()
    if desktop_path.is_file():
        return AutostartStatus(
            enabled=True,
            mechanism="xdg-autostart",
            location=desktop_path,
            detail="XDG autostart desktop entry",
        )

    return AutostartStatus(
        enabled=False,
        mechanism="systemd-user" if shutil.which("systemctl") else "xdg-autostart",
        location=service_path if shutil.which("systemctl") else desktop_path,
        detail="Not enabled",
    )


def enable_autostart(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> AutostartStatus:
    """Persist settings, register auto-start on login/reboot, and start immediately."""
    save_settings(config, config_path=config_path, dry_run=dry_run)
    env = clean_subprocess_env()

    if os.name == "nt":
        ps_cmd = render_windows_register_script(config, config_path=config_path, dry_run=dry_run)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            creationflags=creationflags,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to register Windows Scheduled Task: {res.stderr.strip() or res.stdout.strip()}")
        return AutostartStatus(
            enabled=True,
            mechanism="windows-task-scheduler",
            location=None,
            detail=f"Registered and started '{WINDOWS_TASK_NAME}'",
        )

    if sys.platform == "darwin":
        plist_path = _launchd_plist_path()
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        config.state_dir.mkdir(parents=True, exist_ok=True)
        plist_path.write_text(
            render_launchd_plist(config, config_path=config_path, dry_run=dry_run),
            encoding="utf-8",
        )
        subprocess.run(
            ["launchctl", "unload", "-w", str(plist_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            check=False,
        )
        res = subprocess.run(
            ["launchctl", "load", "-w", str(plist_path)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to load macOS LaunchAgent: {res.stderr.strip() or res.stdout.strip()}")
        return AutostartStatus(
            enabled=True,
            mechanism="macos-launchd",
            location=plist_path,
            detail="LaunchAgent enabled and started",
        )

    if _has_systemctl_user():
        stop_background_process(config.pid_file)
        service_path = _systemd_service_path()
        service_path.parent.mkdir(parents=True, exist_ok=True)
        service_path.write_text(
            render_systemd_unit(config, config_path=config_path, dry_run=dry_run),
            encoding="utf-8",
        )
        subprocess.run(["systemctl", "--user", "daemon-reload"], env=env, check=True)
        res = subprocess.run(
            ["systemctl", "--user", "enable", "--now", SERVICE_NAME],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to enable systemd service: {res.stderr.strip() or res.stdout.strip()}")
        desktop_path = _xdg_desktop_path()
        if desktop_path.is_file():
            desktop_path.unlink(missing_ok=True)
        return AutostartStatus(
            enabled=True,
            mechanism="systemd-user",
            location=service_path,
            detail=f"Enabled and started {SERVICE_NAME}",
        )

    desktop_path = _xdg_desktop_path()
    desktop_path.parent.mkdir(parents=True, exist_ok=True)
    desktop_path.write_text(
        render_xdg_desktop(config, config_path=config_path, dry_run=dry_run),
        encoding="utf-8",
    )
    try:
        pid = start_background_process(
            config,
            config_path=config_path,
            dry_run=dry_run,
            use_saved_settings=True,
        )
        detail = f"XDG autostart enabled and started (PID {pid})"
    except RuntimeError as exc:
        detail = f"XDG autostart enabled ({exc})"
    return AutostartStatus(
        enabled=True,
        mechanism="xdg-autostart",
        location=desktop_path,
        detail=detail,
    )


def disable_autostart(state_dir: Path | None = None) -> AutostartStatus:
    """Disable auto-start on login/reboot and stop any running daemon."""
    resolved_state_dir = (Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve()
    pid_file = resolved_state_dir / "download-sorter.pid"
    env = clean_subprocess_env()

    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"Unregister-ScheduledTask -TaskName {_ps_quote(WINDOWS_TASK_NAME)} -Confirm:$false -ErrorAction SilentlyContinue",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            check=False,
        )
        stop_background_process(pid_file)
        return AutostartStatus(
            enabled=False,
            mechanism="windows-task-scheduler",
            location=None,
            detail=f"Removed '{WINDOWS_TASK_NAME}'",
        )

    if sys.platform == "darwin":
        plist_path = _launchd_plist_path()
        if plist_path.is_file():
            subprocess.run(
                ["launchctl", "unload", "-w", str(plist_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                check=False,
            )
            plist_path.unlink(missing_ok=True)
        stop_background_process(pid_file)
        return AutostartStatus(
            enabled=False,
            mechanism="macos-launchd",
            location=plist_path,
            detail="LaunchAgent unloaded and removed",
        )

    service_path = _systemd_service_path()
    if shutil.which("systemctl"):
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", SERVICE_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            check=False,
        )
    if service_path.is_file():
        service_path.unlink(missing_ok=True)
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], env=env, check=False)

    desktop_path = _xdg_desktop_path()
    if desktop_path.is_file():
        desktop_path.unlink(missing_ok=True)

    stop_background_process(pid_file)
    return AutostartStatus(
        enabled=False,
        mechanism="systemd-user" if shutil.which("systemctl") else "xdg-autostart",
        location=service_path if shutil.which("systemctl") else desktop_path,
        detail="Auto-start disabled and daemon stopped",
    )
