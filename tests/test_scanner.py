from __future__ import annotations

import os
from pathlib import Path

from engine.checkpoint import CheckpointManager
from engine.classifier import FileClassifier
from engine.config import config_fingerprint
from engine.database import Database
from engine.metadata import extract_metadata
from engine.scanner import DirectoryScanner, ScanController


def make_config(root: Path) -> dict:
    return {
        "dataset_root": str(root),
        "database_path": "state/inventory.sqlite",
        "checkpoint_path": "state/scan_state.json",
        "inventory_output": "data/manifests/inventory.jsonl",
        "processing_queue_output": "data/manifests/processing_queue.jsonl",
        "errors_output": "data/manifests/errors.jsonl",
        "batch_size": 3,
        "checkpoint_interval_seconds": 1,
        "follow_symlinks": False,
        "language": "en",
        "dataset_scope": "all",
        "output_format": "jsonl",
        "file_categories": {
            "video": [".mp4", ".flv", ".avi", ".mkv", ".mov", ".wmv", ".webm"],
            "audio": [".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"],
            "pdf": [".pdf"],
            "html": [".html", ".htm"],
            "document": [".doc", ".docx", ".odt", ".rtf"],
            "presentation": [".ppt", ".pptx", ".odp"],
            "text_technical": [".txt", ".tex", ".md", ".xml", ".csv", ".json"],
            "image": [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".svg"],
        },
        "_config_hash": "testhash",
    }


def make_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "inventory.sqlite")
    db.init_schema()
    return db


def test_scan_directory_with_10_files(tmp_path, permissive_safety):
    root = tmp_path / "dataset"
    root.mkdir()
    for i in range(10):
        (root / f"file_{i}.txt").write_text(f"hello {i}", encoding="utf-8")
    cfg = make_config(root)
    db = make_db(tmp_path)
    scan_id = "scan1"
    db.create_scan(scan_id, str(root), "testhash")
    cp = CheckpointManager(tmp_path / "scan_state.json")
    cp.init_state(scan_id, str(root), "testhash", started_at="2026-01-01T00:00:00.000000Z")
    scanner = DirectoryScanner(db, cp, cfg, scan_id, root)
    stats = scanner.scan()
    assert db.count_inventory(scan_id) == 10
    assert stats.files_recorded == 10
    db.close()


def test_scan_nested_directories(tmp_path, permissive_safety):
    root = tmp_path / "dataset"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "one.mp4").write_bytes(b"1")
    (root / "a" / "b" / "two.pdf").write_bytes(b"2")
    (root / "three.htm").write_bytes(b"3")
    cfg = make_config(root)
    db = make_db(tmp_path)
    scan_id = "scan2"
    db.create_scan(scan_id, str(root), "testhash")
    cp = CheckpointManager(tmp_path / "scan_state.json")
    cp.init_state(scan_id, str(root), "testhash", started_at="2026-01-01T00:00:00.000000Z")
    scanner = DirectoryScanner(db, cp, cfg, scan_id, root)
    scanner.scan()
    assert db.count_inventory(scan_id) == 3
    rows = list(db.iter_inventory(scan_id))
    rels = sorted([r["relative_path"] for r in rows])
    assert "a/b/two.pdf" in rels
    assert "a/one.mp4" in rels
    assert "three.htm" in rels
    db.close()


def test_file_categories_and_extensions():
    c = FileClassifier()
    assert c.classify("x.MP4") == "video"
    assert c.classify("x.FLV") == "video"
    assert c.classify("x.pdf") == "pdf"
    assert c.classify("x.HTML") == "html"
    assert c.classify("x.htm") == "html"
    assert c.classify("x.docx") == "document"
    assert c.classify("x.pptx") == "presentation"
    assert c.classify("x.tex") == "text_technical"
    assert c.classify("x.png") == "image"
    assert c.classify("x.unknownext") == "other"
    assert c.normalize_extension("X.Mp3") == ".mp3"


def test_course_and_lecture_metadata():
    m = extract_metadata("105101085/Structural Analysis I/lec1.mp4")
    assert m.course_id_candidate == "105101085"
    assert m.course_title_candidate == "Structural Analysis I"
    assert m.lecture_number_candidate == 1
    assert m.metadata_status == "candidate"

    m2 = extract_metadata("105101085/Structural Analysis I/Lecture_02.pdf")
    assert m2.lecture_number_candidate == 2

    m3 = extract_metadata("random/folder/file.txt")
    assert m3.course_id_candidate is None
    assert m3.metadata_status == "none"


def test_handles_spaces_unicode_and_unknown_extension(tmp_path, permissive_safety):
    root = tmp_path / "dataset"
    root.mkdir()
    (root / "file with spaces.mp4").write_bytes(b"v")
    (root / "unicodé_नाम.txt").write_text("ok", encoding="utf-8")
    (root / "mystery.weirdext").write_bytes(b"x")
    cfg = make_config(root)
    db = make_db(tmp_path)
    scan_id = "scan3"
    db.create_scan(scan_id, str(root), "testhash")
    cp = CheckpointManager(tmp_path / "scan_state.json")
    cp.init_state(scan_id, str(root), "testhash", started_at="2026-01-01T00:00:00.000000Z")
    scanner = DirectoryScanner(db, cp, cfg, scan_id, root)
    scanner.scan()
    rows = {r["filename"]: dict(r) for r in db.iter_inventory(scan_id)}
    assert rows["file with spaces.mp4"]["category"] == "video"
    assert rows["unicodé_नाम.txt"]["category"] == "text_technical"
    assert rows["mystery.weirdext"]["category"] == "other"
    assert rows["mystery.weirdext"]["extension"] == ".weirdext"
    db.close()


def test_empty_directories(tmp_path, permissive_safety):
    root = tmp_path / "dataset"
    (root / "empty" / "nested").mkdir(parents=True)
    (root / "hasfile").mkdir()
    (root / "hasfile" / "a.pdf").write_bytes(b"p")
    cfg = make_config(root)
    db = make_db(tmp_path)
    scan_id = "scan4"
    db.create_scan(scan_id, str(root), "testhash")
    cp = CheckpointManager(tmp_path / "scan_state.json")
    cp.init_state(scan_id, str(root), "testhash", started_at="2026-01-01T00:00:00.000000Z")
    scanner = DirectoryScanner(db, cp, cfg, scan_id, root)
    scanner.scan()
    assert db.count_inventory(scan_id) == 1
    counts = db.count_directories(scan_id)
    # root + empty + nested + hasfile should be completed
    assert counts.get("completed", 0) >= 4
    db.close()
