from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from .safety import validate_database_path
from .utils import ensure_parent, utc_now

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS scans (
    scan_id TEXT PRIMARY KEY,
    dataset_root TEXT NOT NULL,
    configuration_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS directories (
    directory_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    status TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    last_processed_at TEXT,
    error_message TEXT,
    UNIQUE(scan_id, relative_path),
    FOREIGN KEY(scan_id) REFERENCES scans(scan_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS inventory (
    file_id TEXT NOT NULL,
    scan_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    absolute_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    extension TEXT NOT NULL,
    category TEXT NOT NULL,
    size_bytes INTEGER,
    modified_at TEXT,
    created_at TEXT,
    course_id_candidate TEXT,
    course_title_candidate TEXT,
    lecture_number_candidate INTEGER,
    metadata_status TEXT NOT NULL,
    processing_status TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    PRIMARY KEY(scan_id, relative_path),
    FOREIGN KEY(scan_id) REFERENCES scans(scan_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS scan_errors (
    error_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    relative_path TEXT,
    error_type TEXT NOT NULL,
    error_message TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    FOREIGN KEY(scan_id) REFERENCES scans(scan_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS checkpoint (
    scan_id TEXT PRIMARY KEY,
    current_directory TEXT,
    last_processed_path TEXT,
    directories_completed INTEGER NOT NULL DEFAULT 0,
    directories_pending INTEGER NOT NULL DEFAULT 0,
    files_discovered INTEGER NOT NULL DEFAULT 0,
    files_recorded INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(scan_id) REFERENCES scans(scan_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_inventory_rel ON inventory(scan_id, relative_path);
CREATE INDEX IF NOT EXISTS idx_inventory_ext ON inventory(extension);
CREATE INDEX IF NOT EXISTS idx_inventory_category ON inventory(category);
CREATE INDEX IF NOT EXISTS idx_inventory_course ON inventory(course_id_candidate);
CREATE INDEX IF NOT EXISTS idx_inventory_lecture ON inventory(lecture_number_candidate);
CREATE INDEX IF NOT EXISTS idx_dirs_status ON directories(scan_id, status);
CREATE INDEX IF NOT EXISTS idx_errors_scan_time ON scan_errors(scan_id, timestamp);
"""


class Database:
    def __init__(self, db_path: Path):
        self.db_path = validate_database_path(db_path)
        ensure_parent(self.db_path)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self._configure()

    def _configure(self) -> None:
        cur = self.conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.execute("PRAGMA busy_timeout=5000;")
        cur.close()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Cursor]:
        cur = self.conn.cursor()
        try:
            cur.execute("BEGIN IMMEDIATE;")
            yield cur
            cur.execute("COMMIT;")
        except Exception:
            try:
                cur.execute("ROLLBACK;")
            except Exception:
                pass
            raise
        finally:
            cur.close()

    def init_schema(self) -> None:
        # executescript issues implicit COMMIT; run outside explicit transaction.
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit() if self.conn.in_transaction else None

    # --- scans ---
    def create_scan(self, scan_id: str, dataset_root: str, config_hash: str, status: str = "RUNNING") -> None:
        now = utc_now()
        with self.transaction() as cur:
            cur.execute(
                """
                INSERT INTO scans(scan_id, dataset_root, configuration_hash, status, started_at, updated_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (scan_id, dataset_root, config_hash, status, now, now),
            )
            cur.execute(
                """
                INSERT OR REPLACE INTO checkpoint(scan_id, current_directory, last_processed_path,
                    directories_completed, directories_pending, files_discovered, files_recorded, error_count, updated_at)
                VALUES (?, NULL, NULL, 0, 0, 0, 0, 0, ?)
                """,
                (scan_id, now),
            )

    def get_scan(self, scan_id: str) -> Optional[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM scans WHERE scan_id = ?", (scan_id,))
        row = cur.fetchone()
        cur.close()
        return row

    def get_latest_scan(self) -> Optional[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM scans ORDER BY started_at DESC LIMIT 1")
        row = cur.fetchone()
        cur.close()
        return row

    def update_scan_status(self, scan_id: str, status: str, completed: bool = False) -> None:
        now = utc_now()
        with self.transaction() as cur:
            cur.execute(
                "UPDATE scans SET status=?, updated_at=?, completed_at=? WHERE scan_id=?",
                (status, now, now if completed else None, scan_id),
            )

    def touch_scan(self, scan_id: str) -> None:
        with self.transaction() as cur:
            cur.execute("UPDATE scans SET updated_at=? WHERE scan_id=?", (utc_now(), scan_id))

    # --- checkpoint ---
    def get_checkpoint(self, scan_id: str) -> Optional[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM checkpoint WHERE scan_id=?", (scan_id,))
        row = cur.fetchone()
        cur.close()
        return row

    def save_checkpoint(self, scan_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utc_now()
        cols = ", ".join([f"{k}=?" for k in fields.keys()])
        vals = list(fields.values()) + [scan_id]
        with self.transaction() as cur:
            cur.execute(f"UPDATE checkpoint SET {cols} WHERE scan_id=?", vals)
            cur.execute("UPDATE scans SET updated_at=? WHERE scan_id=?", (fields["updated_at"], scan_id))

    # --- directories ---
    def upsert_directory(self, scan_id: str, relative_path: str, status: str) -> None:
        now = utc_now()
        with self.transaction() as cur:
            cur.execute(
                """
                INSERT INTO directories(scan_id, relative_path, status, discovered_at, last_processed_at, error_message)
                VALUES (?, ?, ?, ?, ?, NULL)
                ON CONFLICT(scan_id, relative_path) DO UPDATE SET
                    status=excluded.status,
                    last_processed_at=CASE WHEN excluded.status IN ('completed','failed') THEN excluded.discovered_at ELSE directories.last_processed_at END
                """,
                (scan_id, relative_path, status, now, now),
            )

    def mark_directory_status(self, scan_id: str, relative_path: str, status: str, error_message: Optional[str] = None) -> None:
        now = utc_now()
        with self.transaction() as cur:
            cur.execute(
                """
                INSERT INTO directories(scan_id, relative_path, status, discovered_at, last_processed_at, error_message)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scan_id, relative_path) DO UPDATE SET
                    status=excluded.status,
                    last_processed_at=?,
                    error_message=?
                """,
                (scan_id, relative_path, status, now, now, error_message, now, error_message),
            )

    def get_directory(self, scan_id: str, relative_path: str) -> Optional[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM directories WHERE scan_id=? AND relative_path=?", (scan_id, relative_path))
        row = cur.fetchone()
        cur.close()
        return row

    def count_directories(self, scan_id: str) -> Dict[str, int]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT status, COUNT(*) as c FROM directories WHERE scan_id=? GROUP BY status",
            (scan_id,),
        )
        out = {row["status"]: int(row["c"]) for row in cur.fetchall()}
        cur.close()
        return out

    def list_directories_by_status(self, scan_id: str, status: str) -> List[str]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT relative_path FROM directories WHERE scan_id=? AND status=? ORDER BY relative_path",
            (scan_id, status),
        )
        rows = [r["relative_path"] for r in cur.fetchall()]
        cur.close()
        return rows

    def reset_in_progress_directories(self, scan_id: str) -> int:
        # On resume, in_progress dirs must be revisited (idempotent file inserts protect us).
        with self.transaction() as cur:
            cur.execute(
                "UPDATE directories SET status='pending', last_processed_at=? WHERE scan_id=? AND status='in_progress'",
                (utc_now(), scan_id),
            )
            return cur.rowcount if cur.rowcount is not None else 0

    # --- inventory ---
    def insert_inventory_batch(self, scan_id: str, rows: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
        """Insert rows; returns (inserted, ignored_duplicates)."""
        if not rows:
            return (0, 0)
        now = utc_now()
        inserted = 0
        ignored = 0
        with self.transaction() as cur:
            for r in rows:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO inventory(
                        file_id, scan_id, relative_path, absolute_path, filename, extension, category,
                        size_bytes, modified_at, created_at, course_id_candidate, course_title_candidate,
                        lecture_number_candidate, metadata_status, processing_status, discovered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["file_id"],
                        scan_id,
                        r["relative_path"],
                        r["absolute_path"],
                        r["filename"],
                        r["extension"],
                        r["category"],
                        r.get("size_bytes"),
                        r.get("modified_at"),
                        r.get("created_at"),
                        r.get("course_id_candidate"),
                        r.get("course_title_candidate"),
                        r.get("lecture_number_candidate"),
                        r.get("metadata_status", "none"),
                        r.get("processing_status", "pending"),
                        r.get("discovered_at", now),
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    ignored += 1
        return inserted, ignored

    def has_inventory_path(self, scan_id: str, relative_path: str) -> bool:
        cur = self.conn.cursor()
        cur.execute("SELECT 1 FROM inventory WHERE scan_id=? AND relative_path=? LIMIT 1", (scan_id, relative_path))
        row = cur.fetchone()
        cur.close()
        return row is not None

    def count_inventory(self, scan_id: str) -> int:
        cur = self.conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=?", (scan_id,))
        n = int(cur.fetchone()["c"])
        cur.close()
        return n

    def inventory_totals(self, scan_id: str) -> Dict[str, Any]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS count, COALESCE(SUM(size_bytes),0) AS total_bytes FROM inventory WHERE scan_id=?",
            (scan_id,),
        )
        row = cur.fetchone()
        cur.close()
        return {"count": int(row["count"]), "total_bytes": int(row["total_bytes"])}

    def iter_inventory(self, scan_id: str, batch_size: int = 1000) -> Iterator[sqlite3.Row]:
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT file_id, relative_path, absolute_path, filename, extension, category, size_bytes,
                   modified_at, created_at, course_id_candidate, course_title_candidate,
                   lecture_number_candidate, metadata_status, processing_status, discovered_at
            FROM inventory WHERE scan_id=? ORDER BY relative_path
            """,
            (scan_id,),
        )
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for row in rows:
                yield row
        cur.close()

    def extension_stats(self, scan_id: str) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT extension, category, COUNT(*) AS file_count, COALESCE(SUM(size_bytes),0) AS total_bytes
            FROM inventory WHERE scan_id=?
            GROUP BY extension, category
            ORDER BY file_count DESC, extension ASC
            """,
            (scan_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    def category_stats(self, scan_id: str) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT category, COUNT(*) AS file_count, COALESCE(SUM(size_bytes),0) AS total_bytes
            FROM inventory WHERE scan_id=?
            GROUP BY category ORDER BY file_count DESC
            """,
            (scan_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    def course_stats(self, scan_id: str) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT
                COALESCE(course_id_candidate, '') AS course_id_candidate,
                COALESCE(course_title_candidate, '') AS course_title_candidate,
                COUNT(*) AS file_count,
                COALESCE(SUM(size_bytes),0) AS total_bytes
            FROM inventory WHERE scan_id=?
            GROUP BY COALESCE(course_id_candidate,''), COALESCE(course_title_candidate,'')
            ORDER BY file_count DESC
            """,
            (scan_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    def missing_course_count(self, scan_id: str) -> int:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND (course_id_candidate IS NULL OR course_id_candidate='')",
            (scan_id,),
        )
        n = int(cur.fetchone()["c"])
        cur.close()
        return n

    def unknown_extension_count(self, scan_id: str) -> int:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND (category='other' OR extension='')",
            (scan_id,),
        )
        n = int(cur.fetchone()["c"])
        cur.close()
        return n

    # --- errors ---
    def log_error(self, scan_id: str, relative_path: Optional[str], error_type: str, error_message: str) -> None:
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO scan_errors(scan_id, relative_path, error_type, error_message, timestamp) VALUES (?,?,?,?,?)",
                (scan_id, relative_path, error_type, str(error_message)[:4000], utc_now()),
            )
            cur.execute(
                "UPDATE checkpoint SET error_count = error_count + 1, updated_at=? WHERE scan_id=?",
                (utc_now(), scan_id),
            )

    def list_errors(self, scan_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT error_id, relative_path, error_type, error_message, timestamp
            FROM scan_errors WHERE scan_id=? ORDER BY error_id DESC LIMIT ?
            """,
            (scan_id, limit),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # --- duplicates candidates (metadata) ---
    def duplicate_candidates_by_name_size(self, scan_id: str, limit: int = 5000) -> List[Dict[str, Any]]:
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT filename, extension, size_bytes, COUNT(*) AS count
            FROM inventory
            WHERE scan_id=?
            GROUP BY filename, extension, size_bytes
            HAVING COUNT(*) > 1
            ORDER BY count DESC, size_bytes DESC
            LIMIT ?
            """,
            (scan_id, limit),
        )
        groups = [dict(r) for r in cur.fetchall()]
        out: List[Dict[str, Any]] = []
        for g in groups:
            cur.execute(
                """
                SELECT relative_path, absolute_path, file_id
                FROM inventory
                WHERE scan_id=? AND filename=? AND extension=? AND ((size_bytes IS NULL AND ? IS NULL) OR size_bytes=?)
                ORDER BY relative_path
                """,
                (scan_id, g["filename"], g["extension"], g["size_bytes"], g["size_bytes"]),
            )
            members = [dict(r) for r in cur.fetchall()]
            out.append({**g, "members": members, "candidate_reason": "same_filename_extension_size"})
        cur.close()
        return out

    def duplicate_candidates_by_relpath(self, scan_id: str) -> List[Dict[str, Any]]:
        # Should be impossible due to PK, but report as sanity check.
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT relative_path, COUNT(*) AS count FROM inventory WHERE scan_id=? GROUP BY relative_path HAVING COUNT(*) > 1
            """,
            (scan_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
        cur.close()
        return rows

    # --- validation helpers ---
    def integrity_issues(self, scan_id: str) -> Dict[str, Any]:
        cur = self.conn.cursor()
        issues: Dict[str, Any] = {}

        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND (file_id IS NULL OR file_id='')", (scan_id,))
        issues["missing_file_id"] = int(cur.fetchone()["c"])

        cur.execute(
            "SELECT COUNT(*) AS c FROM (SELECT file_id FROM inventory WHERE scan_id=? GROUP BY file_id HAVING COUNT(*)>1)",
            (scan_id,),
        )
        issues["duplicate_file_id"] = int(cur.fetchone()["c"])

        cur.execute(
            "SELECT COUNT(*) AS c FROM (SELECT relative_path FROM inventory WHERE scan_id=? GROUP BY relative_path HAVING COUNT(*)>1)",
            (scan_id,),
        )
        issues["duplicate_relative_path"] = int(cur.fetchone()["c"])

        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND (category IS NULL OR category='')", (scan_id,))
        issues["missing_category"] = int(cur.fetchone()["c"])

        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND extension != lower(extension)", (scan_id,))
        issues["non_normalized_extension"] = int(cur.fetchone()["c"])

        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND size_bytes < 0", (scan_id,))
        issues["negative_size"] = int(cur.fetchone()["c"])

        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=? AND metadata_status='confirmed'", (scan_id,))
        issues["falsely_confirmed_metadata"] = int(cur.fetchone()["c"])

        cur.close()
        return issues

    def directory_state_issues(self, scan_id: str) -> Dict[str, Any]:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT status, COUNT(*) AS c FROM directories WHERE scan_id=? GROUP BY status",
            (scan_id,),
        )
        by_status = {r["status"]: int(r["c"]) for r in cur.fetchall()}
        cur.execute(
            "SELECT COUNT(*) AS c FROM directories WHERE scan_id=? AND status NOT IN ('pending','in_progress','completed','failed')",
            (scan_id,),
        )
        invalid = int(cur.fetchone()["c"])
        cur.close()
        return {"by_status": by_status, "invalid_status_count": invalid}

    def get_scan_counts(self, scan_id: str) -> Dict[str, int]:
        cur = self.conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM inventory WHERE scan_id=?", (scan_id,))
        inv = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM directories WHERE scan_id=? AND status='completed'", (scan_id,))
        dirs_done = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM directories WHERE scan_id=? AND status='pending'", (scan_id,))
        dirs_pending = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM directories WHERE scan_id=? AND status='failed'", (scan_id,))
        dirs_failed = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM scan_errors WHERE scan_id=?", (scan_id,))
        errs = int(cur.fetchone()["c"])
        cur.close()
        return {
            "inventory": inv,
            "dirs_completed": dirs_done,
            "dirs_pending": dirs_pending,
            "dirs_failed": dirs_failed,
            "errors": errs,
        }
