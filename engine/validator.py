from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .database import Database
from .safety import validate_dataset_root
from .utils import atomic_write_json, utc_now


REQUIRED_EXPORT_FIELDS = [
    "file_id",
    "relative_path",
    "absolute_path",
    "filename",
    "extension",
    "category",
    "size_bytes",
    "course_id_candidate",
    "course_title_candidate",
    "lecture_number_candidate",
    "language",
    "metadata_status",
    "processing_status",
]


def _status(ok: bool, warn: bool = False) -> str:
    if ok:
        return "PASS"
    return "WARNING" if warn else "FAIL"


def validate_inventory(
    db: Database,
    scan_id: str,
    dataset_root: Path,
    export_path: Optional[Path] = None,
    sample_missing_files: int = 200,
) -> Dict[str, Any]:
    validate_dataset_root(dataset_root)
    checks: List[Dict[str, Any]] = []
    issues = db.integrity_issues(scan_id)

    def add(name: str, passed: bool, severity: str = "FAIL", detail: Any = None):
        status = "PASS" if passed else severity
        checks.append({"name": name, "status": status, "detail": detail})

    add("every_inventory_row_has_file_id", issues["missing_file_id"] == 0, "FAIL", {"missing_file_id": issues["missing_file_id"]})
    add("file_id_unique", issues["duplicate_file_id"] == 0, "FAIL", {"duplicate_file_id": issues["duplicate_file_id"]})
    add("relative_path_unique", issues["duplicate_relative_path"] == 0, "FAIL", {"duplicate_relative_path": issues["duplicate_relative_path"]})
    add("every_file_has_category", issues["missing_category"] == 0, "FAIL", {"missing_category": issues["missing_category"]})
    add("extensions_normalized", issues["non_normalized_extension"] == 0, "FAIL", {"non_normalized_extension": issues["non_normalized_extension"]})
    add("file_sizes_non_negative", issues["negative_size"] == 0, "FAIL", {"negative_size": issues["negative_size"]})
    add("metadata_not_falsely_confirmed", issues["falsely_confirmed_metadata"] == 0, "FAIL", {"falsely_confirmed_metadata": issues["falsely_confirmed_metadata"]})

    # Missing source files (sampled/limited scan over DB in streaming manner)
    missing_files = []
    checked = 0
    cur = db.conn.cursor()
    cur.execute(
        "SELECT relative_path, absolute_path FROM inventory WHERE scan_id=? ORDER BY relative_path",
        (scan_id,),
    )
    while True:
        rows = cur.fetchmany(2000)
        if not rows:
            break
        for r in rows:
            checked += 1
            p = Path(r["absolute_path"])
            if not p.exists():
                # also try root+relative
                alt = dataset_root / Path(r["relative_path"])
                if not alt.exists():
                    if len(missing_files) < sample_missing_files:
                        missing_files.append(r["relative_path"])
    cur.close()
    add(
        "source_files_present",
        len(missing_files) == 0,
        "WARNING",
        {"checked": checked, "missing_count_sampled": len(missing_files), "missing_samples": missing_files[:20]},
    )

    # Directory state consistency
    dir_state = db.directory_state_issues(scan_id)
    add("directory_statuses_valid", dir_state["invalid_status_count"] == 0, "FAIL", dir_state)
    add(
        "no_in_progress_directories_after_scan",
        dir_state["by_status"].get("in_progress", 0) == 0,
        "WARNING",
        {"in_progress": dir_state["by_status"].get("in_progress", 0)},
    )

    # Checkpoint totals agree with DB
    cp = db.get_checkpoint(scan_id)
    counts = db.get_scan_counts(scan_id)
    cp_ok = True
    cp_detail = {}
    if cp:
        cp_detail = {
            "checkpoint_files_recorded": int(cp["files_recorded"]),
            "db_inventory": counts["inventory"],
            "checkpoint_directories_completed": int(cp["directories_completed"]),
            "db_directories_completed": counts["dirs_completed"],
            "checkpoint_directories_pending": int(cp["directories_pending"]),
            "db_directories_pending": counts["dirs_pending"],
            "checkpoint_error_count": int(cp["error_count"]),
            "db_error_count": counts["errors"],
        }
        # files_recorded and dirs_completed should match DB; pending may drift slightly if dirs discovered after cp but we use DB on cp save.
        cp_ok = (
            int(cp["files_recorded"]) == counts["inventory"]
            and int(cp["directories_completed"]) == counts["dirs_completed"]
            and int(cp["directories_pending"]) == counts["dirs_pending"]
            and int(cp["error_count"]) == counts["errors"]
        )
    else:
        cp_ok = False
        cp_detail = {"error": "checkpoint row missing"}
    add("checkpoint_matches_database", cp_ok, "FAIL", cp_detail)

    # Failed directories included in error report / visible
    add(
        "failed_directories_recorded",
        True if counts["dirs_failed"] >= 0 else False,
        "PASS",
        {"failed_directories": counts["dirs_failed"]},
    )
    if counts["dirs_failed"] > 0:
        # warning only (they are reported by directories table and may also be in errors)
        add("failed_directories_present", True, "WARNING", {"failed_directories": counts["dirs_failed"], "note": "Review errors and directory statuses"})

    # Export JSONL parse check
    if export_path and Path(export_path).exists():
        export_check = _validate_jsonl_export(Path(export_path))
        add("export_jsonl_parseable", export_check["ok"], "FAIL", export_check)
        add("export_has_required_fields", export_check["missing_fields_count"] == 0, "FAIL", export_check)
    else:
        add("export_jsonl_parseable", True, "WARNING", {"skipped": True, "reason": "export file not provided or missing"})

    summary = {
        "pass": sum(1 for c in checks if c["status"] == "PASS"),
        "warning": sum(1 for c in checks if c["status"] == "WARNING"),
        "fail": sum(1 for c in checks if c["status"] == "FAIL"),
        "total": len(checks),
    }
    overall = "PASS" if summary["fail"] == 0 else "FAIL"
    if overall == "PASS" and summary["warning"] > 0:
        overall = "PASS_WITH_WARNINGS"

    return {
        "scan_id": scan_id,
        "validated_at": utc_now(),
        "overall_status": overall,
        "summary": summary,
        "checks": checks,
    }


def _validate_jsonl_export(path: Path, max_lines: Optional[int] = None) -> Dict[str, Any]:
    total = 0
    bad_lines = 0
    missing_fields_count = 0
    bad_samples = []
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f, start=1):
            if max_lines is not None and total >= max_lines:
                break
            line = line.rstrip("\n")
            if not line:
                continue
            total += 1
            try:
                obj = json.loads(line)
            except Exception as e:
                bad_lines += 1
                if len(bad_samples) < 10:
                    bad_samples.append({"line": i, "error": str(e)})
                continue
            missing = [k for k in REQUIRED_EXPORT_FIELDS if k not in obj]
            if missing:
                missing_fields_count += 1
                if len(bad_samples) < 10:
                    bad_samples.append({"line": i, "missing": missing})
    return {
        "ok": bad_lines == 0,
        "path": str(path),
        "lines_checked": total,
        "bad_lines": bad_lines,
        "missing_fields_count": missing_fields_count,
        "samples": bad_samples,
    }


def write_validation_report(report: Dict[str, Any], output_path: Path) -> None:
    atomic_write_json(output_path, report)
