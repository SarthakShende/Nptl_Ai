from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional

from .utils import read_json

DEFAULT_CONFIG: Dict[str, Any] = {
    "dataset_root": "/mnt/g/NPTEL_Contents",
    "database_path": "/mnt/f/NPTEL_AUDIT_OUTPUT/state/inventory.sqlite",
    "checkpoint_path": "/mnt/f/NPTEL_AUDIT_OUTPUT/state/scan_state.json",
    "inventory_output": "/mnt/f/NPTEL_AUDIT_OUTPUT/manifests/inventory.jsonl",
    "processing_queue_output": "/mnt/f/NPTEL_AUDIT_OUTPUT/manifests/processing_queue.jsonl",
    "errors_output": "/mnt/f/NPTEL_AUDIT_OUTPUT/manifests/errors.jsonl",
    "batch_size": 500,
    "checkpoint_interval_seconds": 30,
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
}


class ConfigError(ValueError):
    pass


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(config_path: Path) -> Dict[str, Any]:
    data = read_json(config_path, default=None)
    if data is None:
        # if missing, use defaults but keep it explicit
        cfg = dict(DEFAULT_CONFIG)
        return cfg
    if not isinstance(data, dict):
        raise ConfigError(f"Config must be a JSON object: {config_path}")
    cfg = deep_merge(DEFAULT_CONFIG, data)
    validate_config(cfg)
    return cfg


def validate_config(cfg: Dict[str, Any]) -> None:
    required = [
        "dataset_root",
        "database_path",
        "checkpoint_path",
        "inventory_output",
        "processing_queue_output",
        "errors_output",
        "batch_size",
        "checkpoint_interval_seconds",
        "follow_symlinks",
        "language",
        "dataset_scope",
        "output_format",
        "file_categories",
    ]
    missing = [k for k in required if k not in cfg]
    if missing:
        raise ConfigError(f"Missing config keys: {missing}")
    if not isinstance(cfg["batch_size"], int) or cfg["batch_size"] <= 0 or cfg["batch_size"] > 100000:
        raise ConfigError("batch_size must be a positive integer (<=100000)")
    if not isinstance(cfg["checkpoint_interval_seconds"], int) or cfg["checkpoint_interval_seconds"] <= 0:
        raise ConfigError("checkpoint_interval_seconds must be a positive integer")
    if not isinstance(cfg["follow_symlinks"], bool):
        raise ConfigError("follow_symlinks must be boolean")
    if cfg["output_format"] != "jsonl":
        raise ConfigError("output_format must be 'jsonl' for Phase 1")
    if not isinstance(cfg["file_categories"], dict) or not cfg["file_categories"]:
        raise ConfigError("file_categories must be a non-empty object")
    # normalize extensions
    norm: Dict[str, list] = {}
    for cat, exts in cfg["file_categories"].items():
        if not isinstance(cat, str) or not isinstance(exts, list):
            raise ConfigError("file_categories must map category names to extension lists")
        cleaned = []
        for e in exts:
            if not isinstance(e, str) or not e.strip():
                continue
            e2 = e.lower().strip()
            if not e2.startswith("."):
                e2 = "." + e2
            cleaned.append(e2)
        norm[cat] = sorted(set(cleaned))
    cfg["file_categories"] = norm


def config_fingerprint(cfg: Dict[str, Any]) -> str:
    # Fingerprint only scan-relevant settings (not output paths)
    relevant = {
        "dataset_root": str(cfg.get("dataset_root")),
        "follow_symlinks": bool(cfg.get("follow_symlinks")),
        "language": cfg.get("language"),
        "dataset_scope": cfg.get("dataset_scope"),
        "file_categories": cfg.get("file_categories"),
    }
    payload = json.dumps(relevant, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def resolve_path(base_dir: Path, value: str) -> Path:
    p = Path(value)
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()
