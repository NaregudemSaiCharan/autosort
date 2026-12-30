"""Persistent move history, undo engine, empty-folder cleanup, and statistics."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence


def atomic_write_json(path: Path, payload: object) -> Path:
    """Atomically write JSON data to disk so crashes cannot corrupt state files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return path


@dataclass(frozen=True)
class HistoryRecord:
    """Single file move recorded for undo support."""

    src: str
    dst: str
    folder: str
    category: str
    action: str = "moved"

    def to_dict(self) -> dict[str, str]:
        return {
            "src": self.src,
            "dst": self.dst,
            "folder": self.folder,
            "category": self.category,
            "action": self.action,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> HistoryRecord:
        return cls(
            src=str(data["src"]),
            dst=str(data["dst"]),
            folder=str(data.get("folder", "")),
            category=str(data.get("category", "")),
            action=str(data.get("action", "moved")),
        )


@dataclass(frozen=True)
class SortBatch:
    """A single sorting pass that can be undone atomically as a group."""

    batch_id: str
    timestamp: float
    folder_paths: tuple[str, ...]
    records: tuple[HistoryRecord, ...]
    created_folders: tuple[str, ...] = ()

    @property
    def moved_count(self) -> int:
        return sum(1 for r in self.records if r.action == "moved")

    @property
    def duplicate_count(self) -> int:
        return sum(1 for r in self.records if r.action == "duplicate")

    def to_dict(self) -> dict[str, object]:
        return {
            "batch_id": self.batch_id,
            "timestamp": self.timestamp,
            "folder_paths": list(self.folder_paths),
            "records": [r.to_dict() for r in self.records],
            "created_folders": list(self.created_folders),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> SortBatch:
        records_raw = data.get("records", [])
        records = tuple(
            HistoryRecord.from_dict(item)
            for item in records_raw
            if isinstance(item, dict) and "src" in item and "dst" in item
        ) if isinstance(records_raw, list) else ()
        folder_paths_raw = data.get("folder_paths", [])
        folder_paths = tuple(str(p) for p in folder_paths_raw) if isinstance(folder_paths_raw, list) else ()
        created_raw = data.get("created_folders", [])
        created_folders = tuple(str(p) for p in created_raw) if isinstance(created_raw, list) else ()
        return cls(
            batch_id=str(data.get("batch_id", uuid.uuid4().hex[:8])),
            timestamp=float(data.get("timestamp", 0.0)),  # type: ignore[arg-type]
            folder_paths=folder_paths,
            records=records,
            created_folders=created_folders,
        )


@dataclass
class UndoReport:
    """Summary of an undo operation."""

    batch_id: str
    restored: list[tuple[Path, Path]] = field(default_factory=list)
    removed_folders: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    errors: list[tuple[Path, str]] = field(default_factory=list)

    def summary(self, dry_run: bool = False) -> str:
        prefix = "[DRY RUN] " if dry_run else ""
        return (
            f"{prefix}batch={self.batch_id}, "
            f"restored={len(self.restored)}, "
            f"removed_folders={len(self.removed_folders)}, "
            f"skipped={len(self.skipped)}, "
            f"errors={len(self.errors)}"
        )


@dataclass(frozen=True)
class StatsSnapshot:
    """Lifetime sorting statistics persisted in stats.json."""

    total_moved: int = 0
    total_duplicates: int = 0
    total_batches: int = 0
    last_sort_timestamp: float | None = None
    last_sort_summary: str = ""
    next_run_timestamp: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "total_moved": self.total_moved,
            "total_duplicates": self.total_duplicates,
            "total_batches": self.total_batches,
            "last_sort_timestamp": self.last_sort_timestamp,
            "last_sort_summary": self.last_sort_summary,
            "next_run_timestamp": self.next_run_timestamp,
        }


def new_batch_id() -> str:
    """Return a short unique batch identifier."""
    return uuid.uuid4().hex[:8]


def _unique_restore_path(target: Path) -> Path:
    """Avoid overwriting if a newer file now occupies the original path."""
    if not target.exists():
        return target

    suffixes = target.suffixes
    if len(suffixes) >= 2 and suffixes[-2].lower() == ".tar":
        compound = "".join(suffixes[-2:])
        stem = target.name[: -len(compound)]
        suffix = compound
    else:
        stem = target.stem
        suffix = target.suffix

    counter = 1
    while True:
        candidate = target.parent / f"{stem} (restored {counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def load_history(history_file: Path) -> list[SortBatch]:
    """Load persisted sort batches, newest first."""
    if not history_file.is_file():
        return []
    try:
        raw = json.loads(history_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    batches: list[SortBatch] = []
    for item in raw:
        if isinstance(item, dict):
            try:
                batches.append(SortBatch.from_dict(item))
            except (TypeError, ValueError):
                continue
    return batches


def append_batch(history_file: Path, batch: SortBatch, max_batches: int = 50) -> None:
    """Prepend a new batch record and cap history length."""
    if not batch.records:
        return
    batches = load_history(history_file)
    batches.insert(0, batch)
    trimmed = batches[: max(1, max_batches)]
    atomic_write_json(history_file, [b.to_dict() for b in trimmed])


def undo_batch(
    history_file: Path,
    batch_id: str | None = None,
    dry_run: bool = False,
) -> UndoReport:
    """Restore files moved in the specified batch (or most recent batch if None)."""
    batches = load_history(history_file)
    if not batches:
        return UndoReport(batch_id=batch_id or "none", errors=[(history_file, "No sort history available to undo")])

    target_index = 0
    if batch_id is not None:
        target_index = next((i for i, b in enumerate(batches) if b.batch_id == batch_id), -1)
        if target_index < 0:
            return UndoReport(batch_id=batch_id, errors=[(history_file, f"Batch '{batch_id}' not found in history")])

    batch = batches[target_index]
    report = UndoReport(batch_id=batch.batch_id)

    for rec in reversed(batch.records):
        dst_path = Path(rec.dst)
        orig_path = Path(rec.src)
        if not dst_path.exists():
            report.skipped.append((dst_path, "file no longer exists at destination"))
            continue

        restore_path = _unique_restore_path(orig_path)
        try:
            if not dry_run:
                restore_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst_path), str(restore_path))
            report.restored.append((dst_path, restore_path))
        except Exception as exc:
            report.errors.append((dst_path, str(exc)))

    # Remove empty folders created by this batch (deepest path first).
    created_sorted = sorted(
        {Path(p) for p in batch.created_folders},
        key=lambda p: len(p.parts),
        reverse=True,
    )
    for folder in created_sorted:
        if not folder.exists() or not folder.is_dir():
            continue
        try:
            remaining = list(folder.iterdir())
            if not remaining:
                if not dry_run:
                    folder.rmdir()
                report.removed_folders.append(folder)
            elif dry_run:
                # Predict cleanup if every remaining file in folder is being restored.
                restored_sources = {src for src, _ in report.restored}
                if all(item in restored_sources for item in remaining):
                    report.removed_folders.append(folder)
        except OSError:
            continue

    if not dry_run:
        # Keep batch in history only if some entries failed to move back; otherwise remove it.
        if report.errors:
            remaining_records = tuple(
                rec for rec in batch.records if any(Path(rec.dst) == err_p for err_p, _ in report.errors)
            )
            batches[target_index] = SortBatch(
                batch_id=batch.batch_id,
                timestamp=batch.timestamp,
                folder_paths=batch.folder_paths,
                records=remaining_records,
                created_folders=batch.created_folders,
            )
        else:
            batches.pop(target_index)
        atomic_write_json(history_file, [b.to_dict() for b in batches])

    return report


