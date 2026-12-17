from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from engine.checkpoint import CheckpointManager
from engine.config import config_fingerprint, load_config, validate_config
from engine.database import Database
from engine.exporter import export_courses_jsonl, export_errors_jsonl, export_inventory_jsonl, export_processing_queue_jsonl
from engine.locking import ProcessLock
from engine.reporter import generate_reports
from engine.runtime import ensure_db, get_base_dir, load_app_config, resolve_runtime_paths
from engine.safety import PathSafetyError, safe_copy2, safe_mkdir, safe_replace, safe_unlink, validate_output_path, validate_runtime_paths
from engine.utils import atomic_write_json, read_json, utc_now
from engine.validator import validate_inventory, write_validation_report


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


class DashboardService:
    def __init__(self, config_path: Optional[str] = None):
        self._config_path = config_path
        self._lock = threading.Lock()
        self._last_worker: Optional[subprocess.Popen] = None

    def base_dir(self) -> Path:
        return get_base_dir()

    def load_cfg(self) -> Dict[str, Any]:
        args = argparse_namespace(config=self._config_path)
        return load_app_config(args)

    def paths(self) -> Dict[str, Path]:
        return resolve_runtime_paths(self.load_cfg())

    def db(self) -> Database:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        return ensure_db(cfg, paths)

    def lock_active(self) -> bool:
        p = self.paths()["lock_file"]
        lock = ProcessLock(p)
        if not p.exists():
            return False
        # If lock exists but PID is stale, acquire+release will clean it.
        if lock._is_stale():
            if lock.acquire():
                lock.release()
            return False
        return True

    def _latest_scan_row(self, db: Database) -> Optional[sqlite3.Row]:
        return db.get_latest_scan()

    def get_status(self) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            cp_state = _read_json(paths["checkpoint"]) or {}
            lock_active = self.lock_active()
            now = utc_now()
            source_root = paths["dataset_root"]
            source_drive = str(source_root.drive) if hasattr(source_root, "drive") and source_root.drive else str(source_root.anchor)
            project_root = self.base_dir()
            project_drive = str(project_root.drive) if hasattr(project_root, "drive") and project_root.drive else str(project_root.anchor)

            if not scan:
                return {
                    "scan_id": None,
                    "status": "IDLE",
                    "dataset_root": str(source_root),
                    "files_discovered": 0,
                    "files_recorded": 0,
                    "directories_completed": 0,
                    "directories_pending": 0,
                    "directories_failed": 0,
                    "errors": 0,
                    "current_directory": None,
                    "last_processed_path": None,
                    "last_checkpoint": None,
                    "started_at": None,
                    "updated_at": None,
                    "last_resume_at": None,
                    "elapsed_seconds": None,
                    "scan_speed_files_per_sec": None,
                    "source_drive_available": source_root.exists(),
                    "dataset_scope": cfg.get("dataset_scope"),
                    "language": cfg.get("language"),
                    "output_format": cfg.get("output_format"),
                    "database_path": str(paths["database"]),
                    "checkpoint_path": str(paths["checkpoint"]),
                    "lock_active": lock_active,
                    "process_running": lock_active,
                    "source_drive": source_drive,
                    "project_drive": project_drive,
                    "project_drive_available": project_root.exists(),
                    "total_bytes": 0,
                    "last_update": now,
                }

            scan_id = scan["scan_id"]
            counts = db.get_scan_counts(scan_id)
            cp_row = db.get_checkpoint(scan_id)
            totals = db.inventory_totals(scan_id)
            files_discovered = _safe_int(cp_row["files_discovered"], counts["inventory"]) if cp_row else counts["inventory"]
            files_recorded = counts["inventory"]
            started_at = scan["started_at"]
            updated_at = scan["updated_at"]
            elapsed_seconds = None
            try:
                from datetime import datetime
                s = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
                e = datetime.fromisoformat((updated_at or started_at).replace("Z", "+00:00"))
                elapsed_seconds = max(0.0, (e - s).total_seconds())
            except Exception:
                elapsed_seconds = None
            speed = None
            if elapsed_seconds and elapsed_seconds > 0:
                # use discovered as throughput proxy during scan; recorded is also fine
                basis = files_discovered if files_discovered else files_recorded
                speed = round(basis / elapsed_seconds, 2)

            status = scan["status"]
            # Reconcile stale RUNNING state when no worker lock is active.
            if status == "RUNNING" and not lock_active:
                status = "PAUSED"

            # Detect pending control request
            control = _read_json(paths["control_file"]) or {}
            control_cmd = str(control.get("command", "")).lower() if control.get("scan_id") in (None, scan_id) else ""
            if lock_active and control_cmd == "pause" and status == "RUNNING":
                status = "PAUSING"
            elif lock_active and control_cmd == "stop" and status in ("RUNNING", "PAUSING"):
                status = "STOPPING"

            return {
                "scan_id": scan_id,
                "status": status,
                "dataset_root": scan["dataset_root"],
                "files_discovered": files_discovered,
                "files_recorded": files_recorded,
                "directories_completed": counts["dirs_completed"],
                "directories_pending": counts["dirs_pending"],
                "directories_failed": counts["dirs_failed"],
                "errors": counts["errors"],
                "current_directory": cp_row["current_directory"] if cp_row else cp_state.get("current_directory"),
                "last_processed_path": cp_row["last_processed_path"] if cp_row else cp_state.get("last_processed_path"),
                "last_checkpoint": cp_row["updated_at"] if cp_row else cp_state.get("updated_at"),
                "started_at": started_at,
                "updated_at": updated_at,
                "last_resume_at": cp_state.get("last_resume_at"),
                "elapsed_seconds": elapsed_seconds,
                "scan_speed_files_per_sec": speed,
                "scan_speed": speed,
                "source_drive_available": Path(scan["dataset_root"]).exists(),
                "dataset_scope": cfg.get("dataset_scope"),
                "language": cfg.get("language"),
                "output_format": cfg.get("output_format"),
                "database_path": str(paths["database"]),
                "checkpoint_path": str(paths["checkpoint"]),
                "lock_active": lock_active,
                "process_running": lock_active,
                "source_drive": source_drive,
                "project_drive": project_drive,
                "project_drive_available": project_root.exists(),
                "total_bytes": totals["total_bytes"],
                "last_update": now,
                "control_command": control_cmd or None,
            }
        finally:
            db.close()

    def get_statistics(self, top_extensions: int = 10, top_courses: int = 20) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            if not scan:
                return {
                    "scan_id": None,
                    "totals": {"files": 0, "bytes": 0},
                    "by_category": [],
                    "by_extension_top": [],
                    "storage_by_category": [],
                    "course_stats_top": [],
                    "missing_course_id_count": 0,
                    "unknown_or_other_extension_count": 0,
                }
            scan_id = scan["scan_id"]
            totals = db.inventory_totals(scan_id)
            by_category = db.category_stats(scan_id)
            ext = db.extension_stats(scan_id)
            course = db.course_stats(scan_id)
            storage_by_category = [
                {"category": row["category"], "total_bytes": row.get("total_bytes", 0), "file_count": row.get("file_count", 0)}
                for row in by_category
            ]
            return {
                "scan_id": scan_id,
                "totals": {"files": totals["count"], "bytes": totals["total_bytes"]},
                "by_category": by_category,
                "by_extension_top": ext[: max(1, min(top_extensions, 50))],
                "storage_by_category": storage_by_category,
                "course_stats_top": course[: max(1, min(top_courses, 200))],
                "missing_course_id_count": db.missing_course_count(scan_id),
                "unknown_or_other_extension_count": db.unknown_extension_count(scan_id),
            }
        finally:
            db.close()

    def get_reports_summary(self) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        summary_path = paths["reports_dir"] / "inventory_summary.json"
        ext_path = paths["reports_dir"] / "extension_statistics.json"
        validation_path = paths["reports_dir"] / "validation_report.json"
        return {
            "inventory_summary": _read_json(summary_path),
            "extension_statistics": _read_json(ext_path),
            "validation_report": _read_json(validation_path),
            "paths": {
                "inventory_summary": str(summary_path),
                "extension_statistics": str(ext_path),
                "validation_report": str(validation_path),
            },
        }

    def get_errors(self, limit: int = 100) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            if not scan:
                return {"items": [], "count": 0}
            limit = max(1, min(int(limit), 500))
            rows = db.list_errors(scan["scan_id"], limit=limit)
            return {"items": rows, "count": len(rows), "scan_id": scan["scan_id"]}
        finally:
            db.close()

    def get_logs(self, limit: int = 100) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        limit = max(1, min(int(limit), 1000))
        items: List[Dict[str, Any]] = []
        for name in ("scan.log", "application.log"):
            p = paths["logs_dir"] / name
            if not p.exists():
                continue
            try:
                lines = _tail_lines(p, limit)
            except Exception:
                continue
            for line in lines:
                entry = _parse_log_line(line, source=name)
                if entry:
                    items.append(entry)
        # sort by timestamp string when possible, keep stable fallback
        items.sort(key=lambda x: (x.get("timestamp") or "", x.get("source") or ""))
        items = items[-limit:]
        return {"items": items, "total_returned": len(items), "limit": limit}

    def get_disk_info(self) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        dataset = paths["dataset_root"]
        project = self.base_dir()
        def info_for(path: Path) -> Dict[str, Any]:
            probe = path
            if not probe.exists():
                # try anchor/drive root
                anchor = Path(path.anchor) if path.anchor else path
                probe = anchor
            exists = probe.exists()
            total = free = used = None
            if exists:
                try:
                    usage = shutil.disk_usage(str(probe))
                    total, used, free = usage.total, usage.used, usage.free
                except Exception:
                    pass
            return {
                "path": str(path),
                "probe_path": str(probe),
                "exists": exists,
                "total_bytes": total,
                "used_bytes": used,
                "free_bytes": free,
            }
        return {"source_drive": info_for(dataset), "project_drive": info_for(project)}

    def _assert_dataset_available(self, cfg: Dict[str, Any], paths: Dict[str, Path]) -> None:
        root = paths["dataset_root"]
        if not root.exists():
            raise FileNotFoundError(f"Dataset root does not exist: {root}")
        if not root.is_dir():
            raise NotADirectoryError(f"Dataset root is not a directory: {root}")

    def _scan_compatibility(self, db: Database, cfg: Dict[str, Any], paths: Dict[str, Path]) -> Dict[str, Any]:
        scan = db.get_latest_scan()
        if not scan:
            return {"exists": False, "compatible": True, "scan": None}
        same_root = str(Path(scan["dataset_root"])) == str(paths["dataset_root"])
        same_cfg = scan["configuration_hash"] == cfg["_config_hash"]
        return {"exists": True, "compatible": same_root and same_cfg, "scan": dict(scan), "same_root": same_root, "same_config": same_cfg}

    def start_scan(self, fresh: bool = False, confirm_fresh: bool = False) -> Dict[str, Any]:
        with self._lock:
            cfg = self.load_cfg()
            paths = resolve_runtime_paths(cfg)
            self._assert_dataset_available(cfg, paths)
            if self.lock_active():
                return {"ok": False, "message": "Scan is already running (lock active).", "status": self.get_status().get("status")}

            db = ensure_db(cfg, paths)
            try:
                compat = self._scan_compatibility(db, cfg, paths)
                scan = compat["scan"]
                if compat["exists"] and not compat["compatible"]:
                    return {
                        "ok": False,
                        "message": "Existing scan is incompatible with current dataset/config. Use CLI reset with confirmation after backup or change config/db paths.",
                        "status": scan["status"] if scan else None,
                    }
                if scan and scan["status"] == "COMPLETED":
                    if not (fresh and confirm_fresh):
                        return {
                            "ok": False,
                            "message": "Previous scan is COMPLETED. Start a fresh scan requires explicit confirmation and reset/new DB path to avoid mixing records.",
                            "status": "COMPLETED",
                            "scan_id": scan["scan_id"],
                        }
                    # safe fresh start by archiving current DB/state files to timestamped backup names
                    backup_suffix = time.strftime("%Y%m%d-%H%M%S")
                    self._archive_completed_state(paths, backup_suffix)
                    # reopen db after archive
                    db.close()
                    db = ensure_db(cfg, paths)

                # If paused/stopped/failed/running-without-lock, reuse same scan by launching scanner process (it auto-resumes).
                if scan and scan["status"] == "RUNNING" and not self.lock_active():
                    # stale running state; scanner will reconcile on start
                    pass

                # Clear stale control file before launching a new worker.
                safe_unlink(paths["control_file"])
                cmd = [sys.executable, str(self.base_dir() / "main.py"), "--config", cfg["_config_path"], "scan", "--root", str(paths["dataset_root"])]
                creationflags = 0
                popen_kwargs: Dict[str, Any] = {
                    "cwd": str(self.base_dir()),
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                }
                if os.name == "nt":
                    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
                    popen_kwargs["creationflags"] = creationflags
                else:
                    popen_kwargs["start_new_session"] = True
                proc = subprocess.Popen(cmd, **popen_kwargs)
                self._last_worker = proc
                # brief wait to detect immediate failure (e.g., missing root/lock race)
                time.sleep(0.4)
                alive = proc.poll() is None
                if not alive and proc.returncode not in (0, None):
                    return {"ok": False, "message": f"Scan worker exited immediately (code {proc.returncode}). Check logs.", "status": self.get_status().get("status")}
                return {
                    "ok": True,
                    "message": "Scan worker started." if not (scan and scan["status"] in ("PAUSED", "STOPPED", "FAILED")) else "Scan worker started (resume).",
                    "status": "RUNNING",
                    "scan_id": (db.get_latest_scan()["scan_id"] if db.get_latest_scan() else None),
                    "details": {"pid": proc.pid},
                }
            finally:
                db.close()

    def _archive_completed_state(self, paths: Dict[str, Path], suffix: str) -> None:
        targets = [
            paths["database"],
            Path(str(paths["database"]) + "-wal"),
            Path(str(paths["database"]) + "-shm"),
            paths["checkpoint"],
            paths["lock_file"],
            paths["control_file"],
        ]
        archive_dir = validate_output_path(paths["database"].parent / "archive", kind="dir", label="archive directory")
        safe_mkdir(archive_dir)
        for t in targets:
            if t.exists():
                dest = validate_output_path(archive_dir / f"{t.name}.{suffix}.bak", kind="file", label="archive target")
                try:
                    safe_replace(t, dest)
                except Exception:
                    safe_copy2(t, dest)
                    safe_unlink(t)

    def request_pause(self) -> Dict[str, Any]:
        status = self.get_status()
        if status.get('status') == 'PAUSED':
            return {"ok": False, "message": "Scan is already paused.", "status": "PAUSED", "scan_id": status.get('scan_id')}
        return self._write_control("pause")

    def request_stop(self) -> Dict[str, Any]:
        return self._write_control("stop")

    def _write_control(self, command: str) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            if not scan:
                return {"ok": False, "message": "No scan found."}
            if scan["status"] in ("COMPLETED",):
                return {"ok": False, "message": f"Scan is already {scan['status'].lower()}.", "status": scan["status"], "scan_id": scan["scan_id"]}
            if not self.lock_active() and scan["status"] != "RUNNING":
                return {"ok": False, "message": "No active scan worker is running.", "status": scan["status"], "scan_id": scan["scan_id"]}
            payload = {"command": command, "scan_id": scan["scan_id"], "requested_at": utc_now()}
            atomic_write_json(paths["control_file"], payload)
            return {
                "ok": True,
                "message": f"{command.upper()} requested. Worker will checkpoint and exit gracefully.",
                "status": "PAUSING" if command == "pause" else "STOPPING",
                "scan_id": scan["scan_id"],
            }
        finally:
            db.close()

    def resume_scan(self) -> Dict[str, Any]:
        # Resume uses same worker start path; scanner auto-resumes compatible scan.
        status = self.get_status()
        if status.get("status") == "RUNNING":
            return {"ok": False, "message": "Scan is already running.", "status": "RUNNING", "scan_id": status.get("scan_id")}
        if status.get("status") == "COMPLETED":
            return {"ok": False, "message": "Scan is completed; start a fresh scan with confirmation.", "status": "COMPLETED", "scan_id": status.get("scan_id")}
        if status.get("scan_id") is None:
            return {"ok": False, "message": "No existing scan to resume. Use Start Scan.", "status": "IDLE"}
        return self.start_scan(fresh=False, confirm_fresh=False)

    def export_all(self, kind: str = "all") -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            if not scan:
                return {"ok": False, "message": "No scan found."}
            scan_id = scan["scan_id"]
            kind = (kind or "all").lower().strip()
            details: Dict[str, Any] = {}
            if kind in ("all", "inventory"):
                details["inventory"] = export_inventory_jsonl(db, scan_id, paths["inventory_output"])
            if kind in ("all", "processing_queue", "queue"):
                details["processing_queue"] = export_processing_queue_jsonl(db, scan_id, paths["processing_queue_output"])
            if kind in ("all", "courses", "course_metadata"):
                details["courses"] = export_courses_jsonl(db, scan_id, paths["manifests_dir"] / "courses.jsonl")
            if kind in ("all", "errors"):
                details["errors"] = export_errors_jsonl(db, scan_id, paths["errors_output"])
            if not details:
                return {"ok": False, "message": f"Unknown export type: {kind}"}
            return {"ok": True, "message": f"Export complete ({kind}).", "details": details}
        finally:
            db.close()

    def run_validation(self) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            if not scan:
                return {"ok": False, "message": "No scan found."}
            export_path = paths["inventory_output"] if paths["inventory_output"].exists() else None
            report = validate_inventory(db, scan["scan_id"], paths["dataset_root"], export_path=export_path)
            out = paths["reports_dir"] / "validation_report.json"
            write_validation_report(report, out)
            return {"ok": True, "message": "Validation complete.", "details": {"report_path": str(out), "report": report}}
        finally:
            db.close()

    def generate_report_files(self) -> Dict[str, Any]:
        cfg = self.load_cfg()
        paths = resolve_runtime_paths(cfg)
        db = ensure_db(cfg, paths)
        try:
            scan = db.get_latest_scan()
            if not scan:
                return {"ok": False, "message": "No scan found."}
            summary = generate_reports(db, scan["scan_id"], paths["reports_dir"])
            return {"ok": True, "message": "Reports generated.", "details": {"summary": summary}}
        finally:
            db.close()


