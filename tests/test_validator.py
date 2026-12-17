import json
from pathlib import Path

from engine.database import Database
from engine.exporter import export_inventory_jsonl
from engine.validator import validate_inventory


def test_validator_passes_on_good_data(tmp_path, permissive_safety):
    root = tmp_path / "dataset"
    root.mkdir()
    (root / "a.mp4").write_bytes(b"123")
    db = Database(tmp_path / "inv.sqlite")
    db.init_schema()
    db.create_scan("s1", str(root), "hash")
    db.insert_inventory_batch("s1", [
        {
            "file_id": "id1",
            "relative_path": "a.mp4",
            "absolute_path": str(root / "a.mp4"),
            "filename": "a.mp4",
            "extension": ".mp4",
            "category": "video",
            "size_bytes": 3,
            "modified_at": None,
            "created_at": None,
            "course_id_candidate": None,
            "course_title_candidate": None,
            "lecture_number_candidate": None,
            "metadata_status": "none",
            "processing_status": "pending",
            "discovered_at": "2026-01-01T00:00:00.000000Z",
        }
    ])
    db.mark_directory_status("s1", ".", "completed")
    db.save_checkpoint("s1", files_recorded=1, directories_completed=1, directories_pending=0, error_count=0, files_discovered=1)
    export = tmp_path / "inventory.jsonl"
    export_inventory_jsonl(db, "s1", export)
    report = validate_inventory(db, "s1", root, export_path=export)
    assert report["summary"]["fail"] == 0
    db.close()