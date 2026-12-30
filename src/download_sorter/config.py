"""Configuration, multi-folder rules, and persistence loader for AutoSort."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .history import atomic_write_json
from .runtime import PROJECT_ROOT, bundle_root

DEFAULT_INTERVAL_SECONDS = 3600  # 1 hour
DEFAULT_CONFIG_PATH = bundle_root() / "config" / "rules.json"
DEFAULT_IGNORE_EXTENSIONS = (
    ".crdownload",
    ".part",
    ".tmp",
    ".download",
    ".partial",
    ".opdownload",
)
DEFAULT_IGNORE_NAMES = (".DS_Store", "Thumbs.db", "desktop.ini")
DEFAULT_IGNORE_PATTERNS = ("~$*", ".~lock.*#")

SORT_MODES = ("category", "date", "category_date")
SORT_MODE_LABELS = {
    "category": "Category folders",
    "date": "Date (YYYY/MM)",
    "category_date": "Category / YYYY-MM",
}

DUPLICATE_MODES = ("rename", "skip", "duplicates_folder")
DUPLICATE_MODE_LABELS = {
    "rename": "Rename with (1), (2)...",
    "skip": "Skip identical files",
    "duplicates_folder": "Move identical to Duplicates/",
}


def get_default_state_dir() -> Path:
    """Return an OS-appropriate directory for settings, history, PID, and log files."""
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


def get_default_downloads_dir() -> Path:
    """Return the user's default Downloads folder."""
    return Path.home() / "Downloads"


def get_quick_add_folders() -> list[tuple[str, Path]]:
    """Return standard user folders that exist on this system."""
    home = Path.home()
    candidates = [
        ("Downloads", home / "Downloads"),
        ("Desktop", home / "Desktop"),
        ("Documents", home / "Documents"),
        ("Pictures", home / "Pictures"),
        ("Music", home / "Music"),
        ("Videos", home / "Videos"),
    ]
    return [(label, path) for label, path in candidates if path.exists() and path.is_dir()]


def normalize_sort_mode(mode: str | None) -> str:
    value = (mode or "category").strip().lower()
    return value if value in SORT_MODES else "category"


def normalize_duplicate_mode(mode: str | None) -> str:
    value = (mode or "rename").strip().lower()
    return value if value in DUPLICATE_MODES else "rename"


def _normalize_ext(ext: str) -> str:
    cleaned = ext.strip().lower()
    if not cleaned:
        return ""
    return cleaned if cleaned.startswith(".") else f".{cleaned}"


@dataclass(frozen=True)
class FolderRule:
    """Per-folder watch and sorting configuration."""

    path: Path
    enabled: bool = True
    label: str = ""
    sort_mode: str = "category"
    destination_dir: Path | None = None
    ignore_patterns: tuple[str, ...] = ()
    min_file_age_seconds: int | None = None

    def __post_init__(self) -> None:
        resolved_path = Path(self.path).expanduser().resolve()
        object.__setattr__(self, "path", resolved_path)
        object.__setattr__(self, "sort_mode", normalize_sort_mode(self.sort_mode))
        if self.destination_dir is not None:
            dest_text = str(self.destination_dir).strip()
            resolved_dest = Path(dest_text).expanduser().resolve() if dest_text else None
            object.__setattr__(self, "destination_dir", resolved_dest)
        patterns = tuple(p.strip() for p in self.ignore_patterns if str(p).strip())
        object.__setattr__(self, "ignore_patterns", patterns)
        if self.min_file_age_seconds is not None:
            object.__setattr__(self, "min_file_age_seconds", max(0, int(self.min_file_age_seconds)))

    @property
    def display_label(self) -> str:
        return self.label.strip() or self.path.name or str(self.path)

    @property
    def effective_destination(self) -> Path:
        return self.destination_dir if self.destination_dir is not None else self.path

    def to_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "enabled": self.enabled,
            "label": self.label,
            "sort_mode": self.sort_mode,
            "destination_dir": str(self.destination_dir) if self.destination_dir is not None else None,
            "ignore_patterns": list(self.ignore_patterns),
            "min_file_age_seconds": self.min_file_age_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> FolderRule:
        dest_raw = data.get("destination_dir")
        dest_dir = Path(str(dest_raw)) if dest_raw else None
        patterns_raw = data.get("ignore_patterns", ())
        patterns = tuple(str(p) for p in patterns_raw) if isinstance(patterns_raw, (list, tuple)) else ()
        age_raw = data.get("min_file_age_seconds")
        min_age = int(age_raw) if isinstance(age_raw, (int, float)) and not isinstance(age_raw, bool) else None
        return cls(
            path=Path(str(data["path"])),
            enabled=bool(data.get("enabled", True)),
            label=str(data.get("label", "")),
            sort_mode=normalize_sort_mode(str(data.get("sort_mode", "category"))),
            destination_dir=dest_dir,
            ignore_patterns=patterns,
            min_file_age_seconds=min_age,
        )


