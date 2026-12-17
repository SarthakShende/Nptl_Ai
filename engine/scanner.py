from __future__ import annotations

import os
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .checkpoint import CheckpointManager
from .classifier import FileClassifier
from .database import Database
from .metadata import extract_metadata
from .safety import validate_source_path
from .utils import (
    file_id_for,
    is_symlink_or_junction,
    normalize_ext,
    safe_relpath,
    sanitize_text,
    to_long_path,
    utc_now,
)


@dataclass
class ScanStats:
    files_discovered: int = 0
    files_recorded: int = 0
    files_skipped_existing: int = 0
    directories_completed: int = 0
    directories_pending: int = 0
    errors: int = 0
    last_checkpoint_at: Optional[str] = None
    current_directory: Optional[str] = None
    last_processed_path: Optional[str] = None


class GracefulStop(Exception):
    pass


class ScanController:
    def __init__(self) -> None:
        self.stop_requested = False
        self.pause_requested = False
        self._lock = threading.Lock()

    def request_pause(self) -> None:
        with self._lock:
            self.pause_requested = True
            self.stop_requested = True

    def request_stop(self) -> None:
        with self._lock:
            self.stop_requested = True

    def should_stop(self) -> bool:
        with self._lock:
            return self.stop_requested

    def is_pause(self) -> bool:
        with self._lock:
            return self.pause_requested


