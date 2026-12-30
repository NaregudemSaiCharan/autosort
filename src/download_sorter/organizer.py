"""Core file-sorting engine for AutoSort (single & multi-folder)."""

from __future__ import annotations

import datetime as dt
import fnmatch
import hashlib
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import FolderRule, SorterConfig
from .history import (
    HistoryRecord,
    SortBatch,
    append_batch,
    new_batch_id,
    record_sort_stats,
)

logger = logging.getLogger("download_sorter")

_HASH_CHUNK_SIZE = 65536
_UNSAFE_FOLDER_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class MovePlanItem:
    """Structured item describing what a sort pass did or would do for one file."""

    source_folder: Path
    src: Path
    dst: Path | None
    category: str
    action: str  # "move" | "duplicate_move" | "duplicate_skip" | "skip" | "error"
    reason: str = ""
    will_create_folder: bool = False


@dataclass
class SortReport:
    """Summary of a single-folder or multi-folder sorting pass."""

    moved: list[tuple[Path, Path]] = field(default_factory=list)
    duplicates: list[tuple[Path, Path]] = field(default_factory=list)
    created_folders: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    errors: list[tuple[Path, str]] = field(default_factory=list)
    items: list[MovePlanItem] = field(default_factory=list)
    folder_paths: list[Path] = field(default_factory=list)
    batch_id: str = ""
    timestamp: float = field(default_factory=time.time)

    def summary(self, dry_run: bool = False) -> str:
        prefix = "[DRY RUN] " if dry_run else ""
        parts = [f"{prefix}moved={len(self.moved)}"]
        if self.duplicates:
            parts.append(f"duplicates={len(self.duplicates)}")
        parts.append(f"created_folders={len(self.created_folders)}")
        parts.append(f"skipped={len(self.skipped)}")
        parts.append(f"errors={len(self.errors)}")
        return ", ".join(parts)

    def merge(self, other: SortReport) -> None:
        self.moved.extend(other.moved)
        self.duplicates.extend(other.duplicates)
        for folder in other.created_folders:
            if folder not in self.created_folders:
                self.created_folders.append(folder)
        self.skipped.extend(other.skipped)
        self.errors.extend(other.errors)
        self.items.extend(other.items)
        for fp in other.folder_paths:
            if fp not in self.folder_paths:
                self.folder_paths.append(fp)


def sanitize_folder_name(name: str, fallback: str = "Other") -> str:
    """Ensure a category name is a safe single folder segment."""
    cleaned = _UNSAFE_FOLDER_CHARS.sub("_", name).strip().strip(".")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned


def resolve_category(file_path: Path, config: SorterConfig, ext_map: dict[str, str] | None = None) -> str:
    """Determine the category subfolder name for a file.

    Checks compound extensions (e.g. '.tar.gz') before simple extensions ('.gz').
    """
    lookup = ext_map if ext_map is not None else config.extension_map()
    name_lower = file_path.name.lower()

    for suffix in sorted((k for k in lookup if k.count(".") > 1), key=len, reverse=True):
        if name_lower.endswith(suffix):
            return sanitize_folder_name(lookup[suffix], config.fallback_category)

    return sanitize_folder_name(
        lookup.get(file_path.suffix.lower(), config.fallback_category),
        config.fallback_category,
    )


def resolve_destination_dir(
    file_path: Path,
    folder_rule: FolderRule,
    config: SorterConfig,
    ext_map: dict[str, str] | None = None,
) -> tuple[Path, str]:
    """Return (destination_directory, category_label) according to folder_rule.sort_mode."""
    base_dest = folder_rule.effective_destination
    category = resolve_category(file_path, config, ext_map)

    if folder_rule.sort_mode == "category":
        return base_dest / category, category

    try:
        mtime = file_path.stat().st_mtime
    except OSError:
        mtime = time.time()
    file_dt = dt.datetime.fromtimestamp(mtime)

    if folder_rule.sort_mode == "date":
        year = file_dt.strftime("%Y")
        month = file_dt.strftime("%m")
        return base_dest / year / month, f"{year}/{month}"

    # category_date
    ym = file_dt.strftime("%Y-%m")
    return base_dest / category / ym, f"{category}/{ym}"