@dataclass(frozen=True)
class SorterConfig:
    """Resolved runtime configuration supporting one or many selected folders."""

    categories: dict[str, tuple[str, ...]]
    target_dir: Path | None = None
    folders: tuple[FolderRule, ...] | None = None
    fallback_category: str = "Other"
    ignore_extensions: tuple[str, ...] = DEFAULT_IGNORE_EXTENSIONS
    ignore_names: tuple[str, ...] = DEFAULT_IGNORE_NAMES
    ignore_patterns: tuple[str, ...] = DEFAULT_IGNORE_PATTERNS
    min_file_age_seconds: int = 5
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS
    duplicate_mode: str = "rename"
    notify_on_sort: bool = False
    max_history_batches: int = 50
    state_dir: Path = field(default_factory=lambda: DEFAULT_STATE_DIR)

    def __post_init__(self) -> None:
        resolved_state = Path(self.state_dir).expanduser().resolve()
        object.__setattr__(self, "state_dir", resolved_state)
        object.__setattr__(self, "duplicate_mode", normalize_duplicate_mode(self.duplicate_mode))
        object.__setattr__(self, "interval_seconds", max(1, int(self.interval_seconds)))
        object.__setattr__(self, "min_file_age_seconds", max(0, int(self.min_file_age_seconds)))
        object.__setattr__(self, "max_history_batches", max(1, int(self.max_history_batches)))

        if self.folders is None:
            base_target = Path(self.target_dir).expanduser().resolve() if self.target_dir else get_default_downloads_dir().resolve()
            resolved_folders: tuple[FolderRule, ...] = (FolderRule(path=base_target),)
            object.__setattr__(self, "folders", resolved_folders)
            object.__setattr__(self, "target_dir", base_target)
        else:
            resolved_folders = tuple(self.folders)
            object.__setattr__(self, "folders", resolved_folders)
            if self.target_dir is not None:
                object.__setattr__(self, "target_dir", Path(self.target_dir).expanduser().resolve())
            elif resolved_folders:
                object.__setattr__(self, "target_dir", resolved_folders[0].path)
            else:
                object.__setattr__(self, "target_dir", get_default_downloads_dir().resolve())

    @property
    def pid_file(self) -> Path:
        return self.state_dir / "download-sorter.pid"

    @property
    def log_file(self) -> Path:
        return self.state_dir / "download-sorter.log"

    @property
    def settings_file(self) -> Path:
        return self.state_dir / "settings.json"

    @property
    def history_file(self) -> Path:
        return self.state_dir / "history.json"

    @property
    def stats_file(self) -> Path:
        return self.state_dir / "stats.json"

    @property
    def user_rules_file(self) -> Path:
        return self.state_dir / "rules.json"

    def enabled_folders(self) -> tuple[FolderRule, ...]:
        assert self.folders is not None
        return tuple(f for f in self.folders if f.enabled)

    def extension_map(self) -> dict[str, str]:
        """Return a flat lowercase extension -> category lookup table."""
        mapping: dict[str, str] = {}
        for category, extensions in self.categories.items():
            for ext in extensions:
                normalized = _normalize_ext(ext)
                if normalized:
                    mapping[normalized] = category
        return mapping


