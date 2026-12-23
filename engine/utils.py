from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from .safety import safe_mkdir, safe_open_write, safe_replace, validate_output_path, validate_source_path

ISO_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime(ISO_FMT)


def utc_now_dt() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.strptime(ts, ISO_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except Exception:
            return None


def is_windows() -> bool:
    return os.name == "nt" or platform.system().lower().startswith("win")


def normalize_ext(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    return ext


def safe_relpath(path: Path, root: Path) -> str:
    """Return a normalized relative path string using forward slashes for stability."""
    try:
        rel = path.relative_to(root)
    except Exception:
        # Fall back to os.path.relpath for odd cases
        rel = Path(os.path.relpath(str(path), str(root)))
    # Use as_posix for consistent DB keys across platforms
    return rel.as_posix()


def to_long_path(path: str | Path) -> str:
    """Best-effort Windows long-path support."""
    p = str(path)
    if not is_windows():
        return p
    if p.startswith("\\\\?\\"):
        return p
    # UNC path
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p.lstrip("\\")
    if len(p) >= 240 and re.match(r"^[A-Za-z]:", p):
        return "\\\\?\\" + p
    return p


def file_id_for(rel_path: str, size_bytes: Optional[int], mtime_ns: Optional[int]) -> str:
    """Deterministic file identity key for inventory uniqueness within a scan.

    Uses normalized relative path as primary identity. Size/mtime are included as
    secondary attributes to detect replacement; but uniqueness in DB is on rel_path.
    """
    key = rel_path
    return hashlib.sha1(key.encode("utf-8", errors="surrogatepass")).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    source = validate_source_path(path)
    h = hashlib.sha256()
    with open(to_long_path(source), "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_parent(path: Path) -> None:
    safe_mkdir(Path(path).parent)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def atomic_write_json(path: Path, data: Any) -> None:
    target = validate_output_path(path, kind="file", label="json output")
    tmp = target.with_suffix(target.suffix + ".tmp")
    validate_output_path(tmp, kind="file", label="json temp output")
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, target)


def atomic_write_text(path: Path, text: str) -> None:
    target = validate_output_path(path, kind="file", label="text output")
    tmp = target.with_suffix(target.suffix + ".tmp")
    validate_output_path(tmp, kind="file", label="text temp output")
    with safe_open_write(tmp, encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    safe_replace(tmp, target)


def json_dumps_line(obj: Dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def clamp_int(value: Any, default: int, min_value: int, max_value: int) -> int:
    try:
        v = int(value)
    except Exception:
        return default
    return max(min_value, min(max_value, v))


def human_bytes(n: Optional[int]) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ["B", "KB", "MB", "GB", "TB", "PB"]:
        if size < 1024 or unit == "PB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{n} B"


def human_duration(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "unknown"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m {sec}s"
    if m > 0:
        return f"{m}m {sec}s"
    return f"{sec}s"


def safe_stat(path: Path, follow_symlinks: bool = False) -> Optional[os.stat_result]:
    try:
        return os.stat(to_long_path(path), follow_symlinks=follow_symlinks)
    except Exception:
        return None


def is_symlink_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except Exception:
        pass
    # Windows junction detection
    if is_windows():
        try:
            st = os.lstat(to_long_path(path))
            # FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
            attrs = getattr(st, "st_file_attributes", 0)
            return bool(attrs & 0x0400)
        except Exception:
            return False
    return False


def sanitize_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    # Keep original characters but remove NULs which break some tools
    return value.replace("\x00", "")


def get_dir_size_quick(_path: Path) -> Optional[int]:
    # Intentionally not used; placeholder to avoid accidental full scans.
    return None
