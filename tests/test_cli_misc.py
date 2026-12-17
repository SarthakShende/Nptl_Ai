import json
import os
import subprocess
import sys
from pathlib import Path

from engine.locking import ProcessLock


def run_cli(project_dir: Path, config_path: Path, *args: str, cwd: Path | None = None, env=None):
    """Run CLI with test environment that enables permissive safety policy."""
    test_env = os.environ.copy()
    test_env["PYTHONPATH"] = str(Path(__file__).resolve().parent) + os.pathsep + test_env.get("PYTHONPATH", "")
    if env:
        test_env.update(env)
    wrapper = Path(__file__).resolve().parent / "cli_test_wrapper.py"
    cmd = [sys.executable, str(wrapper), "--config", str(config_path), *args]
    return subprocess.run(cmd, cwd=str(cwd or project_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=test_env)


def test_reject_missing_dataset_root(tmp_path: Path, permissive_safety):
    project_dir = Path(__file__).resolve().parents[1]
    state_dir = tmp_path / "state"
    manifests = tmp_path / "manifests"
    state_dir.mkdir()
    manifests.mkdir()
    config = {
        "dataset_root": str(tmp_path / "DOES_NOT_EXIST"),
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
        "file_categories": {"video": [".mp4"], "pdf": [".pdf"], "html": [".html"], "text_technical": [".txt"]},
    }
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps(config), encoding="utf-8")
    r = run_cli(project_dir, cfg, "scan", "--root", config["dataset_root"])
    assert r.returncode != 0
    assert "does not exist" in r.stdout.lower()


def test_lock_prevents_concurrent_scan(tmp_path: Path, permissive_safety):
    project_dir = Path(__file__).resolve().parents[1]
    root = tmp_path / "dataset"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    state_dir = tmp_path / "state"
    manifests = tmp_path / "manifests"
    state_dir.mkdir()
    manifests.mkdir()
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
        "file_categories": {"video": [".mp4"], "pdf": [".pdf"], "html": [".html"], "text_technical": [".txt"]},
    }
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps(config), encoding="utf-8")

    lock = ProcessLock(state_dir / "scan.lock")
    assert lock.acquire()
    try:
        r = run_cli(project_dir, cfg, "scan", "--root", str(root))
        assert r.returncode != 0
        assert "lock" in r.stdout.lower() or "already" in r.stdout.lower()
    finally:
        lock.release()


def test_incompatible_root_rejected(tmp_path: Path, permissive_safety):
    project_dir = Path(__file__).resolve().parents[1]
    root1 = tmp_path / "dataset1"
    root2 = tmp_path / "dataset2"
    root1.mkdir(); root2.mkdir()
    (root1 / "a.txt").write_text("x", encoding="utf-8")
    (root2 / "b.txt").write_text("y", encoding="utf-8")
    state_dir = tmp_path / "state"
    manifests = tmp_path / "manifests"
    state_dir.mkdir(); manifests.mkdir()
    def cfg_for(root):
        return {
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
            "file_categories": {"video": [".mp4"], "pdf": [".pdf"], "html": [".html"], "text_technical": [".txt"]},
        }
    cfg1 = tmp_path / "s1.json"
    cfg2 = tmp_path / "s2.json"
    cfg1.write_text(json.dumps(cfg_for(root1)), encoding="utf-8")
    cfg2.write_text(json.dumps(cfg_for(root2)), encoding="utf-8")
    r1 = run_cli(project_dir, cfg1, "scan", "--root", str(root1))
    assert r1.returncode == 0
    r2 = run_cli(project_dir, cfg2, "scan", "--root", str(root2))
    assert r2.returncode != 0
    assert "incompatible" in r2.stdout.lower()