def get_bundled_rules_path() -> Path:
    """Return the path to the read-only bundled default rules.json."""
    return bundle_root() / "config" / "rules.json"


def resolve_default_rules_path(state_dir: Path | None = None) -> Path:
    """Return user rules.json if it exists in state_dir, else bundled defaults."""
    base = (Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve()
    user_rules = base / "rules.json"
    if user_rules.is_file():
        return user_rules
    return get_bundled_rules_path()


def ensure_writable_rules_file(state_dir: Path | None = None, explicit_config: Path | None = None) -> Path:
    """Return a writable rules.json path, initializing from bundled defaults if needed."""
    if explicit_config is not None:
        resolved = Path(explicit_config).expanduser().resolve()
        if not resolved.is_file():
            resolved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(get_bundled_rules_path(), resolved)
        return resolved

    base = (Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve()
    user_rules = base / "rules.json"
    if not user_rules.is_file():
        base.mkdir(parents=True, exist_ok=True)
        shutil.copy2(get_bundled_rules_path(), user_rules)
    return user_rules


def load_raw_rules(rules_path: Path) -> dict[str, object]:
    """Read and validate raw rules JSON."""
    if not rules_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {rules_path}")
    raw = json.loads(rules_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid rules file (expected JSON object): {rules_path}")
    return raw


def save_rules(
    rules_path: Path,
    *,
    categories: dict[str, Sequence[str]],
    fallback_category: str = "Other",
    ignore_extensions: Sequence[str] = DEFAULT_IGNORE_EXTENSIONS,
    ignore_names: Sequence[str] = DEFAULT_IGNORE_NAMES,
    ignore_patterns: Sequence[str] = DEFAULT_IGNORE_PATTERNS,
    min_file_age_seconds: int = 5,
) -> Path:
    """Persist edited sorting rules cleanly to rules_path."""
    cleaned_categories: dict[str, list[str]] = {}
    for name, exts in categories.items():
        cat = str(name).strip()
        if not cat:
            continue
        seen: list[str] = []
        for ext in exts:
            norm = _normalize_ext(str(ext))
            if norm and norm not in seen:
                seen.append(norm)
        cleaned_categories[cat] = seen

    payload: dict[str, object] = {
        "categories": cleaned_categories,
        "fallback_category": fallback_category.strip() or "Other",
        "ignore_extensions": [
            e for e in (_normalize_ext(str(x)) for x in ignore_extensions) if e
        ],
        "ignore_names": [str(n).strip() for n in ignore_names if str(n).strip()],
        "ignore_patterns": [str(p).strip() for p in ignore_patterns if str(p).strip()],
        "min_file_age_seconds": max(0, int(min_file_age_seconds)),
    }
    return atomic_write_json(rules_path, payload)


def reset_rules_to_default(rules_path: Path) -> Path:
    """Overwrite rules_path with the bundled default rules.json."""
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(get_bundled_rules_path(), rules_path)
    return rules_path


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
    """Persist selected folders, schedule, and preferences atomically to settings.json."""
    assert config.folders is not None
    payload: dict[str, object] = {
        "target_dir": str(config.target_dir),
        "folders": [f.to_dict() for f in config.folders],
        "interval_seconds": config.interval_seconds,
        "dry_run": dry_run,
        "duplicate_mode": config.duplicate_mode,
        "notify_on_sort": config.notify_on_sort,
    }
    if config_path is not None:
        payload["config_path"] = str(Path(config_path).expanduser().resolve())
    return atomic_write_json(config.settings_file, payload)


def _dedupe_folders(folders: Sequence[FolderRule]) -> tuple[FolderRule, ...]:
    seen: set[Path] = set()
    result: list[FolderRule] = []
    for folder in folders:
        if folder.path in seen:
            continue
        seen.add(folder.path)
        result.append(folder)
    return tuple(result)


def load_config(
    config_path: Path | None = None,
    target_dir: Path | None = None,
    target_dirs: Sequence[Path] | None = None,
    folders: Sequence[FolderRule] | None = None,
    interval_seconds: int | None = None,
    duplicate_mode: str | None = None,
    notify_on_sort: bool | None = None,
    state_dir: Path | None = None,
    use_saved_settings: bool = False,
) -> SorterConfig:
    """Load rules and settings and return a resolved SorterConfig."""
    resolved_state_dir = (Path(state_dir) if state_dir else DEFAULT_STATE_DIR).expanduser().resolve()
    saved = load_saved_settings(resolved_state_dir) if use_saved_settings else {}

    if config_path is not None:
        resolved_config_path = Path(config_path).expanduser().resolve()
    elif saved.get("config_path"):
        candidate = Path(str(saved["config_path"])).expanduser().resolve()
        resolved_config_path = candidate if candidate.is_file() else resolve_default_rules_path(resolved_state_dir)
    else:
        resolved_config_path = resolve_default_rules_path(resolved_state_dir)

    raw = load_raw_rules(resolved_config_path)
    categories_raw = raw.get("categories", {})
    categories: dict[str, tuple[str, ...]] = {}
    if isinstance(categories_raw, dict):
        for name, exts in categories_raw.items():
            if isinstance(exts, list):
                categories[str(name)] = tuple(_normalize_ext(str(ext)) for ext in exts if _normalize_ext(str(ext)))

    resolved_folders: tuple[FolderRule, ...]
    if folders is not None:
        resolved_folders = _dedupe_folders(folders)
    elif target_dirs:
        resolved_folders = _dedupe_folders([FolderRule(path=Path(p)) for p in target_dirs])
    elif target_dir is not None:
        resolved_folders = (FolderRule(path=Path(target_dir)),)
    elif "folders" in saved and isinstance(saved["folders"], list):
        parsed: list[FolderRule] = []
        for entry in saved["folders"]:
            if isinstance(entry, dict) and entry.get("path"):
                try:
                    parsed.append(FolderRule.from_dict(entry))
                except (TypeError, ValueError):
                    continue
        resolved_folders = _dedupe_folders(parsed)
    elif saved.get("target_dir"):
        resolved_folders = (FolderRule(path=Path(str(saved["target_dir"]))),)
    else:
        resolved_folders = (FolderRule(path=get_default_downloads_dir()),)

    if interval_seconds is not None:
        resolved_interval = int(interval_seconds)
    elif saved.get("interval_seconds") is not None:
        try:
            resolved_interval = int(saved["interval_seconds"])  # type: ignore[arg-type]
        except (TypeError, ValueError):
            resolved_interval = DEFAULT_INTERVAL_SECONDS
    else:
        resolved_interval = DEFAULT_INTERVAL_SECONDS

    resolved_dup_mode = normalize_duplicate_mode(
        duplicate_mode if duplicate_mode is not None else str(saved.get("duplicate_mode", "rename"))
    )
    resolved_notify = bool(
        notify_on_sort if notify_on_sort is not None else saved.get("notify_on_sort", False)
    )

    ignore_exts_raw = raw.get("ignore_extensions", DEFAULT_IGNORE_EXTENSIONS)
    ignore_names_raw = raw.get("ignore_names", DEFAULT_IGNORE_NAMES)
    ignore_patterns_raw = raw.get("ignore_patterns", DEFAULT_IGNORE_PATTERNS)

    return SorterConfig(
        target_dir=resolved_folders[0].path if resolved_folders else get_default_downloads_dir(),
        folders=resolved_folders,
        categories=categories,
        fallback_category=str(raw.get("fallback_category", "Other")).strip() or "Other",
        ignore_extensions=tuple(
            _normalize_ext(str(ext)) for ext in ignore_exts_raw if _normalize_ext(str(ext))
        ) if isinstance(ignore_exts_raw, list) else DEFAULT_IGNORE_EXTENSIONS,
        ignore_names=tuple(str(name) for name in ignore_names_raw)
        if isinstance(ignore_names_raw, list)
        else DEFAULT_IGNORE_NAMES,
        ignore_patterns=tuple(str(pat) for pat in ignore_patterns_raw if str(pat).strip())
        if isinstance(ignore_patterns_raw, list)
        else DEFAULT_IGNORE_PATTERNS,
        min_file_age_seconds=int(raw.get("min_file_age_seconds", 5)),  # type: ignore[arg-type]
        interval_seconds=max(1, resolved_interval),
        duplicate_mode=resolved_dup_mode,
        notify_on_sort=resolved_notify,
        state_dir=resolved_state_dir,
    )


def export_profile(dest_path: Path, config: SorterConfig, rules_path: Path | None = None) -> Path:
    """Export settings and sorting rules together into a single JSON backup file."""
    effective_rules = rules_path if rules_path and rules_path.is_file() else resolve_default_rules_path(config.state_dir)
    raw_rules = load_raw_rules(effective_rules)
    assert config.folders is not None
    payload = {
        "format": "autosort-profile-v1",
        "settings": {
            "folders": [f.to_dict() for f in config.folders],
            "interval_seconds": config.interval_seconds,
            "duplicate_mode": config.duplicate_mode,
            "notify_on_sort": config.notify_on_sort,
        },
        "rules": raw_rules,
    }
    return atomic_write_json(Path(dest_path).expanduser().resolve(), payload)


def import_profile(
    src_path: Path,
    state_dir: Path | None = None,
    rules_path: Path | None = None,
) -> SorterConfig:
    """Import settings and sorting rules from an exported JSON backup file."""
    path = Path(src_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Backup file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid backup file: expected JSON object.")

    target_rules = ensure_writable_rules_file(state_dir=state_dir, explicit_config=rules_path)
    rules_data = data.get("rules")
    if isinstance(rules_data, dict):
        cats = rules_data.get("categories", {})
        if not isinstance(cats, dict):
            raise ValueError("Invalid backup file: 'rules.categories' must be an object.")
        save_rules(
            target_rules,
            categories={str(k): list(v) for k, v in cats.items() if isinstance(v, list)},
            fallback_category=str(rules_data.get("fallback_category", "Other")),
            ignore_extensions=list(rules_data.get("ignore_extensions", DEFAULT_IGNORE_EXTENSIONS)),
            ignore_names=list(rules_data.get("ignore_names", DEFAULT_IGNORE_NAMES)),
            ignore_patterns=list(rules_data.get("ignore_patterns", DEFAULT_IGNORE_PATTERNS)),
            min_file_age_seconds=int(rules_data.get("min_file_age_seconds", 5)),
        )

    settings_data = data.get("settings")
    if not isinstance(settings_data, dict):
        settings_data = {}
    parsed_folders: list[FolderRule] = []
    folders_raw = settings_data.get("folders", [])
    if isinstance(folders_raw, list):
        for entry in folders_raw:
            if isinstance(entry, dict) and entry.get("path"):
                parsed_folders.append(FolderRule.from_dict(entry))

    cfg = load_config(
        config_path=target_rules,
        folders=parsed_folders if "folders" in settings_data else None,
        interval_seconds=int(settings_data["interval_seconds"]) if settings_data.get("interval_seconds") else None,
        duplicate_mode=str(settings_data.get("duplicate_mode", "rename")),
        notify_on_sort=bool(settings_data.get("notify_on_sort", False)),
        state_dir=state_dir,
    )
    save_settings(cfg, config_path=target_rules)
    return cfg


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_IGNORE_EXTENSIONS",
    "DEFAULT_IGNORE_NAMES",
    "DEFAULT_IGNORE_PATTERNS",
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_STATE_DIR",
    "DUPLICATE_MODES",
    "DUPLICATE_MODE_LABELS",
    "PROJECT_ROOT",
    "SORT_MODES",
    "SORT_MODE_LABELS",
    "FolderRule",
    "SorterConfig",
    "ensure_writable_rules_file",
    "export_profile",
    "get_bundled_rules_path",
    "get_default_downloads_dir",
    "get_default_state_dir",
    "get_quick_add_folders",
    "import_profile",
    "load_config",
    "load_raw_rules",
    "load_saved_settings",
    "normalize_duplicate_mode",
    "normalize_sort_mode",
    "reset_rules_to_default",
    "resolve_default_rules_path",
    "save_rules",
    "save_settings",
]
