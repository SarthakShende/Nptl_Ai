from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from .safety import safe_unlink, validate_output_path
from .utils import atomic_write_json, read_json, utc_now


@dataclass
class ScanState:
    scan_id: str
    dataset_root: str
    status: str
    current_directory: Optional[str]
    last_processed_path: Optional[str]
    directories_completed: int
    directories_pending: int
    files_discovered: int
    files_recorded: int
    error_count: int
    started_at: str
    updated_at: str
    last_resume_at: Optional[str] = None
    configuration_hash: Optional[str] = None


class CheckpointManager:
    def __init__(self, state_path: Path):
        self.state_path = validate_output_path(state_path, kind="file", label="checkpoint")

    def load(self) -> Optional[Dict[str, Any]]:
        data = read_json(self.state_path, default=None)
        if not isinstance(data, dict):
            return None
        return data

    def save(self, state: Dict[str, Any]) -> None:
        state = dict(state)
        state["updated_at"] = utc_now()
        atomic_write_json(self.state_path, state)

    def clear(self) -> None:
        safe_unlink(self.state_path)

    def mark_status(self, status: str) -> Optional[Dict[str, Any]]:
        state = self.load()
        if not state:
            return None
        state["status"] = status
        self.save(state)
        return state

    def init_state(
        self,
        scan_id: str,
        dataset_root: str,
        configuration_hash: str,
        started_at: str,
        resumed: bool = False,
    ) -> Dict[str, Any]:
        existing = self.load() or {}
        state = {
            "scan_id": scan_id,
            "dataset_root": dataset_root,
            "status": "RUNNING",
            "current_directory": existing.get("current_directory"),
            "last_processed_path": existing.get("last_processed_path"),
            "directories_completed": int(existing.get("directories_completed", 0)),
            "directories_pending": int(existing.get("directories_pending", 0)),
            "files_discovered": int(existing.get("files_discovered", 0)),
            "files_recorded": int(existing.get("files_recorded", 0)),
            "error_count": int(existing.get("error_count", 0)),
            "started_at": existing.get("started_at", started_at),
            "updated_at": utc_now(),
            "last_resume_at": utc_now() if resumed else existing.get("last_resume_at"),
            "configuration_hash": configuration_hash,
        }
        self.save(state)
        return state
