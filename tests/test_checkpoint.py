from pathlib import Path

from engine.checkpoint import CheckpointManager


def test_checkpoint_save_load_and_status(tmp_path: Path, permissive_safety):
    path = tmp_path / "scan_state.json"
    cp = CheckpointManager(path)
    state = cp.init_state("scan123", "E:/NPTEL_Contents", "cfg", started_at="2026-01-01T00:00:00.000000Z")
    assert state["scan_id"] == "scan123"
    loaded = cp.load()
    assert loaded["status"] == "RUNNING"
    loaded["files_recorded"] = 42
    cp.save(loaded)
    reloaded = cp.load()
    assert reloaded["files_recorded"] == 42
    cp.mark_status("PAUSED")
    assert cp.load()["status"] == "PAUSED"