from __future__ import annotations

import os
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

APPROVED_DATASET_ROOT = Path("/mnt/g/NPTEL_Contents")
APPROVED_OUTPUT_ROOT = Path("/mnt/f/NPTEL_AUDIT_OUTPUT")


class PathSafetyError(ValueError):
    pass


@dataclass(frozen=True)
class SafetyPolicy:
    dataset_root: Path = APPROVED_DATASET_ROOT
    output_root: Path = APPROVED_OUTPUT_ROOT
    require_exact_dataset_root: bool = True
    require_source_exists: bool = True
    require_readonly_dataset: bool = True
    require_output_mount: bool = True
    enforce_output_containment: bool = True
    enforce_dataset_output_overlap: bool = True
    reject_symlinks: bool = True
    expected_dataset_mount_sources: Tuple[str, ...] = ("G:",)
    expected_output_mount_sources: Tuple[str, ...] = ("F:",)
    allow_relative_paths: bool = False
    base_dir: Optional[Path] = None


def strict_policy() -> SafetyPolicy:
    return SafetyPolicy()


def permissive_test_policy(base_dir: Optional[Path] = None) -> SafetyPolicy:
    return SafetyPolicy(
        dataset_root=Path("/"),
        output_root=Path("/"),
        require_exact_dataset_root=False,
        require_source_exists=False,
        require_readonly_dataset=False,
        require_output_mount=False,
        enforce_output_containment=False,
        enforce_dataset_output_overlap=False,
        reject_symlinks=False,
        expected_dataset_mount_sources=(),
        expected_output_mount_sources=(),
        allow_relative_paths=True,
        base_dir=base_dir,
    )


_policy: SafetyPolicy = strict_policy()


def get_policy() -> SafetyPolicy:
    return _policy


def set_policy(policy: SafetyPolicy) -> None:
    global _policy
    _policy = policy


def _norm_abs(path: Any, policy: SafetyPolicy) -> Path:
    text = os.fspath(path)
    if "\x00" in text:
        raise PathSafetyError("Path contains a NUL byte")
    if not text.strip():
        raise PathSafetyError("Empty path")
    p = Path(text)
    if not p.is_absolute():
        if not policy.allow_relative_paths:
            raise PathSafetyError(f"Relative paths are not allowed: {text}")
        base = policy.base_dir or Path.cwd()
        p = base / p
    return Path(os.path.normpath(str(p)))


def _canonical(path: Any, policy: SafetyPolicy) -> Path:
    return Path(os.path.realpath(str(_norm_abs(path, policy))))


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _overlap(a: Path, b: Path) -> bool:
    return a == b or _within(a, b) or _within(b, a)


def _symlink_components(path: Path, policy: SafetyPolicy) -> List[Path]:
    p = _norm_abs(path, policy)
    found: List[Path] = []
    current = p
    while True:
        try:
            if current.is_symlink():
                found.append(current)
        except OSError:
            break
        if current.parent == current:
            break
        current = current.parent
    return found


def _mount_table() -> List[Tuple[str, Path, set[str]]]:
    proc = Path("/proc/mounts")
    if not proc.exists():
        return []
    rows: List[Tuple[str, Path, set[str]]] = []
    for line in proc.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        mountpoint = parts[1].replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")
        rows.append((parts[0], Path(mountpoint), set(parts[3].split(","))))
    return rows


def mount_info(path: Any, policy: Optional[SafetyPolicy] = None) -> Dict[str, Any]:
    policy = policy or get_policy()
    target = _canonical(path, policy)
    matches: List[Tuple[str, Path, set[str]]] = []
    for source, mountpoint, options in _mount_table():
        try:
            mp = Path(os.path.realpath(str(mountpoint)))
        except OSError:
            continue
        if _within(target, mp):
            matches.append((source, mp, options))
    if not matches:
        raise PathSafetyError(f"No mount point found for {target}")
    source, mountpoint, options = max(matches, key=lambda item: len(str(item[1])))
    return {"source": source, "mountpoint": mountpoint, "options": options}


def _source_matches(source: str, expected: Tuple[str, ...]) -> bool:
    if not expected:
        return True
    source_l = source.lower()
    return any(item.lower() in source_l for item in expected)


def dataset_root(policy: Optional[SafetyPolicy] = None) -> Path:
    policy = policy or get_policy()
    return _canonical(policy.dataset_root, policy)


