from pathlib import Path

from engine.database import Database


def test_database_insert_and_uniqueness(tmp_path, permissive_safety):
    db = Database(tmp_path / "inv.sqlite")
    db.init_schema()
    db.create_scan("s1", "root", "hash")
    rows = [
        {
            "file_id": "id1",
            "relative_path": "a/b.mp4",
            "absolute_path": "/root/a/b.mp4",
            "filename": "b.mp4",
            "extension": ".mp4",
            "category": "video",
            "size_bytes": 10,
            "modified_at": None,
            "created_at": None,
            "course_id_candidate": "105",
            "course_title_candidate": "Course",
            "lecture_number_candidate": 1,
            "metadata_status": "candidate",
            "processing_status": "pending",
            "discovered_at": "2026-01-01T00:00:00.000000Z",
        }
    ]
    inserted, ignored = db.insert_inventory_batch("s1", rows)
    assert (inserted, ignored) == (1, 0)
    inserted2, ignored2 = db.insert_inventory_batch("s1", rows)
    assert (inserted2, ignored2) == (0, 1)
    assert db.count_inventory("s1") == 1
    db.close()


def test_reset_in_progress_directories(tmp_path, permissive_safety):
    db = Database(tmp_path / "inv.sqlite")
    db.init_schema()
    db.create_scan("s1", "root", "hash")
    db.mark_directory_status("s1", "dir1", "in_progress")
    db.mark_directory_status("s1", "dir2", "completed")
    changed = db.reset_in_progress_directories("s1")
    assert changed == 1
    row = db.get_directory("s1", "dir1")
    assert row["status"] == "pending"
    db.close()