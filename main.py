from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from engine.checkpoint import CheckpointManager
from engine.config import ConfigError
from engine.database import Database
from engine.safety import PathSafetyError
from engine.exporter import (
    export_courses_jsonl,
    export_duplicate_candidates_jsonl,
    export_errors_jsonl,
    export_inventory_jsonl,
    export_processing_queue_jsonl,
)
from engine.locking import ProcessLock
from engine.reporter import generate_reports, print_status
from engine.runtime import ensure_db, load_app_config, resolve_runtime_paths
from engine.scanner import DirectoryScanner, GracefulStop, ScanController
from engine.safety import PathSafetyError, safe_mkdir, safe_unlink, validate_output_path, validate_runtime_paths
from engine.utils import atomic_write_json, ensure_parent, human_bytes, human_duration, utc_now
from engine.validator import validate_inventory, write_validation_report

APP_NAME = "NPTEL AI — Phase 1 Inventory Engine"


class Console:
    def __init__(self, quiet: bool = False):
        self.quiet = quiet
        self._lock = threading.Lock()
        self._last_line_len = 0

    def banner(self, dataset: str, db_path: str, output: str) -> None:
        self.write("=" * 50)
        self.write("           NPTEL AI — PHASE 1")
        self.write("       DATASET INVENTORY ENGINE")
        self.write("=" * 50)
        self.write("")
        self.write(f"Dataset: {dataset}")
        self.write(f"Database: {db_path}")
        self.write(f"Output: {output}")
        self.write("")

    def write(self, msg: str = "") -> None:
        with self._lock:
            print(msg, flush=True)

    def info(self, msg: str) -> None:
        self.write(f"[INFO] {msg}")

    def warn(self, msg: str) -> None:
        self.write(f"[WARN] {msg}")

    def error(self, msg: str) -> None:
        self.write(f"[ERROR] {msg}")

    def progress(self, stats: Any, start_time: float) -> None:
        # Single-line-ish periodic block (multi-line but compact and CMD-friendly)
        elapsed = max(0.001, time.monotonic() - start_time)
        rate = stats.files_discovered / elapsed
        # ETA only when we know pending dirs? not meaningful; show unknown unless completed.
        eta = "unknown"
        with self._lock:
            print("-" * 50, flush=True)
            print(f"Elapsed: {human_duration(elapsed)} | Speed: {rate:,.1f} files/s", flush=True)
            print(
                f"Discovered: {stats.files_discovered:,} | Recorded: {stats.files_recorded:,} | Skipped(existing): {stats.files_skipped_existing:,}",
                flush=True,
            )
            print(
                f"Dirs completed: {stats.directories_completed:,} | Dirs pending: {stats.directories_pending:,} | Errors: {stats.errors:,}",
                flush=True,
            )
            print(f"Current dir: {stats.current_directory or '-'}", flush=True)
            print(f"Last checkpoint: {stats.last_checkpoint_at or '-'}", flush=True)
            print(f"ETA: {eta}", flush=True)


def get_base_dir() -> Path:
    # Backward-compatible wrapper for existing imports/tests if any.
    from engine.runtime import get_base_dir as _get_base_dir
    return _get_base_dir()


def setup_logging(logs_dir: Path) -> None:
    import logging

    for name in ("application.log", "scan.log"):
        validate_output_path(logs_dir / name, kind="file", label="log file")
    safe_mkdir(logs_dir)
    root = logging.getLogger()
    if root.handlers:
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.FileHandler(logs_dir / "application.log", encoding="utf-8"),
            logging.FileHandler(logs_dir / "scan.log", encoding="utf-8"),
        ],
    )


def get_logger():
    import logging

    return logging.getLogger("nptel")


def find_compatible_scan(db: Database, dataset_root: Path, config_hash: str) -> Optional[Any]:
    scan = db.get_latest_scan()
    if not scan:
        return None
    if str(Path(scan["dataset_root"])) != str(dataset_root):
        return scan  # incompatible but return for message
    if scan["configuration_hash"] != config_hash:
        return scan
    return scan