def unique_destination(dest_dir: Path, filename: str) -> Path:
    """Return a non-colliding path inside dest_dir, preserving compound extensions."""
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate

    path_obj = Path(filename)
    suffixes = path_obj.suffixes
    if len(suffixes) >= 2 and suffixes[-2].lower() == ".tar":
        compound_suffix = "".join(suffixes[-2:])
        stem = filename[: -len(compound_suffix)]
        suffix = compound_suffix
    else:
        stem = path_obj.stem
        suffix = path_obj.suffix

    counter = 1
    while True:
        candidate = dest_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def files_are_identical(first: Path, second: Path) -> bool:
    """Return True if two regular files have identical size and SHA-256 content."""
    try:
        if first.stat().st_size != second.stat().st_size:
            return False
        return _sha256_file(first) == _sha256_file(second)
    except OSError:
        return False


def _is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def should_skip(
    file_path: Path,
    config: SorterConfig,
    now: float,
    extra_ignore_patterns: tuple[str, ...] = (),
    min_age_override: int | None = None,
) -> str | None:
    """Return a skip reason if the entry should be left untouched, else None."""
    if not file_path.is_file() or file_path.is_symlink():
        return "not a regular file"

    name = file_path.name
    name_lower = name.lower()
    if name.startswith("."):
        return "hidden file"

    ignore_names_lower = {n.lower() for n in config.ignore_names}
    if name_lower in ignore_names_lower:
        return "ignored name"

    for ext in config.ignore_extensions:
        norm = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        if name_lower.endswith(norm):
            return "incomplete/temporary download"

    for pattern in (*config.ignore_patterns, *extra_ignore_patterns):
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(name_lower, pattern.lower()):
            return f"matched ignore pattern '{pattern}'"

    if _is_inside(file_path, config.state_dir):
        return "internal AutoSort state file"

    min_age = config.min_file_age_seconds if min_age_override is None else min_age_override
    if min_age > 0:
        try:
            age = now - file_path.stat().st_mtime
        except OSError as exc:
            return f"stat failed: {exc}"
        if age < min_age:
            return "file modified too recently"

    return None


def _missing_parent_dirs(dest_dir: Path, base_dest: Path) -> list[Path]:
    """Return directories from base_dest down to dest_dir that do not yet exist."""
    missing: list[Path] = []
    current = dest_dir
    while current != base_dest and current != current.parent:
        if not current.exists():
            missing.append(current)
        current = current.parent
    if not base_dest.exists():
        missing.append(base_dest)
    missing.reverse()
    return missing


