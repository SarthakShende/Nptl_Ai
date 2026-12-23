<<<<<<< HEAD
# NPTEL pipeline

| Stage | Where | Tool |
|---|---|---|
| extract | local PC | ffmpeg |
| transcribe | V100 | faster-whisper large-v3-turbo |
| index | V100 server | PyMuPDF, BGE-M3, FAISS |
| generate / ask | V100 server | Ollama |

## Setup
Local PC: Python 3.10+ and ffmpeg on PATH.

Server (Ollama must be installed; ffmpeg is not needed):

    python -m venv .venv && source .venv/bin/activate
    pip install torch --index-url https://download.pytorch.org/whl/cu126
    pip install -r requirements.txt
    ollama pull qwen3:8b

Model downloads need internet on the server. If it has none, ask IT how to bring them in.
Once everything works: pip freeze > requirements.lock

## Run (Computer Networks)
Local PC:

    python pipeline.py extract cn "G:\NPTEL_Contents\106\106105183"

Copy this folder's work/cn to the same place beside pipeline.py on the server, then:

    python pipeline.py transcribe cn
    python pipeline.py index cn
    python pipeline.py generate cn
    python pipeline.py ask cn "Make a 20 mark question paper on TCP congestion control"

## Pause and resume
From a second terminal in the same folder:

    python pipeline.py pause
    python pipeline.py resume
    python pipeline.py status cn

Pause takes effect after the current file (in index, only before embedding starts).
After Ctrl+C, a crash or a reboot, run the same stage command again. Finished files are skipped.
Failed files are listed in work/<course>/pipeline.log and retried on the next run.
If a source file changes, delete its outputs so they are made again.
=======
# NPTEL AI — Phase 1: Dataset Inventory and Audit Engine

Phase 1 is a **CLI-only**, resumable inventory/audit engine for a large NPTEL dataset (~12.64 TB, hundreds of thousands of files). It scans the dataset, stores metadata in SQLite, supports pause/resume after interruption, and exports JSONL manifests/reports for later phases.

This phase **does not** transcribe, embed, train, or run RAG. It also **never modifies or deletes source NPTEL files**.

## What Phase 1 Does

- Recursively scans a configurable dataset root
- Records file metadata (path, size, timestamps, extension, category)
- Extracts *candidate* course/lecture metadata (never confirmed)
- Persists progress in SQLite (WAL mode) with checkpoints
- Resumes after Ctrl+C, stop/pause request, or crash/power loss
- Exports JSONL manifests and JSON reports
- Validates inventory consistency and export integrity

## Architecture

- `main.py` — CLI entrypoint (`scan`, `status`, `pause`, `resume`, `stop`, `report`, `validate`, `export`, `errors`, `duplicates`, `reset`, `help`)
- `engine/scanner.py` — streaming recursive scanner (`os.scandir`), batch commits, graceful stop
- `engine/database.py` — SQLite schema, transactions, WAL mode, queries
- `engine/checkpoint.py` — JSON checkpoint state (`state/scan_state.json`)
- `engine/classifier.py` — configurable extension-to-category mapping
- `engine/metadata.py` — heuristic candidate extraction (course ID/title, lecture number)
- `engine/exporter.py` — streaming JSONL exports (atomic temp-file replace)
- `engine/validator.py` — integrity checks + validation report
- `engine/reporter.py` — summary/extension reports
- `engine/locking.py` — process lock to prevent concurrent scans
- `engine/config.py` / `engine/utils.py` — config loading/validation/helpers

### SQLite vs JSONL (important)
- **SQLite (`state/inventory.sqlite`)** is the authoritative checkpointed datastore used during scanning/resume/validation.
- **JSONL exports (`data/manifests/*.jsonl`)** are derived snapshots for downstream processing; they can be regenerated at any time from SQLite.
- If a scan is interrupted, SQLite retains committed progress; export files may be incomplete only if interrupted mid-export (exports are atomic, so previous complete export remains intact).

## Requirements

- Python 3.11+ (standard library only for runtime)
- Optional for development/tests: `pytest`

Install test dependency (optional):
```cmd
python -m pip install -r requirements.txt
```

## Configuration

Edit `config/settings.json` (or copy from `config/settings.example.json`).

Key fields:
- `dataset_root` (can be overridden by `--root`)
- `database_path`
- `checkpoint_path`
- `inventory_output`, `processing_queue_output`, `errors_output`
- `batch_size` (commit every N files; default 500)
- `checkpoint_interval_seconds`
- `follow_symlinks` (default false)
- `file_categories` (extension mapping)

