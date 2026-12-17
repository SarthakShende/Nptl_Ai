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


def make_env(tmp_path: Path):
    root = tmp_path / "dataset"
    for d in range(80):
        p = root / f"course{d}"
        p.mkdir(parents=True, exist_ok=True)
        for i in range(200):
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


def wait_for_db_count(db_path: Path, min_count: int, timeout=10):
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
        time.sleep(0.05)
    return -1


def test_dashboard_sees_cli_scan_and_pause(tmp_path: Path, permissive_safety):
    config_path, config, root = make_env(tmp_path)
    project_dir = Path(__file__).resolve().parents[1]
    db_path = Path(config["database_path"])
    test_env = os.environ.copy()
    test_env["PYTHONPATH"] = str(Path(__file__).resolve().parent) + os.pathsep + test_env.get("PYTHONPATH", "")
    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
    cmd = [sys.executable, str(wrapper), "--config", str(config_path), "scan", "--root", str(root)]
    proc = subprocess.Popen(cmd, cwd=str(project_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=test_env)
    try:
        app = create_app(config_path=str(config_path))
        client = TestClient(app)

        # Wait until dashboard sees RUNNING state from the CLI-started scan.
        saw_running = False
        deadline = time.time() + 15
        while time.time() < deadline:
            if db_path.exists():
                try:
                    status = client.get('/api/status').json()
                    if status.get('status') in ('RUNNING', 'PAUSING'):
                        saw_running = True
                        # Pause through dashboard while CLI worker is running.
                        r = client.post('/api/scan/pause', json={})
                        assert r.status_code == 200
                        out = proc.communicate(timeout=30)[0]
                        assert proc.returncode == 0
                        assert ('paused' in out.lower()) or ('stopped' in out.lower()) or ('progress saved' in out.lower())
                        status = client.get('/api/status').json()
                        assert status['status'] in ('PAUSED', 'STOPPED', 'COMPLETED')
                        return
                    if status.get('status') == 'COMPLETED':
                        break
                except Exception:
                    pass
            time.sleep(0.05)

        # Extremely fast environment: scan completed before pause window; dashboard still must reflect CLI scan state.
        status = client.get('/api/status').json()
        assert status.get('status') == 'COMPLETED'
        assert status.get('files_recorded') == 16000
        out = proc.communicate(timeout=30)[0]
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=10)


def test_cli_status_sees_dashboard_started_scan(tmp_path: Path, permissive_safety):
    config_path, config, root = make_env(tmp_path)
    project_dir = Path(__file__).resolve().parents[1]
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.post('/api/scan/start', json={})
    assert r.status_code == 200
    db_path = Path(config["database_path"])
    n = wait_for_db_count(db_path, 20, timeout=15)
    assert n >= 20

    test_env = os.environ.copy()
    test_env["PYTHONPATH"] = str(Path(__file__).resolve().parent) + os.pathsep + test_env.get("PYTHONPATH", "")
    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
    cmd = [sys.executable, str(wrapper), "--config", str(config_path), "status"]
    proc = subprocess.run(cmd, cwd=str(project_dir), capture_output=True, text=True, env=test_env)
    assert proc.returncode == 0
    assert 'status:' in proc.stdout.lower()
    # should show RUNNING or PAUSING or COMPLETED depending on timing
    assert any(s in proc.stdout for s in ['RUNNING', 'PAUSING', 'COMPLETED', 'PAUSED', 'STOPPING'])

    # stop to cleanup
    client.post('/api/scan/stop', json={})


def test_dashboard_rejects_second_start_while_cli_running(tmp_path: Path, permissive_safety):
    config_path, config, root = make_env(tmp_path)
    project_dir = Path(__file__).resolve().parents[1]
    db_path = Path(config["database_path"])
    test_env = os.environ.copy()
    test_env["PYTHONPATH"] = str(Path(__file__).resolve().parent) + os.pathsep + test_env.get("PYTHONPATH", "")
    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
    cmd = [sys.executable, str(wrapper), "--config", str(config_path), "scan", "--root", str(root)]
    proc = subprocess.Popen(cmd, cwd=str(project_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=test_env)
    try:
        n = wait_for_db_count(db_path, 20, timeout=15)
        assert n >= 20
        app = create_app(config_path=str(config_path))
        client = TestClient(app)
        r = client.post('/api/scan/start', json={})
        assert r.status_code == 409
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.communicate(timeout=15)
            except Exception:
                proc.kill()
                proc.communicate(timeout=10)
