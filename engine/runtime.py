from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict

from .config import config_fingerprint, load_config, resolve_path, validate_config
from .database import Database
from .safety import validate_database_path, validate_dataset_root, validate_runtime_paths
from .utils import ensure_parent


def get_base_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def load_app_config(args: argparse.Namespace | None = None, config_path: str | None = None) -> Dict[str, Any]:
    base = get_base_dir()
    cfg_path_value = config_path or (getattr(args, "config", None) if args else None)
    config_path_resolved = Path(cfg_path_value) if cfg_path_value else base / "config" / "settings.json"
    if not config_path_resolved.is_absolute():
        config_path_resolved = (base / config_path_resolved).resolve()
    cfg = load_config(config_path_resolved)
    if args is not None:
        if getattr(args, "root", None):
            cfg["dataset_root"] = args.root
        if getattr(args, "batch_size", None):
            cfg["batch_size"] = int(args.batch_size)
        if getattr(args, "checkpoint_interval", None):
            cfg["checkpoint_interval_seconds"] = int(args.checkpoint_interval)
        if getattr(args, "follow_symlinks", None) is not None:
            cfg["follow_symlinks"] = bool(args.follow_symlinks)
    validate_config(cfg)
    validate_dataset_root(cfg["dataset_root"])
    cfg["_config_path"] = str(config_path_resolved)
    cfg["_base_dir"] = str(base)
    cfg["_config_hash"] = config_fingerprint(cfg)
    return cfg


def resolve_runtime_paths(cfg: Dict[str, Any]) -> Dict[str, Path]:
    base = Path(cfg["_base_dir"])
    db = resolve_path(base, cfg["database_path"])
    checkpoint = resolve_path(base, cfg["checkpoint_path"])
    inventory_output = resolve_path(base, cfg["inventory_output"])
    processing_queue_output = resolve_path(base, cfg["processing_queue_output"])
    errors_output = resolve_path(base, cfg["errors_output"])
    state_dir = db.parent
    manifests_dir = inventory_output.parent
    reports_dir = manifests_dir.parent / "reports" if manifests_dir.name == "manifests" else base / "data" / "reports"
    paths = {
        "dataset_root": Path(cfg["dataset_root"]),
        "database": db,
        "checkpoint": checkpoint,
        "inventory_output": inventory_output,
        "processing_queue_output": processing_queue_output,
        "errors_output": errors_output,
        "manifests_dir": manifests_dir,
        "reports_dir": reports_dir,
        "logs_dir": db.parent.parent / "logs",
        "lock_file": state_dir / "scan.lock",
        "control_file": state_dir / "control.json",
        "config_path": Path(cfg["_config_path"]),
        "base_dir": base,
    }
    validate_runtime_paths(cfg, paths)
    return paths


def ensure_db(cfg: Dict[str, Any], paths: Dict[str, Path]) -> Database:
    validate_runtime_paths(cfg, paths)
    validate_database_path(paths["database"])
    ensure_parent(paths["database"])
    db = Database(paths["database"])
    db.init_schema()
    return db
