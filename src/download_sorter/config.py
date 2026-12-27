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


def load_config(
    config_path: Path | None = None,
    target_dir: Path | None = None,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    state_dir: Path | None = None,
) -> SorterConfig:
    """Load rules from JSON and return a SorterConfig."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {path}")

    raw = json.loads(path.read_text(encoding="utf-8"))
    categories_raw = raw.get("categories", {})
    categories = {
        str(name): tuple(str(ext).lower() for ext in exts)
        for name, exts in categories_raw.items()
    }

    return SorterConfig(
        target_dir=(Path(target_dir) if target_dir else get_default_downloads_dir()).expanduser().resolve(),
        categories=categories,
        fallback_category=str(raw.get("fallback_category", "Other")),
        ignore_extensions=tuple(str(ext).lower() for ext in raw.get("ignore_extensions", ())),
        ignore_names=tuple(str(name) for name in raw.get("ignore_names", ())),
        min_file_age_seconds=int(raw.get("min_file_age_seconds", 5)),
        interval_seconds=max(1, int(interval_seconds)),
        state_dir=(Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve(),
    )
