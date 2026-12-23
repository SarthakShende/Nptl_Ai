import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from engine.checkpoint import CheckpointManager
from engine.database import Database
from engine.scanner import DirectoryScanner, ScanController


def make_config(root: Path) -> dict:
    return {
        "dataset_root": str(root),
        "database_path": "state/inventory.sqlite",
        "checkpoint_path": "state/scan_state.json",
        "inventory_output": "data/manifests/inventory.jsonl",
        "processing_queue_output": "data/manifests/processing_queue.jsonl",
        "errors_output": "data/manifests/errors.jsonl",
        "batch_size": 2,
        "checkpoint_interval_seconds": 1,
        "follow_symlinks": False,
        "language": "en",
        "dataset_scope": "all",
        "output_format": "jsonl",
        "file_categories": {
            "video": [".mp4"],
            "audio": [".mp3"],
            "pdf": [".pdf"],
            "html": [".html", ".htm"],
            "document": [".doc", ".docx"],
            "presentation": [".ppt", ".pptx"],
            "text_technical": [".txt", ".md"],
            "image": [".jpg", ".png"],
        },
        "_config_hash": "testhash",
    }


def test_resume_no_duplicates_after_partial_scan(tmp_path, permissive_safety):
    root = tmp_path / "dataset"
    root.mkdir()
    # create many files across dirs
    for d in range(5):
        dpath = root / f"d{d}"
        dpath.mkdir()
        for i in range(10):
            (dpath / f"f{i}.txt").write_text("x", encoding="utf-8")

    cfg = make_config(root)
    db = Database(tmp_path / "inventory.sqlite")
    db.init_schema()
    scan_id = "scan_resume"
    db.create_scan(scan_id, str(root), "testhash")
    cp = CheckpointManager(tmp_path / "scan_state.json")
    cp.init_state(scan_id, str(root), "testhash", started_at="2026-01-01T00:00:00.000000Z")

    controller = ScanController()
    # stop after some records committed
    class Stopper:
        def __init__(self):
            self.calls = 0
    stopper = Stopper()

    original_flush = DirectoryScanner._flush_file_batch
    def flaky_flush(self, batch):
        original_flush(self, batch)
        stopper.calls += 1
        if self.stats.files_recorded >= 12:
            controller.request_pause()
    DirectoryScanner._flush_file_batch = flaky_flush  # type: ignore
    try:
        scanner = DirectoryScanner(db, cp, cfg, scan_id, root, controller=controller)
        try:
            scanner.scan()
        except Exception:
            pass
    finally:
        DirectoryScanner._flush_file_batch = original_flush  # type: ignore

    first_count = db.count_inventory(scan_id)
    assert first_count >= 12
    assert first_count < 50

    # Simulate crash/restart: new DB connection + no controller stop
    db.close()
    db2 = Database(tmp_path / "inventory.sqlite")
    cp2 = CheckpointManager(tmp_path / "scan_state.json")
    scanner2 = DirectoryScanner(db2, cp2, cfg, scan_id, root, controller=ScanController())
    scanner2.scan()
    second_count = db2.count_inventory(scan_id)
    assert second_count == 50
    # uniqueness guaranteed by PK; also ensure no dup paths
    cur = db2.conn.cursor()
    cur.execute("SELECT relative_path, COUNT(*) c FROM inventory WHERE scan_id=? GROUP BY relative_path HAVING c>1", (scan_id,))
    assert cur.fetchall() == []
    cur.close()
    db2.close()


def test_cli_pause_and_resume(tmp_path: Path, permissive_safety):
    # Integration-style test on a synthetic dataset using the actual CLI.
    root = tmp_path / "dataset"
    for d in range(40):
        dpath = root / f"course{d}"
        dpath.mkdir(parents=True)
        for i in range(100):
            (dpath / f"lec{i}.mp4").write_bytes(b"0" * 64)

    project_dir = Path(__file__).resolve().parents[1]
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
        "batch_size": 1,
        "checkpoint_interval_seconds": 1,
        "follow_symlinks": False,
        "language": "en",
        "dataset_scope": "all",
        "output_format": "jsonl",
        "file_categories": {
            "video": [".mp4"], "audio": [".mp3"], "pdf": [".pdf"], "html": [".html", ".htm"],
            "document": [".doc", ".docx"], "presentation": [".ppt", ".pptx"],
            "text_technical": [".txt", ".md"], "image": [".jpg", ".png"]
        }
    }
    config_path = tmp_path / "settings.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    # Set up environment for permissive safety policy in subprocess
    test_env = os.environ.copy()
    test_env["PYTHONPATH"] = str(Path(__file__).resolve().parent) + os.pathsep + test_env.get("PYTHONPATH", "")

    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
    cmd = [sys.executable, str(wrapper), "--config", str(config_path), "scan", "--root", str(root)]
    proc = subprocess.Popen(cmd, cwd=str(project_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=test_env)
    # Wait until some files are recorded, then issue pause command.
    db_path = state_dir / "inventory.sqlite"
    interrupted = False
    deadline = time.time() + 15
    while time.time() < deadline:
        if db_path.exists():
            try:
                db = Database(db_path)
                scan = db.get_latest_scan()
                count = db.count_inventory(scan["scan_id"]) if scan else 0
                db.close()
                if count >= 50 and not interrupted:
                    # Prefer control-file pause for deterministic cross-platform behavior
                    pause_cmd = [sys.executable, str(wrapper), "--config", str(config_path), "pause"]
                    subprocess.run(pause_cmd, cwd=str(project_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, env=test_env)
                    interrupted = True
            except Exception:
                pass
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    if not interrupted:
        try:
            proc.send_signal(signal.SIGINT)
        except Exception:
            pass
    try:
        out, _ = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
    assert proc.returncode == 0
    # Must have either paused/stopped via control or completed; both are acceptable if we prove resume/idempotency.
    assert any(s in out.lower() for s in ["paused", "progress saved", "stopped", "scan completed", "completed", "resuming"])

    # If it completed before pause took effect, force a "resume" run by resetting status only is not supported;
    # instead ensure running scan again is safe (it should report completed and refuse mixing). So handle both cases.
    db = Database(state_dir / "inventory.sqlite")
    scan = db.get_latest_scan()
    status = scan["status"]
    count_before = db.count_inventory(scan["scan_id"])
    db.close()

    if status in ("PAUSED", "STOPPED", "FAILED", "RUNNING"):
        cmd2 = [sys.executable, str(wrapper), "--config", str(config_path), "scan", "--root", str(root)]
        proc2 = subprocess.run(cmd2, cwd=str(project_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120, env=test_env)
        assert proc2.returncode == 0
        assert any(s in proc2.stdout.lower() for s in ["completed", "resuming", "scan completed"])
    else:
        # already completed; run export/validate path and ensure no duplicates
        assert status == "COMPLETED"

    db = Database(state_dir / "inventory.sqlite")
    final_count = db.count_inventory(db.get_latest_scan()["scan_id"])
    assert final_count == 4000
    cur = db.conn.cursor()
    cur.execute("SELECT relative_path, COUNT(*) c FROM inventory GROUP BY relative_path HAVING c>1")
    assert cur.fetchall() == []
    db.close()