def clean_empty_folders(folders: Sequence[Path], dry_run: bool = False) -> list[Path]:
    """Remove empty non-hidden subdirectories inside the given root folders (never roots)."""
    removed: list[Path] = []
    for root in folders:
        if not root.exists() or not root.is_dir():
            continue
        # Walk bottom-up so nested empty date subfolders collapse cleanly.
        for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
            current = Path(dirpath)
            if current == root:
                continue
            rel_parts = current.relative_to(root).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            try:
                if not any(current.iterdir()):
                    if not dry_run:
                        current.rmdir()
                    removed.append(current)
            except OSError:
                continue
    return removed


def load_stats(stats_file: Path) -> StatsSnapshot:
    """Load lifetime sorting statistics from stats.json."""
    if not stats_file.is_file():
        return StatsSnapshot()
    try:
        raw = json.loads(stats_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return StatsSnapshot()
    if not isinstance(raw, dict):
        return StatsSnapshot()
    last_ts = raw.get("last_sort_timestamp")
    next_ts = raw.get("next_run_timestamp")
    return StatsSnapshot(
        total_moved=int(raw.get("total_moved", 0) or 0),
        total_duplicates=int(raw.get("total_duplicates", 0) or 0),
        total_batches=int(raw.get("total_batches", 0) or 0),
        last_sort_timestamp=float(last_ts) if isinstance(last_ts, (int, float)) else None,
        last_sort_summary=str(raw.get("last_sort_summary", "")),
        next_run_timestamp=float(next_ts) if isinstance(next_ts, (int, float)) else None,
    )


def record_sort_stats(
    stats_file: Path,
    moved_count: int,
    duplicate_count: int,
    summary_text: str,
    timestamp: float | None = None,
) -> StatsSnapshot:
    """Update stats.json after a real sorting pass."""
    current = load_stats(stats_file)
    ts = time.time() if timestamp is None else timestamp
    updated = StatsSnapshot(
        total_moved=current.total_moved + max(0, moved_count),
        total_duplicates=current.total_duplicates + max(0, duplicate_count),
        total_batches=current.total_batches + (1 if (moved_count + duplicate_count) > 0 else 0),
        last_sort_timestamp=ts,
        last_sort_summary=summary_text,
        next_run_timestamp=current.next_run_timestamp,
    )
    atomic_write_json(stats_file, updated.to_dict())
    return updated


def set_next_run_timestamp(stats_file: Path, next_run_timestamp: float | None) -> None:
    """Persist the daemon's next scheduled run timestamp for UI countdown display."""
    current = load_stats(stats_file)
    updated = StatsSnapshot(
        total_moved=current.total_moved,
        total_duplicates=current.total_duplicates,
        total_batches=current.total_batches,
        last_sort_timestamp=current.last_sort_timestamp,
        last_sort_summary=current.last_sort_summary,
        next_run_timestamp=next_run_timestamp,
    )
    atomic_write_json(stats_file, updated.to_dict())