def sort_folder(
    folder_rule: FolderRule,
    config: SorterConfig,
    dry_run: bool = False,
    now: float | None = None,
) -> SortReport:
    """Sort top-level files in a single FolderRule into organized subfolders."""
    report = SortReport(folder_paths=[folder_rule.path])
    target_dir = folder_rule.path

    if not target_dir.exists():
        logger.warning("Target directory does not exist: %s", target_dir)
        report.errors.append((target_dir, "target directory does not exist"))
        report.items.append(
            MovePlanItem(
                source_folder=target_dir,
                src=target_dir,
                dst=None,
                category="",
                action="error",
                reason="target directory does not exist",
            )
        )
        return report

    if not target_dir.is_dir():
        logger.warning("Target path is not a directory: %s", target_dir)
        report.errors.append((target_dir, "target path is not a directory"))
        return report

    current_time = time.time() if now is None else now
    ext_map = config.extension_map()
    base_dest = folder_rule.effective_destination
    predicted_created: set[Path] = set()

    try:
        entries = sorted(target_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        logger.error("Failed to list '%s': %s", target_dir, exc)
        report.errors.append((target_dir, str(exc)))
        return report

    for entry in entries:
        reason = should_skip(
            entry,
            config,
            current_time,
            extra_ignore_patterns=folder_rule.ignore_patterns,
            min_age_override=folder_rule.min_file_age_seconds,
        )
        if reason is not None:
            report.skipped.append((entry, reason))
            report.items.append(
                MovePlanItem(
                    source_folder=target_dir,
                    src=entry,
                    dst=None,
                    category="",
                    action="skip",
                    reason=reason,
                )
            )
            continue

        dest_dir, category_label = resolve_destination_dir(entry, folder_rule, config, ext_map)
        action = "move"

        try:
            existing_candidate = dest_dir / entry.name
            if (
                config.duplicate_mode != "rename"
                and existing_candidate.is_file()
                and existing_candidate.resolve() != entry.resolve()
                and files_are_identical(entry, existing_candidate)
            ):
                if config.duplicate_mode == "skip":
                    skip_reason = f"identical file already in '{category_label}'"
                    report.skipped.append((entry, skip_reason))
                    report.items.append(
                        MovePlanItem(
                            source_folder=target_dir,
                            src=entry,
                            dst=existing_candidate,
                            category=category_label,
                            action="duplicate_skip",
                            reason=skip_reason,
                        )
                    )
                    continue
                if config.duplicate_mode == "duplicates_folder":
                    dest_dir = base_dest / "Duplicates"
                    category_label = "Duplicates"
                    action = "duplicate_move"

            missing_dirs = [
                d for d in _missing_parent_dirs(dest_dir, base_dest) if d not in predicted_created
            ]
            will_create = bool(missing_dirs)

            if missing_dirs:
                if not dry_run:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                for created in missing_dirs:
                    predicted_created.add(created)
                    report.created_folders.append(created)
                    logger.info("%sCreated folder: %s", "[DRY RUN] " if dry_run else "", created)

            dest_path = unique_destination(dest_dir, entry.name)
            if not dry_run:
                shutil.move(str(entry), str(dest_path))

            if action == "duplicate_move":
                report.duplicates.append((entry, dest_path))
                label = "Moved duplicate"
            else:
                report.moved.append((entry, dest_path))
                label = "Moved"

            report.items.append(
                MovePlanItem(
                    source_folder=target_dir,
                    src=entry,
                    dst=dest_path,
                    category=category_label,
                    action=action,
                    will_create_folder=will_create,
                )
            )
            logger.info(
                "%s%s [%s] '%s' -> '%s/%s'",
                "[DRY RUN] " if dry_run else "",
                label,
                folder_rule.display_label,
                entry.name,
                category_label,
                dest_path.name,
            )
        except Exception as exc:
            logger.error("Failed to move '%s': %s", entry, exc)
            report.errors.append((entry, str(exc)))
            report.items.append(
                MovePlanItem(
                    source_folder=target_dir,
                    src=entry,
                    dst=None,
                    category=category_label,
                    action="error",
                    reason=str(exc),
                )
            )

    logger.info("Sort pass complete for '%s': %s", folder_rule.display_label, report.summary(dry_run=dry_run))
    return report


def sort_all_folders(
    config: SorterConfig,
    dry_run: bool = False,
    now: float | None = None,
    only_enabled: bool = True,
    record_history: bool = True,
) -> SortReport:
    """Sort all configured (enabled) folders, isolate errors, and persist history/stats."""
    assert config.folders is not None
    selected = config.enabled_folders() if only_enabled else config.folders
    combined = SortReport(batch_id=new_batch_id(), timestamp=time.time() if now is None else now)

    if not selected:
        logger.info("No enabled folders configured to sort.")
        return combined

    for folder_rule in selected:
        folder_report = sort_folder(folder_rule, config, dry_run=dry_run, now=now)
        combined.merge(folder_report)

    if not dry_run and record_history:
        history_records = tuple(
            HistoryRecord(
                src=str(item.src),
                dst=str(item.dst),
                folder=str(item.source_folder),
                category=item.category,
                action="duplicate" if item.action == "duplicate_move" else "moved",
            )
            for item in combined.items
            if item.action in ("move", "duplicate_move") and item.dst is not None
        )
        if history_records:
            batch = SortBatch(
                batch_id=combined.batch_id,
                timestamp=combined.timestamp,
                folder_paths=tuple(str(p) for p in combined.folder_paths),
                records=history_records,
                created_folders=tuple(str(p) for p in combined.created_folders),
            )
            try:
                append_batch(config.history_file, batch, max_batches=config.max_history_batches)
            except OSError as exc:
                logger.warning("Could not write sort history: %s", exc)

        try:
            record_sort_stats(
                config.stats_file,
                moved_count=len(combined.moved),
                duplicate_count=len(combined.duplicates),
                summary_text=combined.summary(dry_run=False),
                timestamp=combined.timestamp,
            )
        except OSError as exc:
            logger.warning("Could not update stats: %s", exc)

    return combined


def sort_downloads(config: SorterConfig, dry_run: bool = False, now: float | None = None) -> SortReport:
    """Backward-compatible entry point: sorts all enabled folders in config."""
    return sort_all_folders(config, dry_run=dry_run, now=now, only_enabled=True, record_history=True)