class DirectoryScanner:
    def __init__(
        self,
        db: Database,
        checkpoint: CheckpointManager,
        config: Dict[str, Any],
        scan_id: str,
        dataset_root: Path,
        controller: Optional[ScanController] = None,
        console: Any = None,
    ) -> None:
        self.db = db
        self.checkpoint = checkpoint
        self.config = config
        self.scan_id = scan_id
        self.dataset_root = Path(dataset_root)
        self.controller = controller or ScanController()
        self.console = console
        self.classifier = FileClassifier(config.get("file_categories"))
        self.batch_size = int(config.get("batch_size", 500))
        self.checkpoint_interval = int(config.get("checkpoint_interval_seconds", 30))
        self.follow_symlinks = bool(config.get("follow_symlinks", False))
        self.stats = ScanStats()
        self._last_checkpoint_time = time.monotonic()
        self._last_ui_time = 0.0
        self._start_time = time.monotonic()
        self._seen_in_run: set[str] = set()  # for current directory dedupe only

    def _log(self, msg: str) -> None:
        if self.console:
            try:
                self.console.info(msg)
            except Exception:
                pass

    def _ui_update(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_ui_time) < 2.0:
            return
        self._last_ui_time = now
        if self.console:
            try:
                self.console.progress(self.stats, self._start_time)
            except Exception:
                pass

    def _checkpoint(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_checkpoint_time) < self.checkpoint_interval:
            return
        # Refresh counts from DB for authority
        counts = self.db.get_scan_counts(self.scan_id)
        self.stats.directories_completed = counts["dirs_completed"]
        self.stats.directories_pending = counts["dirs_pending"]
        self.stats.errors = counts["errors"]
        # files_recorded is authoritative from DB count; but keep incremental too
        self.stats.files_recorded = counts["inventory"]
        cp = {
            "scan_id": self.scan_id,
            "dataset_root": str(self.dataset_root),
            "status": "RUNNING",
            "current_directory": self.stats.current_directory,
            "last_processed_path": self.stats.last_processed_path,
            "directories_completed": self.stats.directories_completed,
            "directories_pending": self.stats.directories_pending,
            "files_discovered": self.stats.files_discovered,
            "files_recorded": self.stats.files_recorded,
            "error_count": self.stats.errors,
            "started_at": self.checkpoint.load().get("started_at") if self.checkpoint.load() else utc_now(),
            "updated_at": utc_now(),
            "last_resume_at": (self.checkpoint.load() or {}).get("last_resume_at"),
            "configuration_hash": self.config.get("_config_hash"),
        }
        self.checkpoint.save(cp)
        self.db.save_checkpoint(
            self.scan_id,
            current_directory=self.stats.current_directory,
            last_processed_path=self.stats.last_processed_path,
            directories_completed=self.stats.directories_completed,
            directories_pending=self.stats.directories_pending,
            files_discovered=self.stats.files_discovered,
            files_recorded=self.stats.files_recorded,
            error_count=self.stats.errors,
        )
        self.stats.last_checkpoint_at = cp["updated_at"]
        self._last_checkpoint_time = now
        self._ui_update(force=True)

    def _record_error(self, rel_path: Optional[str], err: Exception, error_type: str = "scan_error") -> None:
        self.stats.errors += 1
        try:
            self.db.log_error(self.scan_id, rel_path, error_type, f"{type(err).__name__}: {err}")
        except Exception:
            # last resort: don't crash scan for logging failure
            pass

    def _should_skip_dir(self, dir_path: Path) -> bool:
        if self.follow_symlinks:
            return False
        try:
            if is_symlink_or_junction(dir_path):
                return True
        except Exception:
            return True
        return False

    def _dir_status(self, rel_path: str) -> Optional[str]:
        row = self.db.get_directory(self.scan_id, rel_path)
        return row["status"] if row else None

    def _flush_file_batch(self, batch: List[Dict[str, Any]]) -> None:
        if not batch:
            return
        try:
            inserted, ignored = self.db.insert_inventory_batch(self.scan_id, batch)
            self.stats.files_recorded += inserted
            self.stats.files_skipped_existing += ignored
        except Exception as e:
            # Try row-by-row to salvage good records
            for row in batch:
                try:
                    inserted, ignored = self.db.insert_inventory_batch(self.scan_id, [row])
                    self.stats.files_recorded += inserted
                    self.stats.files_skipped_existing += ignored
                except Exception as e2:
                    self._record_error(row.get("relative_path"), e2, "db_insert_error")
        finally:
            batch.clear()

    def scan(self) -> ScanStats:
        root = validate_source_path(self.dataset_root)
        if not root.exists():
            raise FileNotFoundError(f"Dataset root does not exist: {root}")
        if not root.is_dir():
            raise NotADirectoryError(f"Dataset root is not a directory: {root}")

        # Resume prep: reset any in_progress directories to pending
        reset = self.db.reset_in_progress_directories(self.scan_id)
        if reset:
            self._log(f"Reset {reset} in-progress directories to pending for resume.")

        # Load existing counters from DB/checkpoint
        counts = self.db.get_scan_counts(self.scan_id)
        self.stats.directories_completed = counts["dirs_completed"]
        self.stats.directories_pending = counts["dirs_pending"]
        self.stats.errors = counts["errors"]
        self.stats.files_recorded = counts["inventory"]
        # files_discovered is best-effort from checkpoint
        cp = self.checkpoint.load() or {}
        self.stats.files_discovered = int(cp.get("files_discovered", 0))

        # Iterative DFS stack of absolute Paths
        stack: List[Path] = [root]
        self._start_time = time.monotonic()
        self._last_checkpoint_time = time.monotonic()
        self._ui_update(force=True)

        while stack:
            if self.controller.should_stop():
                raise GracefulStop("Stop requested")

            current = stack.pop()
            try:
                rel_dir = "." if current == root else safe_relpath(current, root)
            except Exception as e:
                self._record_error(str(current), e, "path_error")
                continue

            # Root is always processed; for others check completion/skip rules
            if current != root:
                # Skip symlinks/junctions
                if self._should_skip_dir(current):
                    self.db.mark_directory_status(self.scan_id, rel_dir, "completed", error_message="skipped_symlink_or_junction")
                    continue

                status = self._dir_status(rel_dir)
                if status == "completed":
                    # Do not scandir completed subtree (big resume win)
                    continue
                # mark in-progress
                self.db.mark_directory_status(self.scan_id, rel_dir, "in_progress")
            else:
                # ensure root recorded
                self.db.mark_directory_status(self.scan_id, ".", "in_progress")

            self.stats.current_directory = rel_dir
            self._ui_update()

            batch: List[Dict[str, Any]] = []
            dir_had_error = False
            try:
                with os.scandir(to_long_path(current)) as it:
                    # Collect entries; to keep deterministic order sort by name
                    entries = []
                    try:
                        for entry in it:
                            entries.append(entry)
                    except Exception as e:
                        dir_had_error = True
                        self._record_error(rel_dir, e, "scandir_iter_error")
                    entries.sort(key=lambda e: (not _entry_is_dir_safe(e, self.follow_symlinks), e.name.lower()))

                    for entry in entries:
                        if self.controller.should_stop():
                            # flush what we have before stopping
                            self._flush_file_batch(batch)
                            self._checkpoint(force=True)
                            raise GracefulStop("Stop requested")

                        try:
                            entry_path = Path(entry.path)
                            # Use rel path from root for stable key
                            try:
                                rel_path = safe_relpath(entry_path, root)
                            except Exception:
                                rel_path = os.path.relpath(str(entry_path), str(root)).replace("\\", "/")

                            if _entry_is_dir_safe(entry, self.follow_symlinks):
                                # Directory
                                if not self.follow_symlinks and _entry_is_symlink_or_junction(entry):
                                    self.db.mark_directory_status(self.scan_id, rel_path, "completed", error_message="skipped_symlink_or_junction")
                                    continue
                                # If already completed, skip entirely
                                st = self._dir_status(rel_path)
                                if st == "completed":
                                    continue
                                # Ensure directory record exists as pending
                                if st is None:
                                    self.db.mark_directory_status(self.scan_id, rel_path, "pending")
                                stack.append(entry_path)
                                continue

                            # File (or other non-dir)
                            if not entry.is_file(follow_symlinks=self.follow_symlinks):
                                # Skip special files but don't error
                                continue

                            self.stats.files_discovered += 1
                            # Skip if already in DB (idempotent resume)
                            if self.db.has_inventory_path(self.scan_id, rel_path):
                                self.stats.files_skipped_existing += 1
                                continue

                            stat = None
                            try:
                                stat = entry.stat(follow_symlinks=self.follow_symlinks)
                            except Exception:
                                try:
                                    stat = os.stat(to_long_path(entry_path), follow_symlinks=self.follow_symlinks)
                                except Exception as e:
                                    self._record_error(rel_path, e, "stat_error")

                            size_bytes = int(stat.st_size) if stat is not None else None
                            mtime = _iso_from_ts(getattr(stat, "st_mtime_ns", None), getattr(stat, "st_mtime", None))
                            ctime = _iso_from_ts(getattr(stat, "st_ctime_ns", None), getattr(stat, "st_ctime", None))
                            filename = sanitize_text(entry.name) or entry.name
                            extension = normalize_ext(filename)
                            category = self.classifier.classify(filename)
                            meta = extract_metadata(rel_path)
                            abs_path = str(entry_path)
                            row = {
                                "file_id": file_id_for(rel_path, size_bytes, getattr(stat, "st_mtime_ns", None) if stat else None),
                                "relative_path": sanitize_text(rel_path) or rel_path,
                                "absolute_path": sanitize_text(abs_path) or abs_path,
                                "filename": filename,
                                "extension": extension,
                                "category": category,
                                "size_bytes": size_bytes,
                                "modified_at": mtime,
                                "created_at": ctime,
                                "course_id_candidate": meta.course_id_candidate,
                                "course_title_candidate": meta.course_title_candidate,
                                "lecture_number_candidate": meta.lecture_number_candidate,
                                "metadata_status": meta.metadata_status,
                                "processing_status": "pending",
                                "discovered_at": utc_now(),
                            }
                            batch.append(row)
                            self.stats.last_processed_path = rel_path

                            if len(batch) >= self.batch_size:
                                self._flush_file_batch(batch)
                                self._checkpoint()

                        except GracefulStop:
                            raise
                        except Exception as e:
                            dir_had_error = True
                            rp = None
                            try:
                                rp = safe_relpath(Path(entry.path), root)
                            except Exception:
                                rp = getattr(entry, "name", None)
                            self._record_error(rp, e, "entry_error")
                            continue

            except GracefulStop:
                raise
            except FileNotFoundError as e:
                # directory disappeared during scan
                self._record_error(rel_dir, e, "dir_missing")
                self.db.mark_directory_status(self.scan_id, rel_dir, "failed", error_message=str(e))
                self._checkpoint()
                continue
            except PermissionError as e:
                dir_had_error = True
                self._record_error(rel_dir, e, "permission_error")
            except OSError as e:
                dir_had_error = True
                self._record_error(rel_dir, e, "os_error")
            except Exception as e:
                dir_had_error = True
                self._record_error(rel_dir, e, "unexpected_dir_error")

            # Flush remaining batch for this directory
            try:
                self._flush_file_batch(batch)
            except Exception as e:
                dir_had_error = True
                self._record_error(rel_dir, e, "batch_flush_error")

            # Mark directory completed/failed
            try:
                if dir_had_error:
                    # Still mark completed to avoid infinite loops, but record was logged; use 'failed' for visibility.
                    # However, partial records were committed. Mark as failed so validate/report can see it.
                    self.db.mark_directory_status(self.scan_id, rel_dir, "failed", error_message="Errors occurred while scanning directory")
                else:
                    self.db.mark_directory_status(self.scan_id, rel_dir, "completed")
            except Exception as e:
                self._record_error(rel_dir, e, "dir_status_update_error")

            self._checkpoint()
            if self.controller.should_stop():
                raise GracefulStop("Stop requested")

        # Final checkpoint
        self._flush_file_batch([])
        self._checkpoint(force=True)
        return self.stats


def _entry_is_dir_safe(entry: os.DirEntry, follow_symlinks: bool) -> bool:
    try:
        return entry.is_dir(follow_symlinks=follow_symlinks)
    except Exception:
        return False


def _entry_is_symlink_or_junction(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
    except Exception:
        pass
    # junction detection on Windows
    try:
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & 0x0400)
    except Exception:
        return False


def _iso_from_ts(ts_ns: Optional[int], ts_s: Optional[float]) -> Optional[str]:
    try:
        if ts_ns is not None:
            # ns -> seconds
            dt = datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if ts_s is not None:
            dt = datetime.fromtimestamp(float(ts_s), tz=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except Exception:
        return None
    return None
