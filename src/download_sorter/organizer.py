"""Core file-sorting engine for Download Sorter."""

from __future__ import annotations

import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import SorterConfig

logger = logging.getLogger("download_sorter")


@dataclass
class SortReport:
    """Summary of a single sorting pass."""

    moved: list[tuple[Path, Path]] = field(default_factory=list)
    created_folders: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    errors: list[tuple[Path, str]] = field(default_factory=list)

    def summary(self, dry_run: bool = False) -> str:
        prefix = "[DRY RUN] " if dry_run else ""
        return (
            f"{prefix}moved={len(self.moved)}, "
            f"created_folders={len(self.created_folders)}, "
            f"skipped={len(self.skipped)}, "
            f"errors={len(self.errors)}"
        )


def resolve_category(file_path: Path, config: SorterConfig, ext_map: dict[str, str] | None = None) -> str:
    """Determine the destination folder name for a file.

    Checks compound extensions (e.g. '.tar.gz') before simple extensions ('.gz').
    """
    lookup = ext_map if ext_map is not None else config.extension_map()
    name_lower = file_path.name.lower()

    # Check longest matching suffix first so compound extensions like .tar.gz win.
    for suffix in sorted((k for k in lookup if k.count(".") > 1), key=len, reverse=True):
        if name_lower.endswith(suffix):
            return lookup[suffix]

    return lookup.get(file_path.suffix.lower(), config.fallback_category)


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


def should_skip(file_path: Path, config: SorterConfig, now: float) -> str | None:
    """Return a skip reason if the entry should be left untouched, else None."""
    if not file_path.is_file() or file_path.is_symlink():
        return "not a regular file"

    name = file_path.name
    if name.startswith("."):
        return "hidden file"

    if name in config.ignore_names:
        return "ignored name"

    if file_path.suffix.lower() in config.ignore_extensions:
        return "incomplete/temporary download"

    if config.min_file_age_seconds > 0:
        try:
            age = now - file_path.stat().st_mtime
        except OSError as exc:
            return f"stat failed: {exc}"
        if age < config.min_file_age_seconds:
            return "file modified too recently"

    return None


def sort_downloads(config: SorterConfig, dry_run: bool = False, now: float | None = None) -> SortReport:
    """Sort top-level files in config.target_dir into category subfolders."""
    report = SortReport()
    target_dir = config.target_dir

    if not target_dir.exists():
        logger.warning("Target directory does not exist: %s", target_dir)
        report.errors.append((target_dir, "target directory does not exist"))
        return report

    current_time = time.time() if now is None else now
    ext_map = config.extension_map()

    for entry in sorted(target_dir.iterdir(), key=lambda p: p.name.lower()):
        reason = should_skip(entry, config, current_time)
        if reason is not None:
            report.skipped.append((entry, reason))
            continue

        category = resolve_category(entry, config, ext_map)
        dest_dir = target_dir / category

        try:
            if not dest_dir.exists():
                if not dry_run:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                report.created_folders.append(dest_dir)
                logger.info("%sCreated folder: %s", "[DRY RUN] " if dry_run else "", dest_dir)

            dest_path = unique_destination(dest_dir, entry.name)
            if not dry_run:
                shutil.move(str(entry), str(dest_path))

            report.moved.append((entry, dest_path))
            logger.info(
                "%sMoved '%s' -> '%s/%s'",
                "[DRY RUN] " if dry_run else "",
                entry.name,
                category,
                dest_path.name,
            )
        except Exception as exc:
            logger.error("Failed to move '%s': %s", entry, exc)
            report.errors.append((entry, str(exc)))

    logger.info("Sort pass complete: %s", report.summary(dry_run=dry_run))
    return report
