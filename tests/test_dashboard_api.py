import json
from pathlib import Path

from fastapi.testclient import TestClient

from dashboard.app import create_app
from engine.database import Database


def make_config(tmp_path: Path):
    root = tmp_path / "dataset"
    (root / "course1").mkdir(parents=True)
    (root / "course1" / "lec1.mp4").write_bytes(b"123")
    state_dir = tmp_path / "state"
    manifests = tmp_path / "manifests"
    reports = tmp_path / "reports"
    logs = tmp_path / "logs"
    for p in [state_dir, manifests, reports, logs]:
        p.mkdir(parents=True, exist_ok=True)
    config = {
        "dataset_root": str(root),
        "database_path": str(state_dir / "inventory.sqlite"),
        "checkpoint_path": str(state_dir / "scan_state.json"),
        "inventory_output": str(manifests / "inventory.jsonl"),
        "processing_queue_output": str(manifests / "processing_queue.jsonl"),
        "errors_output": str(manifests / "errors.jsonl"),
        "batch_size": 10,
        "checkpoint_interval_seconds": 1,
        "follow_symlinks": False,
        "language": "en",
        "dataset_scope": "all",
        "output_format": "jsonl",
        "file_categories": {"video": [".mp4"], "pdf": [".pdf"], "html": [".html", ".htm"], "text_technical": [".txt"]},
    }
    config_path = tmp_path / "settings.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path, config


def seed_db(config):
    db = Database(Path(config["database_path"]))
    db.init_schema()
    db.create_scan("scan1", config["dataset_root"], "hash")
    db.insert_inventory_batch("scan1", [
        {
            "file_id": "id1",
            "relative_path": "course1/lec1.mp4",
            "absolute_path": str(Path(config["dataset_root"]) / "course1/lec1.mp4"),
            "filename": "lec1.mp4",
            "extension": ".mp4",
            "category": "video",
            "size_bytes": 3,
            "modified_at": None,
            "created_at": None,
            "course_id_candidate": "course1",
            "course_title_candidate": None,
            "lecture_number_candidate": 1,
            "metadata_status": "candidate",
            "processing_status": "pending",
            "discovered_at": "2026-01-01T00:00:00.000000Z",
        }
    ])
    db.mark_directory_status("scan1", ".", "completed")
    db.mark_directory_status("scan1", "course1", "completed")
    db.save_checkpoint("scan1", files_discovered=1, files_recorded=1, directories_completed=2, directories_pending=0, error_count=0, current_directory=None, last_processed_path="course1/lec1.mp4")
    db.update_scan_status("scan1", "COMPLETED", completed=True)
    db.close()


def test_dashboard_page_loads(tmp_path, permissive_safety):
    config_path, config = make_config(tmp_path)
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "NPTEL AI" in r.text
    assert "Dataset Inventory" in r.text


def test_status_api_returns_db_state(tmp_path, permissive_safety):
    config_path, config = make_config(tmp_path)
    seed_db(config)
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.get("/api/status")
    assert r.status_code == 200
    data = r.json()
    assert data["scan_id"] == "scan1"
    assert data["status"] == "COMPLETED"
    assert data["files_recorded"] == 1
    assert data["directories_completed"] == 2


def test_statistics_api(tmp_path, permissive_safety):
    config_path, config = make_config(tmp_path)
    seed_db(config)
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.get("/api/statistics")
    assert r.status_code == 200
    data = r.json()
    assert data["totals"]["files"] == 1
    assert data["by_category"][0]["category"] == "video"


def test_logs_api_bounded(tmp_path, permissive_safety):
    config_path, config = make_config(tmp_path)
    app = create_app(config_path=str(config_path))
    svc = app.state.service
    log_path = svc.paths()["logs_dir"] / "scan.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join([f"2026-01-01 00:00:00,000 INFO nptel line {i}" for i in range(50)]), encoding="utf-8")
    client = TestClient(app)
    r = client.get("/api/logs?limit=10")
    assert r.status_code == 200
    data = r.json()
    assert data["total_returned"] <= 10
    assert len(data["items"]) <= 10


def test_errors_api(tmp_path, permissive_safety):
    config_path, config = make_config(tmp_path)
    db = Database(Path(config["database_path"]))
    db.init_schema()
    db.create_scan("scan1", config["dataset_root"], "hash")
    db.log_error("scan1", "a/b.mp4", "stat_error", "boom")
    db.close()
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.get("/api/errors?limit=10")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 1
    assert data["items"][0]["error_type"] == "stat_error"


def test_invalid_limit_rejected(tmp_path, permissive_safety):
    config_path, _ = make_config(tmp_path)
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.get("/api/logs?limit=999999")
    assert r.status_code == 422
