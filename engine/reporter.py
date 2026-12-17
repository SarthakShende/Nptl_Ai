from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from .database import Database
from .safety import safe_mkdir, validate_output_path
from .utils import atomic_write_json, read_json, utc_now


def generate_reports(db: Database, scan_id: str, reports_dir: Path) -> Dict[str, Any]:
    reports_dir = validate_output_path(reports_dir, kind="dir", label="reports directory")
    safe_mkdir(reports_dir)

    ext_stats = db.extension_stats(scan_id)
    cat_stats = db.category_stats(scan_id)
    course_stats = db.course_stats(scan_id)
    totals = db.inventory_totals(scan_id)
    counts = db.get_scan_counts(scan_id)

    ext_report = {
        "scan_id": scan_id,
        "generated_at": utc_now(),
        "total_files": totals["count"],
        "total_bytes": totals["total_bytes"],
        "by_extension": ext_stats,
    }
    atomic_write_json(reports_dir / "extension_statistics.json", ext_report)

    summary = {
        "scan_id": scan_id,
        "generated_at": utc_now(),
        "totals": {
            "files": totals["count"],
            "bytes": totals["total_bytes"],
            "directories_completed": counts["dirs_completed"],
            "directories_pending": counts["dirs_pending"],
            "directories_failed": counts["dirs_failed"],
            "errors": counts["errors"],
        },
        "by_category": cat_stats,
        "by_extension_top": ext_stats[:50],
        "course_candidates_top": course_stats[:100],
        "missing_course_id_count": db.missing_course_count(scan_id),
        "unknown_or_other_extension_count": db.unknown_extension_count(scan_id),
    }
    atomic_write_json(reports_dir / "inventory_summary.json", summary)
    return summary


def print_status(db: Database, scan_id: Optional[str] = None, checkpoint_state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    scan = db.get_scan(scan_id) if scan_id else db.get_latest_scan()
    if not scan:
        return {"error": "No scan found"}
    cp = db.get_checkpoint(scan["scan_id"])
    counts = db.get_scan_counts(scan["scan_id"])
    return {
        "scan_id": scan["scan_id"],
        "dataset_root": scan["dataset_root"],
        "status": scan["status"],
        "files_recorded_db": counts["inventory"],
        "files_discovered_checkpoint": int(cp["files_discovered"]) if cp else None,
        "directories_completed": counts["dirs_completed"],
        "directories_pending": counts["dirs_pending"],
        "directories_failed": counts["dirs_failed"],
        "error_count": counts["errors"],
        "last_checkpoint": cp["updated_at"] if cp else None,
        "current_directory": cp["current_directory"] if cp else None,
        "last_processed_path": cp["last_processed_path"] if cp else None,
        "started_at": scan["started_at"],
        "last_resume_at": (checkpoint_state or {}).get("last_resume_at"),
        "updated_at": scan["updated_at"],
        "completed_at": scan["completed_at"],
    }
