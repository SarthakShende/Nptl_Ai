from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from .database import Database
from .exporter import export_duplicate_candidates_jsonl


def metadata_duplicate_candidates(db: Database, scan_id: str, limit: int = 5000) -> List[Dict[str, Any]]:
    """Return metadata-based duplicate candidate groups.

    Candidates are files sharing the same filename + extension + size_bytes.
    This does NOT confirm file identity.
    """
    return db.duplicate_candidates_by_name_size(scan_id, limit=limit)


def export_metadata_duplicate_candidates(
    db: Database, scan_id: str, output_path: Path, limit: int = 5000
) -> Dict[str, Any]:
    return export_duplicate_candidates_jsonl(db, scan_id, output_path, limit=limit)