def cmd_scan(args: argparse.Namespace) -> int:
    console = Console()
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    setup_logging(paths["logs_dir"])
    log = get_logger()

    console.banner(str(paths["dataset_root"]), str(paths["database"]), str(paths["inventory_output"]))

    if not paths["dataset_root"].exists():
        console.error(f"Dataset root does not exist: {paths['dataset_root']}")
        return 2
    if not paths["dataset_root"].is_dir():
        console.error(f"Dataset root is not a directory: {paths['dataset_root']}")
        return 2

    lock = ProcessLock(paths["lock_file"])
    if not lock.acquire():
        console.error("Another scan process appears to be running (lock file active).")
        console.error(f"Lock: {paths['lock_file']}")
        return 3

    db = None
    try:
        db = ensure_db(cfg, paths)
        latest = db.get_latest_scan()
        scan_id = None
        resuming = False

        if latest:
            same_root = str(Path(latest["dataset_root"])) == str(paths["dataset_root"])
            same_cfg = latest["configuration_hash"] == cfg["_config_hash"]
            if not same_root or not same_cfg:
                console.error("Existing scan found but it is incompatible with the requested scan.")
                console.error(f"Existing scan_id: {latest['scan_id']}")
                console.error(f"Existing root: {latest['dataset_root']}")
                console.error(f"Requested root: {paths['dataset_root']}")
                console.error(f"Config match: {same_cfg}")
                console.error("Use a different --db/--config/state paths or run `python main.py reset --confirm` after backing up state.")
                return 4
            scan_id = latest["scan_id"]
            # Resume existing scan
            if latest["status"] in ("COMPLETED",):
                console.write("Previous scan is COMPLETED.")
                console.write("Starting a fresh scan is blocked to avoid mixing records in the same DB.")
                console.write("Use `python main.py reset --confirm` (after backup) or point to a new database path.")
                return 5
            resuming = True
            console.write("Previous scan detected.")
            console.write("")
            cp = db.get_checkpoint(scan_id)
            console.write(f"Status: {latest['status']}")
            console.write(f"Files recorded: {(cp['files_recorded'] if cp else 0):,}")
            console.write(f"Directories completed: {(cp['directories_completed'] if cp else 0):,}")
            console.write("")
            console.write("Resuming previous scan...")
            console.write("")
            db.update_scan_status(scan_id, "RUNNING")
        else:
            scan_id = uuid.uuid4().hex[:16]
            db.create_scan(scan_id, str(paths["dataset_root"]), cfg["_config_hash"], status="RUNNING")
            console.write("No previous scan found. Starting new scan.")
            console.write(f"Scan ID: {scan_id}")
            console.write("")

        checkpoint = CheckpointManager(paths["checkpoint"])
        # initialize/refresh state file
        state = checkpoint.load() or {}
        if not state or state.get("scan_id") != scan_id:
            checkpoint.init_state(scan_id, str(paths["dataset_root"]), cfg["_config_hash"], started_at=utc_now(), resumed=resuming)
        else:
            state["status"] = "RUNNING"
            if resuming:
                state["last_resume_at"] = utc_now()
            state["configuration_hash"] = cfg["_config_hash"]
            checkpoint.save(state)

        controller = ScanController()
        stop_state = {"reason": None}

        def handle_signal(signum, frame):
            stop_state["reason"] = f"signal:{signum}"
            console.write("")
            console.write("Pause/stop requested. Finishing current step and saving checkpoint...")
            controller.request_pause()

        # Register SIGINT/SIGTERM
        old_int = signal.getsignal(signal.SIGINT)
        old_term = getattr(signal, "SIGTERM", None)
        old_term_handler = signal.getsignal(signal.SIGTERM) if old_term is not None else None
        signal.signal(signal.SIGINT, handle_signal)
        if old_term is not None:
            try:
                signal.signal(signal.SIGTERM, handle_signal)
            except Exception:
                pass

        # Also watch control file for pause/stop commands
        def control_watcher():
            while not controller.should_stop():
                try:
                    if paths["control_file"].exists():
                        data = json.loads(paths["control_file"].read_text(encoding="utf-8"))
                        cmd = str(data.get("command", "")).lower()
                        target = data.get("scan_id")
                        if (not target or target == scan_id) and cmd in ("pause", "stop"):
                            stop_state["reason"] = f"control:{cmd}"
                            if cmd == "pause":
                                controller.request_pause()
                            else:
                                controller.request_stop()
                            return
                except Exception:
                    pass
                time.sleep(1.0)

        t = threading.Thread(target=control_watcher, daemon=True)
        t.start()

        scanner = DirectoryScanner(
            db=db,
            checkpoint=checkpoint,
            config=cfg,
            scan_id=scan_id,
            dataset_root=paths["dataset_root"],
            controller=controller,
            console=console,
        )

        final_status = "COMPLETED"
        try:
            stats = scanner.scan()
            # Mark completed
            db.update_scan_status(scan_id, "COMPLETED", completed=True)
            cp_state = checkpoint.load() or {}
            cp_state.update({
                "status": "COMPLETED",
                "current_directory": None,
                "directories_completed": stats.directories_completed,
                "directories_pending": stats.directories_pending,
                "files_discovered": stats.files_discovered,
                "files_recorded": db.count_inventory(scan_id),
                "error_count": stats.errors,
                "last_processed_path": stats.last_processed_path,
            })
            checkpoint.save(cp_state)
            db.save_checkpoint(
                scan_id,
                current_directory=None,
                last_processed_path=stats.last_processed_path,
                directories_completed=stats.directories_completed,
                directories_pending=stats.directories_pending,
                files_discovered=stats.files_discovered,
                files_recorded=db.count_inventory(scan_id),
                error_count=stats.errors,
            )
            console.write("")
            console.write("Scan completed.")
            console.write(f"Files recorded: {db.count_inventory(scan_id):,}")
            console.write(f"Errors: {stats.errors:,}")
            console.write("Run: python main.py report")
            return 0
        except GracefulStop:
            is_pause = controller.is_pause() or (stop_state.get("reason") == "control:pause")
            final_status = "PAUSED" if is_pause else "STOPPED"
            db.update_scan_status(scan_id, final_status, completed=False)
            # Ensure checkpoint reflects DB counts
            counts = db.get_scan_counts(scan_id)
            cp_state = checkpoint.load() or {}
            cp_state.update({
                "scan_id": scan_id,
                "dataset_root": str(paths["dataset_root"]),
                "status": final_status,
                "current_directory": scanner.stats.current_directory,
                "last_processed_path": scanner.stats.last_processed_path,
                "directories_completed": counts["dirs_completed"],
                "directories_pending": counts["dirs_pending"],
                "files_discovered": scanner.stats.files_discovered,
                "files_recorded": counts["inventory"],
                "error_count": counts["errors"],
                "configuration_hash": cfg["_config_hash"],
            })
            checkpoint.save(cp_state)
            db.save_checkpoint(
                scan_id,
                current_directory=scanner.stats.current_directory,
                last_processed_path=scanner.stats.last_processed_path,
                directories_completed=counts["dirs_completed"],
                directories_pending=counts["dirs_pending"],
                files_discovered=scanner.stats.files_discovered,
                files_recorded=counts["inventory"],
                error_count=counts["errors"],
            )
            console.write("")
            console.write(f"Scan {final_status.lower()}. Progress saved.")
            console.write(f"Files recorded: {counts['inventory']:,}")
            console.write(f"Directories completed: {counts['dirs_completed']:,}")
            console.write(f"Directories pending: {counts['dirs_pending']:,}")
            console.write("Resume with: python main.py scan --root " + f'"{paths["dataset_root"]}"')
            log.info("Scan %s: %s", final_status.lower(), scan_id)
            return 0
        except KeyboardInterrupt:
            # fallback
            db.update_scan_status(scan_id, "PAUSED", completed=False)
            checkpoint.mark_status("PAUSED")
            console.write("")
            console.write("Interrupted. Progress saved where possible.")
            console.write("Resume with: python main.py scan --root " + f'"{paths["dataset_root"]}"')
            return 130
        except Exception as e:
            db.update_scan_status(scan_id, "FAILED", completed=False)
            cp_state = checkpoint.load() or {}
            cp_state["status"] = "FAILED"
            cp_state["error"] = str(e)
            checkpoint.save(cp_state)
            console.error(f"Scan failed: {type(e).__name__}: {e}")
            log.exception("Scan failed")
            return 1
        finally:
            # clear control file if it targeted this scan
            try:
                if paths["control_file"].exists():
                    data = json.loads(paths["control_file"].read_text(encoding="utf-8"))
                    if not data.get("scan_id") or data.get("scan_id") == (db.get_latest_scan()["scan_id"] if db else None):
                        safe_unlink(paths["control_file"])
            except Exception:
                pass
            try:
                signal.signal(signal.SIGINT, old_int)
                if old_term is not None and old_term_handler is not None:
                    signal.signal(signal.SIGTERM, old_term_handler)
            except Exception:
                pass
            if db:
                db.close()
            lock.release()

    except Exception as e:
        console.error(f"Fatal error: {type(e).__name__}: {e}")
        try:
            lock.release()
        except Exception:
            pass
        return 1


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    db = ensure_db(cfg, paths)
    try:
        checkpoint_state = CheckpointManager(paths["checkpoint"]).load()
        status = print_status(db, checkpoint_state=checkpoint_state)
        if status.get("error"):
            print(status["error"])
            return 1
        print("=" * 50)
        print("NPTEL AI — Scan Status")
        print("=" * 50)
        for k in [
            "scan_id", "dataset_root", "status", "files_recorded_db", "files_discovered_checkpoint",
            "directories_completed", "directories_pending", "directories_failed", "error_count",
            "last_checkpoint", "current_directory", "last_processed_path", "started_at", "last_resume_at", "updated_at", "completed_at",
        ]:
            print(f"{k}: {status.get(k)}")
        return 0
    finally:
        db.close()


