import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from dashboard.app import create_app
from engine.database import Database


def make_env(tmp_path: Path):
    root = tmp_path / "dataset"
    for d in range(40):
        p = root / f"course{d}"
        p.mkdir(parents=True, exist_ok=True)
        for i in range(120):
            (p / f"lec{i}.mp4").write_bytes(b"0" * 32)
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
        "batch_size": 5,
        "checkpoint_interval_seconds": 1,
        "follow_symlinks": False,
        "language": "en",
        "dataset_scope": "all",
        "output_format": "jsonl",
        "file_categories": {"video": [".mp4"], "pdf": [".pdf"], "html": [".html", ".htm"], "text_technical": [".txt"]},
    }
    config_path = tmp_path / "settings.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path, config, root


def wait_for_count(db_path: Path, min_count: int, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if db_path.exists():
            try:
                con = sqlite3.connect(str(db_path))
                cur = con.cursor()
                cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='inventory'")
                if cur.fetchone():
                    cur.execute("SELECT COUNT(*) FROM inventory")
                    n = cur.fetchone()[0]
                else:
                    n = 0
                con.close()
                if n >= min_count:
                    return n
            except Exception:
                pass
        time.sleep(0.1)
    return -1


def test_dashboard_start_pause_resume_stop(tmp_path: Path, permissive_safety):
    config_path, config, root = make_env(tmp_path)
    app = create_app(config_path=str(config_path))
    client = TestClient(app)

    # start
    r = client.post("/api/scan/start", json={"fresh": False, "confirm_fresh": False})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    db_path = Path(config["database_path"])
    n = wait_for_count(db_path, 20, timeout=15)
    assert n >= 20

    # pause
    r = client.post("/api/scan/pause", json={})
    # may complete before pause lands on fast systems; accept 200 pause or 409 already completed
    if r.status_code == 200:
        deadline = time.time() + 20
        status = None
        while time.time() < deadline:
            status = client.get("/api/status").json()
            if status["status"] in ("PAUSED", "STOPPED", "COMPLETED"):
                break
            time.sleep(0.2)
        assert status is not None
        assert status["status"] in ("PAUSED", "STOPPED", "COMPLETED")
    else:
        assert r.status_code == 409
        status = client.get("/api/status").json()
        assert status["status"] in ("PAUSED", "STOPPED", "COMPLETED")

    # resume if paused/stopped
    if status["status"] in ("PAUSED", "STOPPED"):
        r = client.post("/api/scan/resume", json={})
        assert r.status_code == 200
        deadline = time.time() + 30
        while time.time() < deadline:
            status = client.get("/api/status").json()
            if status["status"] == "COMPLETED":
                break
            time.sleep(0.2)

    status = client.get("/api/status").json()
    assert status["status"] == "COMPLETED"
    assert status["files_recorded"] == 4800

    # verify no duplicates
    con = sqlite3.connect(str(db_path))
    cur = con.cursor()
    cur.execute("SELECT COUNT(*) FROM inventory")
    total = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM (SELECT relative_path, COUNT(*) c FROM inventory GROUP BY relative_path HAVING c>1)")
    dups = cur.fetchone()[0]
    con.close()
    assert total == 4800
    assert dups == 0


def test_start_rejects_when_running(tmp_path: Path, permissive_safety):
    config_path, config, root = make_env(tmp_path)
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r1 = client.post("/api/scan/start", json={})
    assert r1.status_code == 200
    r2 = client.post("/api/scan/start", json={})
    assert r2.status_code == 409
    # cleanup
    client.post('/api/scan/stop', json={})


def test_export_validate_reports_endpoints(tmp_path: Path, permissive_safety):
    config_path, config, root = make_env(tmp_path)
    # run scan via CLI for determinism
    project_dir = Path(__file__).resolve().parents[1]
    test_env = os.environ.copy()
    test_env["PYTHONPATH"] = str(Path(__file__).resolve().parent) + os.pathsep + test_env.get("PYTHONPATH", "")
    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
    cmd = [sys.executable, str(wrapper), '--config', str(config_path), 'scan', '--root', str(root)]
    proc = subprocess.run(cmd, cwd=str(project_dir), capture_output=True, text=True, env=test_env)
    assert proc.returncode == 0
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.post('/api/export', json={})
    assert r.status_code == 200
    r = client.post('/api/validate', json={})
    assert r.status_code == 200
    r = client.post('/api/reports/generate', json={})
    assert r.status_code == 200
    r = client.get('/api/reports/summary')
    assert r.status_code == 200
    assert r.json()['totals']['files'] == 4800