def output_root(policy: Optional[SafetyPolicy] = None) -> Path:
    policy = policy or get_policy()
    return _canonical(policy.output_root, policy)


def validate_dataset_root(root: Any = None, policy: Optional[SafetyPolicy] = None) -> Path:
    policy = policy or get_policy()
    raw = policy.dataset_root if root is None else root
    abs_path = _norm_abs(raw, policy)
    canonical = _canonical(abs_path, policy)

    if policy.require_exact_dataset_root:
        approved_abs = _norm_abs(policy.dataset_root, policy)
        approved_canonical = _canonical(policy.dataset_root, policy)
        if abs_path != approved_abs or canonical != approved_canonical:
            raise PathSafetyError(f"Dataset root must be exactly {approved_canonical}, got {abs_path}")

    if policy.reject_symlinks and _symlink_components(abs_path, policy):
        raise PathSafetyError(f"Dataset path contains a symlink: {abs_path}")

    if policy.require_source_exists:
        if not canonical.exists():
            raise PathSafetyError(f"Dataset root does not exist: {canonical}")
        if not canonical.is_dir():
            raise PathSafetyError(f"Dataset root is not a directory: {canonical}")

    out = output_root(policy)
    if policy.enforce_dataset_output_overlap and _overlap(canonical, out):
        raise PathSafetyError(f"Dataset root overlaps output root: {canonical}")

    if policy.require_readonly_dataset:
        info = mount_info(canonical, policy)
        options = info["options"]
        if "ro" not in options or "rw" in options:
            raise PathSafetyError(f"Dataset is not mounted read-only: {canonical}")
        if not _source_matches(str(info["source"]), policy.expected_dataset_mount_sources):
            raise PathSafetyError(f"Unexpected dataset mount source: {info['source']}")
    return canonical


def validate_output_root(policy: Optional[SafetyPolicy] = None) -> Path:
    policy = policy or get_policy()
    abs_path = _norm_abs(policy.output_root, policy)
    canonical = _canonical(abs_path, policy)

    if policy.enforce_output_containment or policy.require_output_mount:
        if not canonical.exists():
            raise PathSafetyError(f"Output root does not exist: {canonical}")
        if not canonical.is_dir():
            raise PathSafetyError(f"Output root is not a directory: {canonical}")

    if policy.reject_symlinks and _symlink_components(abs_path, policy):
        raise PathSafetyError(f"Output root contains a symlink: {abs_path}")

    src = dataset_root(policy)
    if policy.enforce_dataset_output_overlap and _overlap(canonical, src):
        raise PathSafetyError(f"Output root overlaps dataset root: {canonical}")

    if policy.require_output_mount:
        info = mount_info(canonical, policy)
        options = info["options"]
        if "ro" in options or "rw" not in options:
            raise PathSafetyError(f"Output root is not mounted read-write: {canonical}")
        if not _source_matches(str(info["source"]), policy.expected_output_mount_sources):
            raise PathSafetyError(f"Unexpected output mount source: {info['source']}")
    return canonical


def validate_output_path(
    path: Any,
    kind: str = "file",
    policy: Optional[SafetyPolicy] = None,
    label: str = "output path",
) -> Path:
    policy = policy or get_policy()
    abs_path = _norm_abs(path, policy)
    canonical = _canonical(abs_path, policy)

    if not policy.enforce_output_containment:
        return canonical if canonical.exists() or abs_path.exists() else abs_path

    out = validate_output_root(policy)
    src = dataset_root(policy)
    if not _within(canonical, out):
        raise PathSafetyError(f"{label} escapes output root: {abs_path}")
    if policy.enforce_dataset_output_overlap and _overlap(canonical, src):
        raise PathSafetyError(f"{label} overlaps dataset root: {abs_path}")
    if policy.reject_symlinks and _symlink_components(abs_path, policy):
        raise PathSafetyError(f"{label} contains a symlink: {abs_path}")

    parent = canonical if kind == "dir" else canonical.parent
    if not _within(parent, out):
        raise PathSafetyError(f"{label} parent escapes output root: {parent}")
    if parent.exists() and not parent.is_dir():
        raise PathSafetyError(f"{label} parent is not a directory: {parent}")
    if canonical.exists():
        if kind == "file" and not canonical.is_file():
            raise PathSafetyError(f"{label} is not a file: {canonical}")
        if kind == "dir" and not canonical.is_dir():
            raise PathSafetyError(f"{label} is not a directory: {canonical}")
    return canonical