def _write_control_command(paths: Dict[str, Path], command: str) -> int:
    db_path = paths["database"]
    if not db_path.exists():
        print("No database found. No scan to control.")
        return 1
    db = Database(db_path)
    try:
        scan = db.get_latest_scan()
        if not scan:
            print("No scan found.")
            return 1
        payload = {"command": command, "scan_id": scan["scan_id"], "requested_at": utc_now()}
        atomic_write_json(paths["control_file"], payload)
        print(f"{command.upper()} request written for scan {scan['scan_id']}.")
        print("The running scan process will stop gracefully after the current safe checkpoint boundary.")
        return 0
    finally:
        db.close()


def cmd_pause(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    return _write_control_command(paths, "pause")


def cmd_stop(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    return _write_control_command(paths, "stop")


def cmd_resume(args: argparse.Namespace) -> int:
    # Resume is the same as scan; keep command for UX.
    print("Resume uses the scan command (auto-resume). Starting scan...")
    return cmd_scan(args)


def cmd_report(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    db = ensure_db(cfg, paths)
    try:
        scan = db.get_latest_scan()
        if not scan:
            print("No scan found.")
            return 1
        summary = generate_reports(db, scan["scan_id"], paths["reports_dir"])
        print("Report generated.")
        print(f"- {paths['reports_dir'] / 'inventory_summary.json'}")
        print(f"- {paths['reports_dir'] / 'extension_statistics.json'}")
        print(f"Files: {summary['totals']['files']:,}")
        print(f"Total bytes: {human_bytes(summary['totals']['bytes'])} ({summary['totals']['bytes']:,})")
        print(f"Errors: {summary['totals']['errors']:,}")
        return 0
    finally:
        db.close()


def cmd_validate(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    db = ensure_db(cfg, paths)
    try:
        scan = db.get_latest_scan()
        if not scan:
            print("No scan found.")
            return 1
        export_path = paths["inventory_output"] if paths["inventory_output"].exists() else None
        report = validate_inventory(db, scan["scan_id"], paths["dataset_root"], export_path=export_path)
        out = paths["reports_dir"] / "validation_report.json"
        write_validation_report(report, out)
        print(f"Validation: {report['overall_status']}")
        print(f"PASS: {report['summary']['pass']}  WARN: {report['summary']['warning']}  FAIL: {report['summary']['fail']}")
        print(f"Report: {out}")
        # Show failures/warnings briefly
        for check in report["checks"]:
            if check["status"] != "PASS":
                print(f"- {check['status']}: {check['name']}")
        return 0 if report["summary"]["fail"] == 0 else 2
    finally:
        db.close()


def cmd_export(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    db = ensure_db(cfg, paths)
    try:
        scan = db.get_latest_scan()
        if not scan:
            print("No scan found.")
            return 1
        scan_id = scan["scan_id"]
        safe_mkdir(paths["reports_dir"])
        r1 = export_inventory_jsonl(db, scan_id, paths["inventory_output"])
        r2 = export_processing_queue_jsonl(db, scan_id, paths["processing_queue_output"])
        r3 = export_courses_jsonl(db, scan_id, paths["manifests_dir"] / "courses.jsonl")
        r4 = export_errors_jsonl(db, scan_id, paths["errors_output"])
        print("Export complete.")
        print(f"Inventory: {r1['output']} ({r1['records_exported']:,} records)")
        print(f"Processing queue: {r2['output']} ({r2['records_exported']:,} records)")
        print(f"Courses: {r3['output']} ({r3['records_exported']:,} records)")
        print(f"Errors: {r4['output']} ({r4['records_exported']:,} records)")
        return 0
    finally:
        db.close()


def cmd_errors(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    if not paths["database"].exists():
        print("No database found.")
        return 1
    db = ensure_db(cfg, paths)
    try:
        scan = db.get_latest_scan()
        if not scan:
            print("No scan found.")
            return 1
        rows = db.list_errors(scan["scan_id"], limit=args.limit)
        if not rows:
            print("No errors recorded.")
            return 0
        for r in rows:
            print(f"[{r['timestamp']}] {r['error_type']} | {r['relative_path'] or ''} | {r['error_message']}")
        return 0
    finally:
        db.close()


def cmd_duplicates(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    db = ensure_db(cfg, paths)
    try:
        scan = db.get_latest_scan()
        if not scan:
            print("No scan found.")
            return 1
        mode = args.mode
        if mode == "metadata":
            out = paths["manifests_dir"] / "duplicate_candidates.jsonl"
            result = export_duplicate_candidates_jsonl(db, scan["scan_id"], out, limit=args.limit)
            print("Duplicate candidates exported (metadata-only).")
            print(f"Output: {result['output']}")
            print(f"Groups: {result['groups_exported']:,}")
            print("Note: same filename+extension+size means candidates only, not confirmed identical files.")
            return 0
        elif mode == "sha256":
            # Optional future-safe utility: hash a limited set of candidate group members
            from engine.utils import sha256_file

            groups = db.duplicate_candidates_by_name_size(scan["scan_id"], limit=args.limit)
            # flatten members but cap total hashed files
            to_hash = []
            for g in groups:
                for m in g.get("members", []):
                    to_hash.append(m)
                    if len(to_hash) >= args.limit:
                        break
                if len(to_hash) >= args.limit:
                    break
            print(f"Hashing up to {len(to_hash)} files (SHA-256). This reads file contents.")
            hashed = 0
            for m in to_hash:
                p = Path(m["absolute_path"])
                if not p.exists():
                    continue
                try:
                    h = sha256_file(p)
                    print(f"{h}  {m['relative_path']}")
                    hashed += 1
                except Exception as e:
                    print(f"ERROR  {m['relative_path']}  {e}")
            print(f"Hashed files: {hashed}")
            print("Note: no automatic deletion is performed.")
            return 0
        else:
            print("Unknown mode. Use --mode metadata or --mode sha256")
            return 2
    finally:
        db.close()


def cmd_reset(args: argparse.Namespace) -> int:
    cfg = load_app_config(args)
    paths = resolve_runtime_paths(cfg)
    validate_runtime_paths(cfg, paths)
    if not args.confirm:
        print("Refusing to reset without --confirm.")
        print("This deletes scan state DB/checkpoint/manifest outputs (NOT source dataset).")
        return 2

    lock = ProcessLock(paths["lock_file"])
    if not lock.acquire():
        print("Cannot reset while another scan process is running (lock active).")
        return 3
    try:
        # remove runtime files only
        targets = [
            paths["database"],
            Path(str(paths["database"]) + "-wal"),
            Path(str(paths["database"]) + "-shm"),
            paths["checkpoint"],
            paths["inventory_output"],
            paths["processing_queue_output"],
            paths["errors_output"],
            paths["reports_dir"] / "inventory_summary.json",
            paths["reports_dir"] / "validation_report.json",
            paths["reports_dir"] / "extension_statistics.json",
            paths["manifests_dir"] / "courses.jsonl",
            paths["manifests_dir"] / "duplicate_candidates.jsonl",
            paths["control_file"],
        ]
        removed = []
        for t in targets:
            try:
                if safe_unlink(t):
                    removed.append(str(t))
            except Exception as e:
                print(f"Could not remove {t}: {e}")
        print("Reset complete. Removed:")
        for r in removed:
            print(f"- {r}")
        print("Source dataset was not touched.")
        return 0
    finally:
        lock.release()




def cmd_help(args: argparse.Namespace) -> int:
    build_parser().print_help()
    return 0
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="main.py", description="NPTEL AI Phase 1 - Dataset Inventory and Audit Engine")
    p.add_argument("--config", help="Path to settings.json (default: config/settings.json)")
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp):
        # config is accepted on parent parser; keep function for future common args
        return None

    scan = sub.add_parser("scan", help="Start a new scan or auto-resume compatible existing scan")
    add_common(scan)
    scan.add_argument("--root", help="Dataset root path (overrides config)")
    scan.add_argument("--batch-size", type=int, help="DB commit batch size")
    scan.add_argument("--checkpoint-interval", type=int, help="Checkpoint interval seconds")
    scan.add_argument("--follow-symlinks", action="store_true", help="Follow symlinks/junctions (default: false)")
    scan.set_defaults(func=cmd_scan)

    status = sub.add_parser("status", help="Show scan status")
    add_common(status)
    status.set_defaults(func=cmd_status)

    pause = sub.add_parser("pause", help="Request graceful pause for running scan")
    add_common(pause)
    pause.set_defaults(func=cmd_pause)

    resume = sub.add_parser("resume", help="Resume paused scan (alias of scan)")
    add_common(resume)
    resume.add_argument("--root", help="Dataset root path (overrides config)")
    resume.add_argument("--batch-size", type=int, help="DB commit batch size")
    resume.add_argument("--checkpoint-interval", type=int, help="Checkpoint interval seconds")
    resume.set_defaults(func=cmd_resume)

    stop = sub.add_parser("stop", help="Request graceful stop for running scan")
    add_common(stop)
    stop.set_defaults(func=cmd_stop)

    report = sub.add_parser("report", help="Generate inventory summary reports")
    add_common(report)
    report.set_defaults(func=cmd_report)

    validate = sub.add_parser("validate", help="Validate inventory and exports")
    add_common(validate)
    validate.set_defaults(func=cmd_validate)

    export = sub.add_parser("export", help="Export inventory/queue/courses/errors to JSONL")
    add_common(export)
    export.set_defaults(func=cmd_export)

    errors = sub.add_parser("errors", help="Show recent scan errors")
    add_common(errors)
    errors.add_argument("--limit", type=int, default=50, help="Max errors to show")
    errors.set_defaults(func=cmd_errors)

    reset = sub.add_parser("reset", help="Reset scan state (requires --confirm). Does NOT delete source dataset.")
    add_common(reset)
    reset.add_argument("--confirm", action="store_true", help="Confirm reset")
    reset.set_defaults(func=cmd_reset)

    duplicates = sub.add_parser("duplicates", help="Find duplicate candidates (metadata) or optional limited hashing")
    add_common(duplicates)
    duplicates.add_argument("--mode", choices=["metadata", "sha256"], default="metadata")
    duplicates.add_argument("--limit", type=int, default=5000, help="Max groups/files to process")
    duplicates.set_defaults(func=cmd_duplicates)

    help_cmd = sub.add_parser("help", help="Show this help message")
    help_cmd.set_defaults(func=cmd_help)

    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as e:
        print(f"Configuration error: {e}")
        return 2
    except PathSafetyError as e:
        print(f"Safety error: {e}")
        return 2
    except KeyboardInterrupt:
        print("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
