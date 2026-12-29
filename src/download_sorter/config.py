"""Configuration loader for Download Sorter."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_INTERVAL_SECONDS = 3600  # 1 hour
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "rules.json"


def get_default_state_dir() -> Path:
    """Return an OS-appropriate directory for PID and log files."""
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "download-sorter"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "download-sorter"
    xdg_state = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg_state) if xdg_state else Path.home() / ".local" / "state"
    return base / "download-sorter"


DEFAULT_STATE_DIR = get_default_state_dir()


@dataclass(frozen=True)
class SorterConfig:
    """Resolved runtime configuration."""

    target_dir: Path
    categories: dict[str, tuple[str, ...]]
    fallback_category: str = "Other"
    ignore_extensions: tuple[str, ...] = (
        ".crdownload",
        ".part",
        ".tmp",
        ".download",
        ".partial",
        ".opdownload",
    )
    ignore_names: tuple[str, ...] = (".DS_Store", "Thumbs.db", "desktop.ini")
    min_file_age_seconds: int = 5
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS
    state_dir: Path = field(default_factory=lambda: DEFAULT_STATE_DIR)

    @property
    def pid_file(self) -> Path:
        return self.state_dir / "download-sorter.pid"

    @property
    def log_file(self) -> Path:
        return self.state_dir / "download-sorter.log"

    @property
    def settings_file(self) -> Path:
        return self.state_dir / "settings.json"

    def extension_map(self) -> dict[str, str]:
        """Return a flat lowercase extension -> category lookup table."""
        mapping: dict[str, str] = {}
        for category, extensions in self.categories.items():
            for ext in extensions:
                normalized = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                mapping[normalized] = category
        return mapping


def get_default_downloads_dir() -> Path:
    """Return the user's default Downloads folder."""
    return Path.home() / "Downloads"


def load_saved_settings(state_dir: Path | None = None) -> dict[str, object]:
    """Load persisted user preferences from settings.json if present."""
    base = (Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve()
    settings_path = base / "settings.json"
    if not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(
    config: SorterConfig,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> Path:
    """Persist target directory, interval, and rules path to settings.json."""
    config.state_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "target_dir": str(config.target_dir),
        "interval_seconds": config.interval_seconds,
        "dry_run": dry_run,
    }
    if config_path is not None:
        payload["config_path"] = str(Path(config_path).expanduser().resolve())
    config.settings_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return config.settings_file


def load_config(
    config_path: Path | None = None,
    target_dir: Path | None = None,
    interval_seconds: int | None = None,
    state_dir: Path | None = None,
    use_saved_settings: bool = False,
) -> SorterConfig:
    """Load rules from JSON and return a SorterConfig."""
    resolved_state_dir = (Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve()
    saved = load_saved_settings(resolved_state_dir) if use_saved_settings else {}

    resolved_config_path = (
        Path(config_path)
        if config_path
        else (Path(str(saved["config_path"])) if saved.get("config_path") else DEFAULT_CONFIG_PATH)
    )
    if not resolved_config_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {resolved_config_path}")

    raw = json.loads(resolved_config_path.read_text(encoding="utf-8"))
    categories_raw = raw.get("categories", {})
    categories = {
        str(name): tuple(str(ext).lower() for ext in exts)
        for name, exts in categories_raw.items()
    }

    if target_dir is not None:
        resolved_target = Path(target_dir)
    elif saved.get("target_dir"):
        resolved_target = Path(str(saved["target_dir"]))
    else:
        resolved_target = get_default_downloads_dir()

    if interval_seconds is not None:
        resolved_interval = int(interval_seconds)
    elif saved.get("interval_seconds") is not None:
        resolved_interval = int(saved["interval_seconds"])  # type: ignore[arg-type]
    else:
        resolved_interval = DEFAULT_INTERVAL_SECONDS

    return SorterConfig(
        target_dir=resolved_target.expanduser().resolve(),
        categories=categories,
        fallback_category=str(raw.get("fallback_category", "Other")),
        ignore_extensions=tuple(str(ext).lower() for ext in raw.get("ignore_extensions", ())),
        ignore_names=tuple(str(name) for name in raw.get("ignore_names", ())),
        min_file_age_seconds=int(raw.get("min_file_age_seconds", 5)),
        interval_seconds=max(1, resolved_interval),
        state_dir=resolved_state_dir,
    )