def validate_source_path(path: Any, policy: Optional[SafetyPolicy] = None) -> Path:
    policy = policy or get_policy()
    src = validate_dataset_root(policy=policy)
    abs_path = _norm_abs(path, policy)
    canonical = _canonical(abs_path, policy)
    if not _within(canonical, src):
        raise PathSafetyError(f"Source path escapes dataset root: {abs_path}")
    if policy.reject_symlinks and _symlink_components(abs_path, policy):
        raise PathSafetyError(f"Source path contains a symlink: {abs_path}")
    return canonical


def validate_database_path(path: Any, policy: Optional[SafetyPolicy] = None) -> Path:
    db = validate_output_path(path, kind="file", policy=policy, label="database")
    for suffix in ("-wal", "-shm", "-journal"):
        validate_output_path(Path(str(db) + suffix), kind="file", policy=policy, label=f"database {suffix}")
    validate_output_path(db.with_suffix(db.suffix + ".tmp"), kind="file", policy=policy, label="database temp file")
    return db


def validate_runtime_paths(cfg: Dict[str, Any], paths: Dict[str, Any], policy: Optional[SafetyPolicy] = None) -> None:
    validate_dataset_root(paths.get("dataset_root", cfg.get("dataset_root")), policy=policy)
    validate_output_root(policy=policy)
    file_keys = (
        "database",
        "checkpoint",
        "inventory_output",
        "processing_queue_output",
        "errors_output",
        "lock_file",
        "control_file",
    )
    dir_keys = ("manifests_dir", "reports_dir", "logs_dir")
    for key in file_keys:
        if key in paths:
            validate_output_path(paths[key], kind="file", policy=policy, label=key)
    for key in dir_keys:
        if key in paths:
            validate_output_path(paths[key], kind="dir", policy=policy, label=key)
    if "database" in paths:
        validate_database_path(paths["database"], policy=policy)
    if "inventory_output" in paths:
        inv = Path(paths["inventory_output"])
        validate_output_path(inv.with_suffix(inv.suffix + ".tmp"), kind="file", policy=policy, label="inventory temp file")
    if "processing_queue_output" in paths:
        inv = Path(paths["processing_queue_output"])
        validate_output_path(inv.with_suffix(inv.suffix + ".tmp"), kind="file", policy=policy, label="processing queue temp file")
    if "errors_output" in paths:
        inv = Path(paths["errors_output"])
        validate_output_path(inv.with_suffix(inv.suffix + ".tmp"), kind="file", policy=policy, label="errors temp file")


def safe_mkdir(path: Any, parents: bool = True, exist_ok: bool = True, policy: Optional[SafetyPolicy] = None) -> Path:
    target = validate_output_path(path, kind="dir", policy=policy, label="directory")
    target.mkdir(parents=parents, exist_ok=exist_ok)
    return target


def safe_unlink(path: Any, policy: Optional[SafetyPolicy] = None) -> bool:
    target = validate_output_path(path, kind="file", policy=policy, label="delete target")
    if target.exists():
        target.unlink()
        return True
    return False


def safe_replace(source: Any, destination: Any, policy: Optional[SafetyPolicy] = None) -> None:
    src = validate_output_path(source, kind="file", policy=policy, label="replace source")
    dst = validate_output_path(destination, kind="file", policy=policy, label="replace target")
    os.replace(str(src), str(dst))


def safe_copy2(source: Any, destination: Any, policy: Optional[SafetyPolicy] = None) -> None:
    src = validate_output_path(source, kind="file", policy=policy, label="copy source")
    dst = validate_output_path(destination, kind="file", policy=policy, label="copy target")
    shutil.copy2(str(src), str(dst))


@contextmanager
def safe_open_write(path: Any, policy: Optional[SafetyPolicy] = None, **kwargs: Any) -> Iterator[Any]:
    target = validate_output_path(path, kind="file", policy=policy, label="write target")
    safe_mkdir(target.parent, policy=policy)
    handle = open(str(target), "w", **kwargs)
    try:
        yield handle
    finally:
        handle.close()