def _tail_lines(path: Path, limit: int) -> List[str]:
    # Efficient enough for local log files; read blocks from end.
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        block_size = 8192
        data = b""
        pos = end
        while pos > 0 and data.count(b"\n") <= limit + 5:
            read_size = min(block_size, pos)
            pos -= read_size
            f.seek(pos)
            data = f.read(read_size) + data
        lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-limit:]


def _parse_log_line(line: str, source: str) -> Optional[Dict[str, Any]]:
    line = line.rstrip()
    if not line:
        return None
    # Expected: "2026-.. LEVEL logger message"
    parts = line.split(" ", 3)
    ts = None
    level = "INFO"
    message = line
    if len(parts) >= 4:
        # timestamp may be "YYYY-mm-dd HH:MM:SS,mmm" (two tokens) but our format uses space
        # Handle common format: "%(asctime)s %(levelname)s %(name)s %(message)s"
        # asctime default "YYYY-MM-DD HH:MM:SS,mmm" has a space.
        pass
    # Better parse for logging default-like format used here: 2026-... LEVEL name msg
    try:
        # Try split with regex-like manual logic
        import re
        m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d+)\s+(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+([^\s]+)\s+(.*)$", line)
        if m:
            ts = m.group(1)
            level = m.group(2)
            message = m.group(4)
        else:
            # fallback: detect level token
            for lvl in ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"):
                if f" {lvl} " in line:
                    level = lvl
                    message = line
                    break
    except Exception:
        pass
    return {"timestamp": ts, "level": level, "message": message, "source": source}


def argparse_namespace(**kwargs):
    import argparse
    return argparse.Namespace(**kwargs)