The scanner validates config before starting. It refuses to mix an existing scan with an incompatible dataset root/config fingerprint.

## Windows CMD Commands

Start scan (or auto-resume compatible scan):
```cmd
python main.py scan --root "F:\NPTEL_Contents"
```

Check status:
```cmd
python main.py status
```

Request graceful pause (from another terminal):
```cmd
python main.py pause
```

Resume (alias; auto-resume also works via `scan`):
```cmd
python main.py resume --root "F:\NPTEL_Contents"
```

Graceful stop request:
```cmd
python main.py stop
```

Export JSONL manifests:
```cmd
python main.py export
```

Generate reports:
```cmd
python main.py report
```

Validate inventory:
```cmd
python main.py validate
```

Show recent errors:
```cmd
python main.py errors --limit 50
```

Duplicate candidates (metadata-only):
```cmd
python main.py duplicates --mode metadata --limit 5000
```

Optional limited SHA-256 hashing (reads file contents; not automatic):
```cmd
python main.py duplicates --mode sha256 --limit 1000
```

Reset scan state (keeps source dataset; requires confirmation):
```cmd
python main.py reset --confirm
```

## PowerShell Commands

Use the same commands (PowerShell runs `python` the same way):
```powershell
python main.py scan --root "F:\NPTEL_Contents"
python main.py status
python main.py pause
python main.py resume --root "F:\NPTEL_Contents"
python main.py export
python main.py validate
python main.py report
python main.py errors --limit 50
```

## Local Web Dashboard (Phase 1 Extension)

The dashboard is a local-only FastAPI app that monitors/controls the same scanner, SQLite DB, checkpoint, and lock as the CLI.

Install dependencies:
```cmd
python -m pip install -r requirements.txt
```

Run dashboard:
```cmd
python dashboard.py
```

Open in browser:
```text
http://127.0.0.1:8000
```

Notes:
- The dashboard binds to `127.0.0.1` only (local machine).
- Opening the dashboard does **not** auto-start scanning. Click **START SCAN**.
- Start/Pause/Resume/Stop use the same existing scanner worker and control file.
- CLI and dashboard stay synchronized because both use the same SQLite DB + lock + checkpoint files.

## Pause / Resume / Crash Recovery

### Graceful pause (Ctrl+C)
- Press `Ctrl+C` in the scan terminal (or run `python main.py pause` in another terminal)
- The scanner stops discovering new entries, commits completed records, saves checkpoint, marks scan `PAUSED`, and exits cleanly
- Resume by running the same `scan` command again

### Unexpected shutdown / kill / power loss
- SQLite runs in WAL mode with safe transaction boundaries
- On restart, run the same `scan` command
- The engine resets any `in_progress` directories to `pending`, revisits them safely, and skips already-indexed file paths (idempotent inserts + unique constraints)

### Idempotency / no duplicates
- Inventory uniqueness is enforced by `(scan_id, relative_path)` primary key
- File records are inserted with `INSERT OR IGNORE`
- Resume never duplicates committed inventory rows

## Outputs

Runtime state (not source data):
- `state/inventory.sqlite` (authoritative DB)
- `state/scan_state.json` (checkpoint snapshot)
- `state/scan.lock` / `state/control.json` (runtime control files)

Exports/reports:
- `data/manifests/inventory.jsonl`
- `data/manifests/processing_queue.jsonl` (video/audio only)
- `data/manifests/courses.jsonl`
- `data/manifests/errors.jsonl`
- `data/manifests/duplicate_candidates.jsonl` (when requested)
- `data/reports/inventory_summary.json`
- `data/reports/extension_statistics.json`
- `data/reports/validation_report.json`

Logs:
- `logs/application.log`
- `logs/scan.log`

## Notes / Safety

- The scanner reads filesystem metadata only (no file content reads for videos/PDFs during inventory scan)
- Symlinks/junctions are skipped by default
- Per-file/per-directory errors are logged and the scan continues
- Source dataset is never modified, moved, or deleted
- `reset --confirm` removes only local scan state/exports/reports (not source data)

## Known Limitations (Phase 1)

- ETA is shown as `unknown` (accurate ETA requires a pre-count or stable size estimate on a 12TB tree)
- Duplicate detection is metadata-based by default (name+extension+size candidates only); SHA-256 mode is optional and limited
- Course/lecture metadata is heuristic and marked as `candidate`
- `pause`/`stop` commands use a control file; the running scan checks it periodically and stops at a safe checkpoint boundary
- On some Windows filesystems, creation time semantics may vary; missing timestamps are stored as `null`
>>>>>>> 338c744862fc09a4eeac65b217d5a04521ee1c6c

ai pipeline