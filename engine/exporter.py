from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from .database import Database
from .safety import safe_open_write, safe_replace, validate_output_path
from .utils import json_dumps_line, utc_now


def export_inventory_jsonl(db: Database, scan_id: str, output_path: Path, batch_size: int = 2000) -> Dict[str, Any]:
    """Stream inventory from SQLite to JSONL atomically."""
    output_path = validate_output_path(output_path, kind="file", label="export output")
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    count = 0
    # Write to temp file then atomically replace
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        for row in db.iter_inventory(scan_id, batch_size=batch_size):
            obj = {
                "file_id": row["file_id"],
                "relative_path": row["relative_path"],
                "absolute_path": row["absolute_path"],
                "filename": row["filename"],
                "extension": row["extension"],
                "category": row["category"],
                "size_bytes": row["size_bytes"],
                "course_id_candidate": row["course_id_candidate"],
                "course_title_candidate": row["course_title_candidate"],
                "lecture_number_candidate": row["lecture_number_candidate"],
                "language": "en",
                "metadata_status": row["metadata_status"],
                "processing_status": row["processing_status"],
            }
            f.write(json_dumps_line(obj) + "\n")
            count += 1
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, output_path)
    return {"output": str(output_path), "records_exported": count, "exported_at": utc_now()}


def export_processing_queue_jsonl(db: Database, scan_id: str, output_path: Path, batch_size: int = 2000) -> Dict[str, Any]:
    output_path = validate_output_path(output_path, kind="file", label="export output")
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    count = 0
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        for row in db.iter_inventory(scan_id, batch_size=batch_size):
            if row["category"] not in ("video", "audio"):
                continue
            obj = {
                "file_id": row["file_id"],
                "relative_path": row["relative_path"],
                "absolute_path": row["absolute_path"],
                "category": row["category"],
                "extension": row["extension"],
                "size_bytes": row["size_bytes"],
                "course_id_candidate": row["course_id_candidate"],
                "course_title_candidate": row["course_title_candidate"],
                "lecture_number_candidate": row["lecture_number_candidate"],
                "language": "en",
                "processing_status": row["processing_status"],
            }
            f.write(json_dumps_line(obj) + "\n")
            count += 1
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, output_path)
    return {"output": str(output_path), "records_exported": count, "exported_at": utc_now()}


def export_courses_jsonl(db: Database, scan_id: str, output_path: Path) -> Dict[str, Any]:
    """Export course-level summary derived from inventory (candidate metadata only)."""
    output_path = validate_output_path(output_path, kind="file", label="export output")
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    stats = db.course_stats(scan_id)
    count = 0
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        for row in stats:
            obj = {
                "course_id_candidate": row.get("course_id_candidate") or None,
                "course_title_candidate": row.get("course_title_candidate") or None,
                "file_count": row.get("file_count", 0),
                "total_bytes": row.get("total_bytes", 0),
                "metadata_status": "candidate" if (row.get("course_id_candidate") or row.get("course_title_candidate")) else "none",
            }
            f.write(json_dumps_line(obj) + "\n")
            count += 1
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, output_path)
    return {"output": str(output_path), "records_exported": count, "exported_at": utc_now()}


def export_errors_jsonl(db: Database, scan_id: str, output_path: Path, limit: Optional[int] = None) -> Dict[str, Any]:
    output_path = validate_output_path(output_path, kind="file", label="export output")
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    # stream in pages
    count = 0
    offset = 0
    page = 1000
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        while True:
            if limit is not None and count >= limit:
                break
            cur = db.conn.cursor()
            cur.execute(
                """
                SELECT error_id, relative_path, error_type, error_message, timestamp
                FROM scan_errors WHERE scan_id=? ORDER BY error_id ASC LIMIT ? OFFSET ?
                """,
                (scan_id, page, offset),
            )
            rows = cur.fetchall()
            cur.close()
            if not rows:
                break
            for r in rows:
                if limit is not None and count >= limit:
                    break
                obj = {
                    "error_id": r["error_id"],
                    "relative_path": r["relative_path"],
                    "error_type": r["error_type"],
                    "error_message": r["error_message"],
                    "timestamp": r["timestamp"],
                }
                f.write(json_dumps_line(obj) + "\n")
                count += 1
            offset += len(rows)
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, output_path)
    return {"output": str(output_path), "records_exported": count, "exported_at": utc_now()}


def export_duplicate_candidates_jsonl(db: Database, scan_id: str, output_path: Path, limit: int = 5000) -> Dict[str, Any]:
    output_path = validate_output_path(output_path, kind="file", label="export output")
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    groups = db.duplicate_candidates_by_name_size(scan_id, limit=limit)
    count = 0
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        for g in groups:
            obj = {
                "candidate_reason": g.get("candidate_reason"),
                "filename": g.get("filename"),
                "extension": g.get("extension"),
                "size_bytes": g.get("size_bytes"),
                "count": g.get("count"),
                "members": g.get("members", []),
                "status": "candidate",
            }
            f.write(json_dumps_line(obj) + "\n")
            count += 1
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, output_path)
    return {"output": str(output_path), "groups_exported": count, "exported_at": utc_now()}
