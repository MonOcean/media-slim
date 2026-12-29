"""SQLite persistence for Python MediaSlim.

Connections are thread-local.  SQLite WAL + busy_timeout allow a read-only web UI and
the conversion workers to share ``jobs.db`` safely.  Only the worker mutates jobs.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any, Iterable

SCHEMA_VERSION = "python-1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    root_path TEXT NOT NULL,
    mode TEXT NOT NULL,
    cleanup TEXT NOT NULL,
    preset TEXT NOT NULL,
    baseline INTEGER NOT NULL,
    video_encoder TEXT NOT NULL DEFAULT 'software',
    adaptive INTEGER NOT NULL,
    extract INTEGER NOT NULL,
    concurrency INTEGER NOT NULL,
    min_saving_ratio REAL NOT NULL DEFAULT 0.10,
    x265_preset TEXT,
    allow_metadata_loss INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    pause_requested INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    preflight_json TEXT,
    error_message TEXT,
    report_dir TEXT
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    original_path TEXT NOT NULL,
    final_output_path TEXT NOT NULL,
    backup_path TEXT,
    cleanup_target_path TEXT NOT NULL,
    kind TEXT NOT NULL,
    source_size INTEGER NOT NULL,
    source_mtime_ns INTEGER NOT NULL,
    source_digest TEXT,
    source_tier TEXT,
    source_quality_json TEXT,
    effective_params_json TEXT,
    state TEXT NOT NULL,
    output_size INTEGER,
    output_digest TEXT,
    error_code TEXT,
    error_message TEXT,
    released_bytes INTEGER NOT NULL DEFAULT 0,
    trash_path TEXT,
    extra_json TEXT,
    encode_progress REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_items_job_state ON items(job_id, state);
CREATE INDEX IF NOT EXISTS ix_items_job_path ON items(job_id, original_path);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    exit_code INTEGER,
    encoder TEXT NOT NULL,
    actual_args_json TEXT NOT NULL,
    stderr_tail TEXT,
    actual_quality INTEGER,
    output_size INTEGER
);
CREATE TABLE IF NOT EXISTS journal (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    op TEXT NOT NULL,
    state TEXT NOT NULL,
    expected_source_size INTEGER NOT NULL,
    expected_source_mtime_ns INTEGER NOT NULL,
    expected_output_size INTEGER,
    expected_output_digest TEXT,
    payload_json TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_journal_state ON journal(state);
CREATE TABLE IF NOT EXISTS metadata_checks (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    required_fields_json TEXT NOT NULL DEFAULT '[]',
    missing_fields_json TEXT NOT NULL DEFAULT '[]',
    changed_fields_json TEXT NOT NULL DEFAULT '[]',
    ignored_fields_json TEXT NOT NULL DEFAULT '[]',
    passed INTEGER NOT NULL,
    source_digest TEXT,
    output_digest TEXT,
    checked_at TEXT NOT NULL
);
INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','python-1');
INSERT OR IGNORE INTO meta(key,value) VALUES('app_id','mediaslim');
"""

JOBS_COLUMNS = {
    "root_path", "mode", "cleanup", "preset", "baseline", "video_encoder", "adaptive",
    "extract", "concurrency", "min_saving_ratio", "x265_preset", "allow_metadata_loss",
    "status", "created_at", "started_at",
    "finished_at", "pause_requested", "cancel_requested", "preflight_json",
    "error_message", "report_dir",
}
ITEM_COLUMNS = {
    "relative_path", "original_path", "final_output_path", "backup_path",
    "cleanup_target_path", "kind", "source_size", "source_mtime_ns", "source_digest",
    "source_tier", "source_quality_json", "effective_params_json", "state", "output_size",
    "output_digest", "error_code", "error_message", "released_bytes", "trash_path",
    "extra_json", "encode_progress", "updated_at",
}


def utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _rows(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


class JobStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()
        self._conn().executescript(SCHEMA)
        self._migrate()
        self._conn().execute("PRAGMA journal_mode=WAL")
        self._conn().commit()

    def _migrate(self) -> None:
        conn = self._conn()
        additions = (
            ("jobs", "allow_metadata_loss",
             "ALTER TABLE jobs ADD COLUMN allow_metadata_loss INTEGER NOT NULL DEFAULT 0"),
            ("metadata_checks", "ignored_fields_json",
             "ALTER TABLE metadata_checks ADD COLUMN ignored_fields_json TEXT NOT NULL DEFAULT '[]'"),
            ("items", "trash_path",
             "ALTER TABLE items ADD COLUMN trash_path TEXT"),
            ("items", "encode_progress",
             "ALTER TABLE items ADD COLUMN encode_progress REAL NOT NULL DEFAULT 0"),
            ("jobs", "min_saving_ratio",
             "ALTER TABLE jobs ADD COLUMN min_saving_ratio REAL NOT NULL DEFAULT 0.10"),
            ("jobs", "x265_preset",
             "ALTER TABLE jobs ADD COLUMN x265_preset TEXT"),
            ("jobs", "video_encoder",
             "ALTER TABLE jobs ADD COLUMN video_encoder TEXT NOT NULL DEFAULT 'software'"),
        )
        for table, column, sql in additions:
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in cols:
                conn.execute(sql)
                if table == "jobs" and column == "x265_preset":
                    # Existing jobs keep the preset mapping they were created under.
                    conn.execute(
                        "UPDATE jobs SET x265_preset = CASE "
                        "WHEN lower(preset)='lossless' THEN 'slow' ELSE 'medium' END"
                    )
        conn.commit()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA journal_mode=WAL")
            self._local.conn = conn
        return conn

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        conn = self._conn()
        with conn:
            return conn.execute(sql, params)

    def get_meta(self, key: str) -> str | None:
        r = self._conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def create_job(self, root_path: str, mode: str, cleanup: str, preset: str, baseline: int,
                   adaptive: bool, extract: bool, concurrency: int, preflight_json: str | None = None,
                   status: str = "DRAFT", allow_metadata_loss: bool = False,
                   min_saving_ratio: float = 0.10, x265_preset: str | None = None,
                   video_encoder: str = "software") -> dict:
        job_id = time.strftime("%Y%m%d-%H%M%S-", time.gmtime()) + f"{time.time_ns() % 1_000_000_000:09d}"
        now = utcnow()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO jobs(id,root_path,mode,cleanup,preset,baseline,video_encoder,"
                "adaptive,extract,concurrency,min_saving_ratio,x265_preset,allow_metadata_loss,"
                "status,created_at,preflight_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, root_path, mode, cleanup, preset, baseline, video_encoder,
                 int(adaptive), int(extract), int(concurrency), float(min_saving_ratio),
                 x265_preset, int(bool(allow_metadata_loss)), status, now, preflight_json),
            )
        return self.get_job(job_id) or {}

    def get_job(self, job_id: str) -> dict | None:
        r = self._conn().execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(r) if r else None

    def list_jobs(self, limit: int = 100) -> list[dict]:
        return _rows(self._conn().execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall())

    def update_job(self, job_id: str, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in JOBS_COLUMNS}
        if not fields:
            return
        if "adaptive" in fields: fields["adaptive"] = int(bool(fields["adaptive"]))
        if "extract" in fields: fields["extract"] = int(bool(fields["extract"]))
        if "allow_metadata_loss" in fields: fields["allow_metadata_loss"] = int(bool(fields["allow_metadata_loss"]))
        if "min_saving_ratio" in fields: fields["min_saving_ratio"] = float(fields["min_saving_ratio"])
        if "pause_requested" in fields: fields["pause_requested"] = int(bool(fields["pause_requested"]))
        if "cancel_requested" in fields: fields["cancel_requested"] = int(bool(fields["cancel_requested"]))
        q = "UPDATE jobs SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=?"
        with self._conn() as conn:
            conn.execute(q, [*fields.values(), job_id])

    def set_pause(self, job_id: str, value: bool) -> None:
        self.update_job(job_id, pause_requested=value)

    def set_cancel(self, job_id: str, value: bool) -> None:
        self.update_job(job_id, cancel_requested=value)

    def add_items(self, job_id: str, items: Iterable[dict]) -> int:
        now = utcnow()
        added = 0
        with self._conn() as conn:
            for it in items:
                conn.execute(
                    "INSERT INTO items(job_id,relative_path,original_path,final_output_path,backup_path,"
                    "cleanup_target_path,kind,source_size,source_mtime_ns,state,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (job_id, it["relative_path"], it["original_path"], it["final_output_path"],
                     it.get("backup_path"), it["cleanup_target_path"], it["kind"],
                     int(it["source_size"]), int(it["source_mtime_ns"]), it.get("state", "QUEUED"), now),
                )
                added += 1
        return added

    def get_items(self, job_id: str) -> list[dict]:
        return _rows(self._conn().execute(
            "SELECT * FROM items WHERE job_id=? ORDER BY relative_path COLLATE NOCASE, id", (job_id,)
        ).fetchall())

    def get_recent_items(self, job_id: str, limit: int = 200) -> list[dict]:
        return _rows(self._conn().execute(
            "SELECT * FROM items WHERE job_id=? ORDER BY updated_at DESC, id DESC LIMIT ?",
            (job_id, int(limit)),
        ).fetchall())

    def get_failed_items(self, job_id: str, limit: int = 100) -> list[dict]:
        return _rows(self._conn().execute(
            "SELECT * FROM items WHERE job_id=? AND state IN ('FAILED','CLEANUP_FAILED') "
            "ORDER BY relative_path COLLATE NOCASE, id LIMIT ?",
            (job_id, int(limit)),
        ).fetchall())

    def get_item(self, item_id: int) -> dict | None:
        r = self._conn().execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return dict(r) if r else None

    def update_item(self, item_id: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in ITEM_COLUMNS or k == "updated_at"}
        if "encode_progress" in fields:
            fields["encode_progress"] = max(0.0, min(100.0, float(fields["encode_progress"])))
        fields.setdefault("updated_at", utcnow())
        q = "UPDATE items SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=?"
        with self._conn() as conn:
            conn.execute(q, [*fields.values(), item_id])

    def encoding_progress_total(self, job_id: str) -> float:
        row = self._conn().execute(
            "SELECT COALESCE(SUM(encode_progress), 0) AS total FROM items "
            "WHERE job_id=? AND state='ENCODING'", (job_id,)
        ).fetchone()
        return float(row["total"]) if row else 0.0

    def counts(self, job_id: str) -> dict:
        rows = self._conn().execute(
            "SELECT state, COUNT(*) AS n, COALESCE(SUM(released_bytes),0) AS rb FROM items "
            "WHERE job_id=? GROUP BY state", (job_id,)
        ).fetchall()
        by = {r["state"]: r["n"] for r in rows}
        released = sum(int(r["rb"]) for r in rows)
        trashed_row = self._conn().execute(
            "SELECT COALESCE(SUM(source_size),0) AS tb FROM items "
            "WHERE job_id=? AND state='CLEANED' AND trash_path IS NOT NULL", (job_id,)
        ).fetchone()
        trashed = int(trashed_row["tb"]) if trashed_row else 0
        converted_states = {"COMMITTED", "CLEANUP_PENDING", "CLEANING", "CLEANED", "CLEANUP_FAILED"}
        return {
            "converted": sum(by.get(s, 0) for s in converted_states),
            "cleaned": by.get("CLEANED", 0),
            "failed": by.get("FAILED", 0),
            "skipped": by.get("SKIPPED", 0),
            "cancelled": by.get("CANCELLED", 0),
            "cleanup_failed": by.get("CLEANUP_FAILED", 0),
            "pending_cleanup": by.get("CLEANUP_PENDING", 0) + by.get("CLEANING", 0),
            "released_bytes": released,
            "trashed_bytes": trashed,
            "total": sum(by.values()),
            "by_state": by,
        }

    def add_attempt(self, item_id: int, encoder: str, actual_args_json: str,
                    exit_code: int | None, stderr_tail: str | None, actual_quality: int | None,
                    output_size: int | None, started_at: str | None = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO attempts(item_id,started_at,finished_at,exit_code,encoder,actual_args_json,"
                "stderr_tail,actual_quality,output_size) VALUES(?,?,?,?,?,?,?,?,?)",
                (item_id, started_at or utcnow(), utcnow(), exit_code, encoder, actual_args_json,
                 stderr_tail, actual_quality, output_size),
            )

    def save_journal(self, item_id: int, op: str, state: str, expected_source_size: int,
                     expected_source_mtime_ns: int, expected_output_size: int | None = None,
                     expected_output_digest: str | None = None, payload: dict | None = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO journal(item_id,op,state,expected_source_size,expected_source_mtime_ns,"
                "expected_output_size,expected_output_digest,payload_json,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                "op=excluded.op,state=excluded.state,expected_source_size=excluded.expected_source_size,"
                "expected_source_mtime_ns=excluded.expected_source_mtime_ns,"
                "expected_output_size=excluded.expected_output_size,expected_output_digest=excluded.expected_output_digest,"
                "payload_json=excluded.payload_json,updated_at=excluded.updated_at",
                (item_id, op, state, expected_source_size, expected_source_mtime_ns,
                 expected_output_size, expected_output_digest,
                 json.dumps(payload or {}, ensure_ascii=False), utcnow()),
            )

    def clear_journal(self, item_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM journal WHERE item_id=?", (item_id,))

    def get_journals(self) -> list[dict]:
        return _rows(self._conn().execute("SELECT * FROM journal ORDER BY item_id").fetchall())

    def save_metadata_check(self, item_id: int, *, passed: bool, required_fields: list | None = None,
                            missing_fields: list | None = None, changed_fields: list | None = None,
                            ignored_fields: list | None = None,
                            source_digest: str | None = None, output_digest: str | None = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO metadata_checks(item_id,required_fields_json,missing_fields_json,"
                "changed_fields_json,ignored_fields_json,passed,source_digest,output_digest,checked_at) "
                "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                "required_fields_json=excluded.required_fields_json,"
                "missing_fields_json=excluded.missing_fields_json,"
                "changed_fields_json=excluded.changed_fields_json,"
                "ignored_fields_json=excluded.ignored_fields_json,passed=excluded.passed,"
                "source_digest=excluded.source_digest,output_digest=excluded.output_digest,"
                "checked_at=excluded.checked_at",
                (item_id, json.dumps(required_fields or [], ensure_ascii=False),
                 json.dumps(missing_fields or [], ensure_ascii=False),
                 json.dumps(changed_fields or [], ensure_ascii=False),
                 json.dumps(ignored_fields or [], ensure_ascii=False),
                 1 if passed else 0, source_digest, output_digest, utcnow()),
            )

    def get_metadata_check(self, item_id: int) -> dict | None:
        r = self._conn().execute(
            "SELECT * FROM metadata_checks WHERE item_id=?", (item_id,)
        ).fetchone()
        return dict(r) if r else None
