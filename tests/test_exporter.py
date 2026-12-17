import json
from pathlib import Path

from engine.database import Database
from engine.exporter import export_inventory_jsonl


def test_export_jsonl(tmp_path, permissive_safety):
    db = Database(tmp_path / "inv.sqlite")
    db.init_schema()
    db.create_scan("s1", "root", "hash")
    db.insert_inventory_batch("s1", [
        {
            "file_id": "id1",
            "relative_path": "a.mp4",
            "absolute_path": "/root/a.mp4",
            "filename": "a.mp4",
            "extension": ".mp4",
            "category": "video",
            "size_bytes": 1,
            "modified_at": None,
            "created_at": None,
            "course_id_candidate": None,
            "course_title_candidate": None,
            "lecture_number_candidate": None,
            "metadata_status": "none",
            "processing_status": "pending",
            "discovered_at": "2026-01-01T00:00:00.000000Z",
        },
        {
            "file_id": "id2",
            "relative_path": "b.pdf",
            "absolute_path": "/root/b.pdf",
            "filename": "b.pdf",
            "extension": ".pdf",
            "category": "pdf",
            "size_bytes": 2,
            "modified_at": None,
            "created_at": None,
            "course_id_candidate": "105",
            "course_title_candidate": "Course",
            "lecture_number_candidate": 1,
            "metadata_status": "candidate",
            "processing_status": "pending",
            "discovered_at": "2026-01-01T00:00:00.000000Z",
        },
    ])
    out = tmp_path / "inventory.jsonl"
    res = export_inventory_jsonl(db, "s1", out)
    assert res["records_exported"] == 2
    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    objs = [json.loads(l) for l in lines]
    assert objs[0]["relative_path"] == "a.mp4"
    assert objs[1]["metadata_status"] == "candidate"
    db.close()