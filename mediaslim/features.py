"""Read-only duplicate analysis over a per-root ``file-fp.db``.

This is a focused Python port of the existing feature/duplicate design:
* exact duplicates by content MD5 + size
* image candidates by 64-bit DCT pHash (+ aspect/min-resolution/low-info filters)
* video candidates by duration + ≥3 matching representative-frame pHashes
* same-lineage and unreconciled rows are excluded
* analysis never creates the database and never modifies media
"""
from __future__ import annotations

import csv
import hashlib
from itertools import combinations
from operator import mul
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
import json
import math
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from . import mediaprobe
from .core import path_policy
from .core.quality import display_dimensions
from .platforms import create_filesystem
from .scanner import ScanCancelled, scan_tree
from .store import utcnow
from .tools import ToolSet, run_tool, run_tool_bytes
from .filelock import acquire_root_lock


PHASH_ALGO = "mediaslim-phash-dct-v1"
KEYFRAME_ALGO = "mediaslim-keyframe-v1"
DEFAULT_EXTRACT_CONCURRENCY = 8
#: Batches at least this many feature computations use a process pool to bypass the GIL.
FEATURE_PROCESS_POOL_MIN_ITEMS = 64
APP_ID = "mediaslim-file-fp"


class FeatureStoreError(RuntimeError):
    pass


class FeatureOperationCancelled(RuntimeError):
    """Raised when a feature extraction or duplicate analysis task is cancelled."""


@dataclass
class DuplicateOptions:
    hamming_threshold: int = 8
    max_aspect_ratio_difference: float = 0.05
    min_image_resolution: int = 64
    video_duration_tolerance: float = 0.10
    min_video_frame_matches: int = 3
    include_exact_duplicates: bool = True
    include_image_similar: bool = True
    include_video_similar: bool = True

    def as_dict(self) -> dict:
        return {
            "hammingThreshold": self.hamming_threshold,
            "maxAspectRatioDifference": self.max_aspect_ratio_difference,
            "minImageResolution": self.min_image_resolution,
            "videoDurationTolerance": self.video_duration_tolerance,
            "minVideoFrameMatches": self.min_video_frame_matches,
            "includeExactDuplicates": self.include_exact_duplicates,
            "includeImageSimilar": self.include_image_similar,
            "includeVideoSimilar": self.include_video_similar,
        }


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_path TEXT NOT NULL,
    content_md5 TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active',
    feature_state TEXT NOT NULL DEFAULT 'missing',
    feature_origin TEXT NOT NULL DEFAULT 'computed',
    feature_source_db TEXT,
    lineage_id TEXT,
    needs_reconciliation INTEGER NOT NULL DEFAULT 0,
    low_information INTEGER NOT NULL DEFAULT 0,
    width INTEGER,
    height INTEGER,
    phash TEXT,
    duration_ms INTEGER,
    keyframe_count INTEGER,
    algo_version TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_catalog_path ON catalog(full_path, state);
CREATE TABLE IF NOT EXISTS video_keyframes (
    file_id INTEGER NOT NULL REFERENCES catalog(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    phash TEXT NOT NULL,
    scene_score REAL NOT NULL DEFAULT 0,
    low_information INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (file_id, seq)
);
INSERT OR IGNORE INTO meta(key,value) VALUES('app_id','mediaslim-file-fp');
INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','python-1');
INSERT OR IGNORE INTO meta(key,value) VALUES('phash_algo_version','mediaslim-phash-dct-v1');
INSERT OR IGNORE INTO meta(key,value) VALUES('keyframe_algo_version','mediaslim-keyframe-v1');
"""


class FingerprintStore:
    """Small SQLite feature catalog. Caller decides read-only vs owner."""

    def __init__(self, path: str, read_only: bool = False):
        self.path = path
        self.read_only = read_only
        self._defer_commits = False
        if not read_only:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self._conn = sqlite3.connect(path, timeout=5.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA synchronous=FULL")
            self._conn.execute("PRAGMA journal_mode=DELETE")
            if self._existing_non_our_db():
                self._conn.close()
                raise FeatureStoreError("file-fp.db 不是 MediaSlim 特征库，拒绝覆盖")
            self._conn.executescript(_SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(catalog)")}
            if "feature_source_db" not in cols:
                self._conn.execute("ALTER TABLE catalog ADD COLUMN feature_source_db TEXT")
            self._conn.commit()
        else:
            from pathlib import Path
            uri = Path(os.path.abspath(path)).as_uri() + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA query_only=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")

    def _existing_non_our_db(self) -> bool:
        try:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key='app_id'"
            ).fetchone()
            return row is not None and row[0] != APP_ID
        except sqlite3.Error:
            try:
                tables = {r[0] for r in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )}
                return bool(tables) and "meta" not in tables
            except sqlite3.Error:
                return True

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _write(self, sql: str, params: Iterable = ()):
        try:
            cur = self._conn.execute(sql, params)
            if not self._defer_commits:
                self._conn.commit()
            return cur
        except Exception:
            if not self._defer_commits:
                self._conn.rollback()
            raise

    @contextmanager
    def batch(self):
        """Defer per-row commits so bulk extraction avoids one fsync per row."""
        if self.read_only:
            yield
            return
        previous = self._defer_commits
        self._defer_commits = True
        try:
            yield
            if not previous:
                self._conn.commit()
        except Exception:
            if not previous:
                self._conn.rollback()
            raise
        finally:
            self._defer_commits = previous

    def is_initialized(self) -> bool:
        try:
            row = self._conn.execute("SELECT value FROM meta WHERE key='app_id'").fetchone()
            return row is not None and row[0] == APP_ID
        except sqlite3.Error:
            return False

    def meta(self) -> dict[str, str]:
        return {r[0]: r[1] for r in self._conn.execute("SELECT key,value FROM meta")}

    def set_meta(self, **values) -> None:
        for k, v in values.items():
            self._write(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, str(v)),
            )

    def find_current(self, full_path: str, content_md5: str) -> dict | None:
        r = self._conn.execute(
            "SELECT * FROM catalog WHERE full_path=? AND content_md5=? AND state='active' "
            "ORDER BY id DESC LIMIT 1", (full_path, content_md5)
        ).fetchone()
        return dict(r) if r else None

    def refresh_current_stat(self, file_id: int, size: int, mtime_ns: int) -> None:
        self._write(
            "UPDATE catalog SET size=?, mtime_ns=?, updated_at=? WHERE id=?",
            (int(size), int(mtime_ns), utcnow(), int(file_id)),
        )

    def active_at_path(self, full_path: str) -> dict | None:
        r = self._conn.execute(
            "SELECT * FROM catalog WHERE full_path=? AND state='active' ORDER BY id DESC LIMIT 1",
            (full_path,),
        ).fetchone()
        return dict(r) if r else None

    def supersede_path(self, full_path: str) -> None:
        self._write("UPDATE catalog SET state='superseded' WHERE full_path=? AND state='active'", (full_path,))

    def add_snapshot(self, row: dict) -> int:
        fields = ["full_path", "content_md5", "size", "mtime_ns", "media_type", "state",
                  "feature_state", "feature_origin", "feature_source_db", "lineage_id", "needs_reconciliation",
                  "low_information", "width", "height", "phash", "duration_ms",
                  "keyframe_count", "algo_version", "updated_at"]
        vals = [row.get(k) for k in fields]
        cur = self._write(
            "INSERT INTO catalog(" + ",".join(fields) + ") VALUES(" + ",".join("?" for _ in fields) + ")",
            vals,
        )
        return int(cur.lastrowid)

    def set_keyframes(self, file_id: int, frames: Iterable[dict]) -> None:
        self._write("DELETE FROM video_keyframes WHERE file_id=?", (file_id,))
        for i, f in enumerate(frames):
            self._write(
                "INSERT INTO video_keyframes(file_id,seq,timestamp_ms,phash,scene_score,low_information) "
                "VALUES(?,?,?,?,?,?)",
                (file_id, i, int(f.get("timestamp_ms", i * 1000)), f.get("phash", "0" * 16),
                 float(f.get("scene_score", 0.5)), int(bool(f.get("low_information", False)))),
            )

    def get_active_rows(self) -> list[dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM catalog WHERE state='active' ORDER BY id"
        )]

    def find_donor(self, content_md5: str, size: int, media_type: str) -> dict | None:
        r = self._conn.execute(
            "SELECT * FROM catalog WHERE state='active' AND feature_state='ok' "
            "AND needs_reconciliation=0 AND content_md5=? AND size=? AND media_type=? "
            "ORDER BY id LIMIT 1", (content_md5, int(size), media_type),
        ).fetchone()
        return dict(r) if r else None

    def get_keyframes(self, file_id: int) -> list[dict]:
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM video_keyframes WHERE file_id=? ORDER BY seq", (file_id,)
        )]

    def all_keyframes(self) -> dict[int, list[dict]]:
        grouped: dict[int, list[dict]] = {}
        for r in self._conn.execute(
            "SELECT * FROM video_keyframes ORDER BY file_id, seq"
        ):
            grouped.setdefault(int(r["file_id"]), []).append(dict(r))
        return grouped

    def coverage(self) -> dict:
        rows = self._conn.execute(
            "SELECT COUNT(*) AS n, SUM(CASE WHEN feature_state='ok' THEN 1 ELSE 0 END) AS ok, "
            "SUM(needs_reconciliation) AS nr FROM catalog WHERE state='active'"
        ).fetchone()
        return {"active_rows": int(rows["n"] or 0), "extracted_ok": int(rows["ok"] or 0),
                "missing_features": int((rows["n"] or 0) - (rows["ok"] or 0)),
                "needs_reconciliation": int(rows["nr"] or 0)}


def db_path_for_root(root: str) -> str:
    return os.path.join(os.path.abspath(root), "file-fp.db")


# ---------------------------------------------------------------------------
# Feature computation
# ---------------------------------------------------------------------------

_COS: list[list[float]] | None = None


def _cos_table():
    global _COS
    if _COS is None:
        size = 32
        _COS = [[(math.sqrt(1.0 / size) if u == 0 else math.sqrt(2.0 / size)) *
                 math.cos((2 * x + 1) * u * math.pi / (2.0 * size))
                 for x in range(size)] for u in range(size)]
    return _COS


def is_low_information(gray: bytes) -> bool:
    if not gray:
        return True
    n = len(gray)
    mean = sum(gray) / n
    var = sum(p * p for p in gray) / n - mean * mean
    return math.sqrt(max(0.0, var)) < 4.0 or (max(gray) - min(gray)) < 16


def phash_64(gray: bytes) -> int:
    """64-bit DCT pHash from exactly 32×32 grayscale bytes."""
    if len(gray) != 32 * 32:
        raise ValueError(f"expected 32x32 grayscale, got {len(gray)}")
    cos = _cos_table()
    tmp = [[0.0] * 8 for _ in range(32)]
    for y in range(32):
        row = gray[y * 32:(y + 1) * 32]
        tmp_row = tmp[y]
        for u in range(8):
            tmp_row[u] = sum(map(mul, row, cos[u]))
    coeff = [0.0] * 64
    for u in range(8):
        column = [tmp[y][u] for y in range(32)]
        for v in range(8):
            coeff[v * 8 + u] = sum(map(mul, column, cos[v]))
    ordered = sorted(coeff)
    median = (ordered[31] + ordered[32]) / 2.0
    bits = 0
    for i, c in enumerate(coeff):
        if c > median:
            bits |= 1 << i
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def phash_hex(value: int) -> str:
    return f"{value:016x}"


def phash_int(text: str | int | None) -> int | None:
    if text is None:
        return None
    try:
        return int(text, 16) if isinstance(text, str) else int(text)
    except (TypeError, ValueError):
        return None


def compute_image_features(path: str) -> dict:
    from PIL import Image
    with Image.open(path) as im:
        width, height = im.size
        gray_img = im.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
        gray = gray_img.tobytes()
    return {"width": width, "height": height, "phash": phash_hex(phash_64(gray)),
            "low_information": is_low_information(gray)}


def _frame_gray_binary(tools: ToolSet, path: str, t_sec: float) -> bytes | None:
    r = run_tool_bytes([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{max(0.0, t_sec):.3f}", "-i", path, "-frames:v", "1",
        "-vf", "scale=32:32,format=gray", "-f", "rawvideo", "-",
    ], 120)
    return r.stdout[:1024] if r.returncode == 0 and len(r.stdout) >= 1024 else None


def _frames_gray_binary(tools: ToolSet, path: str, times: list[float],
                        frame_workers: int = 1) -> list[bytes | None]:
    """Extract representative frames, optionally in parallel processes."""
    if not times:
        return []
    workers = max(1, min(int(frame_workers), len(times)))
    if workers <= 1:
        return [_frame_gray_binary(tools, path, t_sec) for t_sec in times]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(
            lambda t_sec: _frame_gray_binary(tools, path, t_sec), times
        ))


def compute_video_features(tools: ToolSet, path: str, frame_workers: int = 1) -> dict:
    probe = mediaprobe.probe_video_basic(tools, path)
    v = probe.primary_video
    if v is None or probe.duration_seconds <= 0:
        raise ValueError("视频没有可用的时长/视频流")
    duration_ms = int(round(probe.duration_seconds * 1000))
    fracs = (0.1, 0.3, 0.5, 0.7, 0.9)
    grays = _frames_gray_binary(
        tools, path, [probe.duration_seconds * frac for frac in fracs],
        frame_workers=frame_workers,
    )
    frames = []
    for frac, gray in zip(fracs, grays):
        if gray is None:
            continue
        frames.append({
            "timestamp_ms": int(round(duration_ms * frac)),
            "phash": phash_hex(phash_64(gray)),
            "low_information": is_low_information(gray),
            "scene_score": 0.5,
        })
    if not frames:
        raise ValueError("无法从视频提取代表帧")
    dw, dh = display_dimensions(v.width, v.height, v.rotation)
    return {
        "width": dw, "height": dh, "duration_ms": duration_ms,
        "keyframe_count": len(frames), "frames": frames, "low_information": False,
    }


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise FeatureOperationCancelled("用户已取消")


def md5_file(path: str, cancel_check: Callable[[], bool] | None = None) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            _check_cancel(cancel_check)
            block = f.read(1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


@dataclass
class ExtractSummary:
    root: str = ""
    database_path: str = ""
    scope: str = ""
    files_seen: int = 0
    computed: int = 0
    unchanged: int = 0
    changed: int = 0
    failed: int = 0
    missing: int = 0
    reused: int = 0
    donor_databases: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _ancestor_feature_dbs(root: str, child_db: str) -> list[str]:
    donors: list[str] = []
    current = os.path.dirname(os.path.abspath(root))
    while True:
        candidate = os.path.join(current, "file-fp.db")
        if os.path.abspath(candidate) != os.path.abspath(child_db) and os.path.isfile(candidate):
            donors.append(candidate)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return donors


def _compute_feature_task(mode: str, path: str, tools: ToolSet,
                          video_frame_workers: int = 1
                          ) -> tuple[str, dict | None, str | None]:
    try:
        if mode == "image":
            return path, compute_image_features(path), None
        return path, compute_video_features(
            tools, path, frame_workers=video_frame_workers
        ), None
    except Exception as exc:
        return path, None, str(exc) or type(exc).__name__


def _compute_feature_batch(tasks: list[tuple[str, str, ToolSet, int]]
                           ) -> list[tuple[str, dict | None, str | None]]:
    return [_compute_feature_task(*args) for args in tasks]


def extract_features(fs, tools: ToolSet, root: str, scope: str = "both",
                     concurrency: int = DEFAULT_EXTRACT_CONCURRENCY,
                     progress_callback: Callable[[dict], None] | None = None,
                     cancel_check: Callable[[], bool] | None = None,
                     lock_db_path: str | None = None) -> ExtractSummary:
    if scope not in ("image", "video", "both"):
        raise ValueError("scope 必须是 image / video / both")
    try:
        workers = int(concurrency)
    except (TypeError, ValueError) as exc:
        raise ValueError("concurrency 必须是 1–16 的整数") from exc
    if not 1 <= workers <= 16:
        raise ValueError("concurrency 必须是 1–16 的整数")
    root = fs.normalize(root)
    if not fs.is_dir(root):
        raise ValueError(f"源目录不存在：{root}")
    root_lock = acquire_root_lock(lock_db_path, root) if lock_db_path else None
    try:
        return _extract_features_run(fs, tools, root, scope, workers,
                                     progress_callback, cancel_check)
    finally:
        if root_lock is not None:
            root_lock.release()


def _extract_features_run(fs, tools: ToolSet, root: str, scope: str, workers: int,
                          progress_callback: Callable[[dict], None] | None,
                          cancel_check: Callable[[], bool] | None) -> ExtractSummary:
    _check_cancel(cancel_check)
    path = db_path_for_root(root)
    store = FingerprintStore(path)  # refuses foreign db
    summary = ExtractSummary(root=root, database_path=path, scope=scope)
    seen: set[str] = set()
    donor_stores: list[tuple[str, FingerprintStore]] = []

    def emit(phase: str, completed: int, total: int, percent: float,
             current_path: str = "") -> None:
        if progress_callback is None:
            return
        try:
            progress_callback({
                "phase": phase,
                "completed": int(completed),
                "total": int(total),
                "percent": round(max(0.0, min(100.0, float(percent))), 1),
                "currentPath": current_path,
            })
        except Exception:
            pass

    for donor_path in _ancestor_feature_dbs(root, path):
        try:
            d = FingerprintStore(donor_path, read_only=True)
            if d.is_initialized():
                donor_stores.append((donor_path, d))
                summary.donor_databases.append(donor_path)
            else:
                d.close()
        except (sqlite3.Error, OSError):
            continue
    modes = ["image", "video"] if scope == "both" else [scope]
    try:
        with store.batch():
            with ThreadPoolExecutor(max_workers=workers) as pool:
                scanned: list[tuple[str, list[dict]]] = []
                for mode in modes:
                    _check_cancel(cancel_check)
                    try:
                        scan = scan_tree(
                            fs, root, "image" if mode == "image" else "video",
                            include_webp=(mode == "image"), cancel_check=cancel_check,
                        )
                    except ScanCancelled as exc:
                        raise FeatureOperationCancelled("用户已取消") from exc
                    items = scan.items
                    for item in items:
                        seen.add(item["original_path"])
                    summary.files_seen += len(items)
                    scanned.append((mode, items))
                total_items = sum(len(items) for _, items in scanned)
                emit("scan", 0, total_items, 0.0)

                def hash_one(item: dict):
                    full = item["original_path"]
                    try:
                        _check_cancel(cancel_check)
                        digest = (
                            md5_file(full, cancel_check)
                            if cancel_check is not None else md5_file(full)
                        )
                        return item, digest, None
                    except FeatureOperationCancelled as exc:
                        return item, None, exc
                    except Exception as exc:
                        return item, None, exc

                initial_active_rows = store.get_active_rows()
                active_by_path = {r["full_path"]: r for r in initial_active_rows}
                donor_index: dict[tuple[str, int, str], tuple[dict, FingerprintStore, str]] = {}

                def index_donors(donor_store: FingerprintStore, source_path: str,
                                 rows: list[dict]) -> None:
                    for row in rows:
                        if (row.get("feature_state") != "ok"
                                or row.get("needs_reconciliation")):
                            continue
                        media = str(row.get("media_type") or "")
                        expected_algo = (
                            PHASH_ALGO if media == "image"
                            else KEYFRAME_ALGO if media == "video" else ""
                        )
                        if not expected_algo or row.get("algo_version") != expected_algo:
                            continue
                        key = (row["content_md5"], int(row["size"]), media)
                        donor_index.setdefault(key, (row, donor_store, source_path))

                for donor_path, dstore in donor_stores:
                    index_donors(dstore, donor_path, dstore.get_active_rows())
                index_donors(store, path, initial_active_rows)
                changed_by_mode: list[tuple[str, list[tuple[dict, str]]]] = []
                hash_done = 0
                for mode, items in scanned:
                    pending: list[dict] = []
                    stat_unchanged: set[str] = set()
                    for item in items:
                        full = item["original_path"]
                        prev = active_by_path.get(full)
                        if (
                            prev is not None
                            and prev.get("state") == "active"
                            and prev.get("feature_state") == "ok"
                            and int(prev.get("size") or -1) == int(item["source_size"])
                            and int(prev.get("mtime_ns") or -1) == int(item["source_mtime_ns"])
                        ):
                            stat_unchanged.add(full)
                        else:
                            pending.append(item)
                    hashed: dict[str, tuple[dict, str | None, Exception | None]] = {}
                    if pending:
                        for item, md5, err in pool.map(hash_one, pending):
                            if isinstance(err, FeatureOperationCancelled):
                                raise err
                            hashed[item["original_path"]] = (item, md5, err)
                    changed_items: list[tuple[dict, str]] = []
                    for item in items:
                        _check_cancel(cancel_check)
                        hash_done += 1
                        full = item["original_path"]
                        try:
                            if full in stat_unchanged:
                                summary.unchanged += 1
                                continue
                            _, md5, err = hashed[full]
                            if err is not None or md5 is None:
                                summary.failed += 1
                                summary.errors.append(f"{full}: {err}")
                                continue
                            try:
                                cur = store.find_current(full, md5)
                                if cur and cur.get("feature_state") == "ok":
                                    if (int(cur.get("size") or -1) != int(item["source_size"])
                                            or int(cur.get("mtime_ns") or -1)
                                            != int(item["source_mtime_ns"])):
                                        store.refresh_current_stat(
                                            cur["id"], item["source_size"],
                                            item["source_mtime_ns"],
                                        )
                                    summary.unchanged += 1
                                    continue
                                if store.active_at_path(full) is not None:
                                    summary.changed += 1
                                store.supersede_path(full)
                                donor = None
                                donor_store: FingerprintStore | None = None
                                donor_source = ""
                                donor_info = donor_index.get(
                                    (md5, int(item["source_size"]), mode)
                                )
                                if donor_info is not None:
                                    donor, donor_store, donor_source = donor_info
                                if donor is not None and donor_store is not None:
                                    st = os.stat(full)
                                    row = {
                                        "full_path": full, "content_md5": md5, "size": st.st_size,
                                        "mtime_ns": st.st_mtime_ns, "media_type": mode,
                                        "state": "active", "feature_state": "ok",
                                        "feature_origin": "reused", "feature_source_db": donor_source,
                                        "lineage_id": None, "needs_reconciliation": 0,
                                        "low_information": int(donor.get("low_information") or 0),
                                        "width": donor.get("width"), "height": donor.get("height"),
                                        "phash": donor.get("phash"), "duration_ms": donor.get("duration_ms"),
                                        "keyframe_count": donor.get("keyframe_count"),
                                        "algo_version": donor.get("algo_version"), "updated_at": utcnow(),
                                    }
                                    fid = store.add_snapshot(row)
                                    if mode == "video":
                                        store.set_keyframes(fid, donor_store.get_keyframes(donor["id"]))
                                    summary.reused += 1
                                    continue
                                changed_items.append((item, md5))
                            except Exception as exc:
                                summary.failed += 1
                                summary.errors.append(f"{full}: {exc}")
                        finally:
                            emit("hash", hash_done, total_items,
                                 30.0 * hash_done / max(1, total_items), full)
                    changed_by_mode.append((mode, changed_items))

                changed_all: list[tuple[str, dict, str]] = [
                    (mode, item, md5)
                    for mode, entries in changed_by_mode
                    for item, md5 in entries
                ]
                changed_total = len(changed_all)
                emit("compute", 0, changed_total, 30.0 if changed_total else 100.0)
                if changed_total:
                    # Identical content only needs one feature computation per batch.
                    unique_entries: list[tuple[str, dict, str]] = []
                    groups: dict[tuple[str, str, int], list[tuple[dict, str]]] = {}
                    for mode, item, md5 in changed_all:
                        key = (mode, md5, int(item["source_size"]))
                        bucket = groups.get(key)
                        if bucket is None:
                            groups[key] = [(item, md5)]
                            unique_entries.append((mode, item, md5))
                        else:
                            bucket.append((item, md5))
                    unique_total = len(unique_entries)
                    use_processes = (
                        workers > 1 and unique_total >= FEATURE_PROCESS_POOL_MIN_ITEMS
                    )
                    unique_video_count = sum(
                        1 for mode, _, _ in unique_entries if mode == "video"
                    )
                    frame_workers = (
                        max(1, min(5, workers // unique_video_count))
                        if unique_video_count else 1
                    )
                    chunk_size = (
                        max(1, unique_total // (workers * 8))
                        if use_processes else 1
                    )
                    batches = [
                        unique_entries[i:i + chunk_size]
                        for i in range(0, unique_total, chunk_size)
                    ]
                    process_pool: ProcessPoolExecutor | None = None
                    futures: dict[Any, list[tuple[str, dict, str]]] = {}
                    try:
                        compute_pool = pool
                        if use_processes:
                            process_pool = ProcessPoolExecutor(max_workers=workers)
                            compute_pool = process_pool
                        batch_iter = iter(batches)
                        max_inflight = max(1, workers * 2)
                        while len(futures) < max_inflight:
                            try:
                                batch = next(batch_iter)
                            except StopIteration:
                                break
                            args = [
                                (mode, item["original_path"], tools,
                                 frame_workers if mode == "video" else 1)
                                for mode, item, _ in batch
                            ]
                            futures[compute_pool.submit(_compute_feature_batch, args)] = batch
                        completed = 0
                        while futures:
                            _check_cancel(cancel_check)
                            done, _ = wait(list(futures), timeout=0.2,
                                           return_when=FIRST_COMPLETED)
                            if not done:
                                continue
                            for fut in done:
                                batch = futures.pop(fut)
                                try:
                                    results = fut.result()
                                except Exception as exc:
                                    results = [(item["original_path"], None, str(exc))
                                               for _, item, _ in batch]
                                for (mode, item, md5), (path, feat, err) in zip(batch, results):
                                    group = groups[(mode, md5, int(item["source_size"]))]
                                    if err is not None or feat is None:
                                        for target_item, _ in group:
                                            summary.failed += 1
                                            summary.errors.append(
                                                f"{target_item['original_path']}: {err}"
                                            )
                                    else:
                                        for target_item, target_md5 in group:
                                            full = target_item["original_path"]
                                            try:
                                                st = os.stat(full)
                                                if mode == "image":
                                                    row = {
                                                        "full_path": full, "content_md5": target_md5,
                                                        "size": st.st_size,
                                                        "mtime_ns": st.st_mtime_ns, "media_type": "image",
                                                        "state": "active", "feature_state": "ok",
                                                        "feature_origin": "computed", "feature_source_db": None,
                                                        "lineage_id": None, "needs_reconciliation": 0,
                                                        "low_information": int(feat["low_information"]),
                                                        "width": feat["width"], "height": feat["height"],
                                                        "phash": feat["phash"], "duration_ms": None,
                                                        "keyframe_count": None, "algo_version": PHASH_ALGO,
                                                        "updated_at": utcnow(),
                                                    }
                                                    store.add_snapshot(row)
                                                else:
                                                    row = {
                                                        "full_path": full, "content_md5": target_md5,
                                                        "size": st.st_size,
                                                        "mtime_ns": st.st_mtime_ns, "media_type": "video",
                                                        "state": "active", "feature_state": "ok",
                                                        "feature_origin": "computed", "feature_source_db": None,
                                                        "lineage_id": None, "needs_reconciliation": 0,
                                                        "low_information": int(feat["low_information"]),
                                                        "width": feat["width"], "height": feat["height"],
                                                        "phash": None, "duration_ms": feat["duration_ms"],
                                                        "keyframe_count": feat["keyframe_count"],
                                                        "algo_version": KEYFRAME_ALGO, "updated_at": utcnow(),
                                                    }
                                                    fid = store.add_snapshot(row)
                                                    store.set_keyframes(fid, feat["frames"])
                                                summary.computed += 1
                                            except Exception as exc:
                                                summary.failed += 1
                                                summary.errors.append(f"{full}: {exc}")
                                    completed += len(group)
                                    percent = 30.0 + (70.0 * completed / changed_total
                                                      if changed_total else 70.0)
                                    emit("compute", completed, changed_total, percent, path)
                            while len(futures) < max_inflight:
                                try:
                                    batch = next(batch_iter)
                                except StopIteration:
                                    break
                                args = [
                                    (mode, item["original_path"], tools,
                                     frame_workers if mode == "video" else 1)
                                    for mode, item, _ in batch
                                ]
                                fut = compute_pool.submit(_compute_feature_batch, args)
                                futures[fut] = batch
                    except BaseException:
                        for fut in futures:
                            fut.cancel()
                        if process_pool is not None:
                            for proc in list(getattr(process_pool, "_processes", {}).values()):
                                try:
                                    proc.terminate()
                                except Exception:
                                    pass
                            process_pool.shutdown(wait=False, cancel_futures=True)
                            process_pool = None
                        raise
                    finally:
                        if process_pool is not None:
                            process_pool.shutdown(wait=True)
            _check_cancel(cancel_check)
            # Mark active rows of scoped media types whose file no longer exists as missing.
            all_rows = store.get_active_rows()
            for r in all_rows:
                if (scope == "both" or r["media_type"] == scope) and r["full_path"] not in seen and not os.path.exists(r["full_path"]):
                    store._write("UPDATE catalog SET state='missing' WHERE id=?", (r["id"],))
                    summary.missing += 1
            store.set_meta(index_state="complete", last_complete_at=utcnow(), last_scan_at=utcnow(),
                           root_path=root, phash_algo_version=PHASH_ALGO, keyframe_algo_version=KEYFRAME_ALGO)
        emit("done", summary.files_seen, summary.files_seen, 100.0)
        return summary
    finally:
        store.close()
        for _, d in donor_stores:
            d.close()


# ---------------------------------------------------------------------------
# Duplicate analysis (read only)
# ---------------------------------------------------------------------------

def _file_info(row: dict) -> dict:
    out = {
        "fileId": row["id"], "fullPath": row["full_path"], "contentMd5": row["content_md5"],
        "size": row["size"], "mediaType": row["media_type"], "state": row["state"],
        "featureState": row["feature_state"], "featureOrigin": row["feature_origin"],
        "featureSourceDb": row.get("feature_source_db"),
        "role": "source", "lineageId": row.get("lineage_id"),
        "needsReconciliation": bool(row["needs_reconciliation"]),
        "width": row.get("width"), "height": row.get("height"),
        "durationMs": row.get("duration_ms"),
        "pHAsh": row["phash"], "phash": row["phash"],
        "keyframeCount": row.get("keyframe_count"),
        "convertedCleanupState": row["state"],
    }
    return out


def _same_lineage(a: dict, b: dict) -> bool:
    return bool(a.get("lineage_id")) and a.get("lineage_id") == b.get("lineage_id")


_HAMMING_MASKS_CACHE: dict[tuple[int, int], tuple[int, ...]] = {}


def _hamming_mask_count(bits: int, radius: int) -> int:
    if radius < 0:
        return 0
    if radius >= bits:
        return 1 << bits
    return sum(math.comb(bits, i) for i in range(radius + 1))


def _hamming_masks(bits: int, radius: int) -> tuple[int, ...]:
    key = (bits, radius)
    cached = _HAMMING_MASKS_CACHE.get(key)
    if cached is not None:
        return cached
    if radius < 0:
        masks: tuple[int, ...] = ()
    elif radius >= bits:
        masks = tuple(range(1 << bits))
    else:
        values = [0]
        for count in range(1, radius + 1):
            for combo in combinations(range(bits), count):
                value = 0
                for bit in combo:
                    value |= 1 << bit
                values.append(value)
        masks = tuple(values)
    _HAMMING_MASKS_CACHE[key] = masks
    return masks


def _choose_hamming_index_config(n: int, threshold: int) -> tuple[list[int], int] | None:
    """Pick chunk sizes and per-chunk radius for pigeonhole pHash lookup."""
    best: tuple[float, list[int], int] | None = None
    for chunk_count in (3, 4, 5, 6, 7, 8):
        base, extra = divmod(64, chunk_count)
        sizes = [base + 1] * extra + [base] * (chunk_count - extra)
        radius = threshold // chunk_count
        lookups = 0
        hits = 0.0
        feasible = True
        for bits in sizes:
            count = _hamming_mask_count(bits, radius)
            if count > 50_000:
                feasible = False
                break
            lookups += count
            hits += count * n / float(1 << bits)
        if not feasible:
            continue
        # Dict lookups are cheap; candidate bucket hits are considerably costlier.
        cost = lookups + 8.0 * hits
        if best is None or cost < best[0]:
            best = (cost, sizes, radius)
    if best is None:
        return None
    return best[1], best[2]


def _append_image_pair(report: dict, files: dict[int, dict], ra: dict, rb: dict,
                       distance: int, ardiff: float) -> None:
    report["imageSimilar"].append({
        "a": files[ra["id"]], "b": files[rb["id"]], "hammingDistance": distance,
        "aspectRatioDifference": round(ardiff, 5),
        "algorithmVersion": report["phashAlgorithmVersion"], "confidence": "candidate",
    })


def _image_similar_pairs(cand: list[tuple[dict, int]], files: dict[int, dict],
                         report: dict, options: DuplicateOptions,
                         cancel_check: Callable[[], bool] | None = None) -> None:
    n = len(cand)
    if n < 2:
        return
    _check_cancel(cancel_check)
    ar_tol = options.max_aspect_ratio_difference
    threshold = options.hamming_threshold
    phs = [ph for _, ph in cand]
    ars = [row["width"] / row["height"] for row, _ in cand]
    lineages = [row.get("lineage_id") for row, _ in cand]

    # Same-lineage pairs are excluded from candidate matching, but still counted
    # for every aspect-compatible pair (independent of pHash distance).
    lineage_ars: dict[str, list[float]] = {}
    for idx, lid in enumerate(lineages):
        if lid:
            lineage_ars.setdefault(lid, []).append(ars[idx])
    excluded_same_lineage = 0
    for values in lineage_ars.values():
        if len(values) < 2:
            continue
        values.sort()
        j = 1
        for i in range(len(values)):
            if j < i + 1:
                j = i + 1
            ai = values[i]
            while j < len(values):
                aj = values[j]
                if abs(ai - aj) / max(ai, aj) <= ar_tol:
                    j += 1
                else:
                    break
            excluded_same_lineage += j - (i + 1)
    report["excludedSameLineagePairs"] += excluded_same_lineage

    if threshold < 0:
        return

    config = _choose_hamming_index_config(n, threshold) if n >= 128 else None
    if config is None:
        for i in range(n):
            if i % 256 == 0:
                _check_cancel(cancel_check)
            ra, pa = cand[i]
            ai = ars[i]
            li = lineages[i]
            for j in range(i + 1, n):
                if j % 4096 == 0:
                    _check_cancel(cancel_check)
                rb, pb = cand[j]
                aj = ars[j]
                ardiff = abs(ai - aj) / max(ai, aj)
                if ardiff > ar_tol:
                    continue
                if li and li == lineages[j]:
                    continue
                distance = hamming(pa, pb)
                if distance > threshold:
                    continue
                _append_image_pair(report, files, ra, rb, distance, ardiff)
        return

    sizes, radius = config
    chunks: list[tuple[int, int, int, tuple[int, ...]]] = []
    shift = 0
    for bits in sizes:
        mask = (1 << bits) - 1
        chunks.append((shift, bits, mask, _hamming_masks(bits, radius)))
        shift += bits
    buckets: list[dict[int, list[int]]] = [{} for _ in chunks]
    probe_count = 0
    for idx in range(n):
        _check_cancel(cancel_check)
        ph = phs[idx]
        ar = ars[idx]
        lineage = lineages[idx]
        for ci, (chunk_shift, _bits, chunk_mask, masks) in enumerate(chunks):
            value = (ph >> chunk_shift) & chunk_mask
            bucket = buckets[ci]
            for delta in masks:
                probe_count += 1
                if probe_count % 4096 == 0:
                    _check_cancel(cancel_check)
                others = bucket.get(value ^ delta)
                if not others:
                    continue
                for other in others:
                    other_ar = ars[other]
                    ardiff = abs(other_ar - ar) / max(other_ar, ar)
                    if ardiff > ar_tol:
                        continue
                    if lineage and lineage == lineages[other]:
                        continue
                    xor = phs[other] ^ ph
                    first_chunk = -1
                    for check_idx, (cs, _cb, cm, _cmasks) in enumerate(chunks):
                        if ((xor >> cs) & cm).bit_count() <= radius:
                            first_chunk = check_idx
                            break
                    if first_chunk != ci:
                        continue
                    distance = xor.bit_count()
                    if distance > threshold:
                        continue
                    _append_image_pair(report, files, cand[other][0], cand[idx][0],
                                       distance, ardiff)
        for ci, (chunk_shift, _bits, chunk_mask, _masks) in enumerate(chunks):
            value = (ph >> chunk_shift) & chunk_mask
            buckets[ci].setdefault(value, []).append(idx)


def analyze_duplicates(root: str, options: DuplicateOptions | None = None,
                       cancel_check: Callable[[], bool] | None = None,
                       lock_db_path: str | None = None) -> dict:
    o = options or DuplicateOptions()
    root = os.path.abspath(root)
    root_lock = acquire_root_lock(lock_db_path, root) if lock_db_path else None
    try:
        return _analyze_duplicates_body(root, o, cancel_check)
    finally:
        if root_lock is not None:
            root_lock.release()


def _analyze_duplicates_body(root: str, o: DuplicateOptions,
                             cancel_check: Callable[[], bool] | None) -> dict:
    _check_cancel(cancel_check)
    db = db_path_for_root(root)
    if not os.path.exists(db):
        raise FileNotFoundError("未建立指纹库：请先运行特征提取（重复分析不会隐式建库）。: " + db)
    with FingerprintStore(db, read_only=True) as store:
        if not store.is_initialized():
            raise FeatureStoreError("file-fp.db 不是 MediaSlim 特征库，拒绝读取或覆盖。")
        meta = store.meta()
        all_rows = store.get_active_rows()
        rows = []
        for index, r in enumerate(all_rows):
            if index % 256 == 0:
                _check_cancel(cancel_check)
            if os.path.isfile(r["full_path"]):
                rows.append(r)
        excluded_missing = len(all_rows) - len(rows)
        extracted_ok = sum(1 for r in rows if r["feature_state"] == "ok")
        files = {r["id"]: _file_info(r) for r in rows}
        report = {
            "rootPath": root, "databasePath": db,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "indexState": meta.get("index_state", ""),
            "lastCompleteAt": meta.get("last_complete_at", ""),
            "lastScanAt": meta.get("last_scan_at", ""),
            "activeRows": len(rows), "extractedOk": extracted_ok,
            "missingFeatures": len(rows) - extracted_ok,
            "needsReconciliation": sum(1 for r in rows if r.get("needs_reconciliation")),
            "excludedSameLineagePairs": 0, "excludedLowInformation": 0,
            "excludedMissingFiles": excluded_missing,
            "phashAlgorithmVersion": meta.get("phash_algo_version", ""),
            "keyframeAlgorithmVersion": meta.get("keyframe_algo_version", ""),
            "thresholds": o.as_dict(),
            "exactGroups": [], "imageSimilar": [], "videoSimilar": [],
            "files": [files[r["id"]] for r in rows],
        }
        eligible = [r for r in rows if not r.get("needs_reconciliation")]
        if o.include_exact_duplicates:
            by: dict[tuple[str, int], list[dict]] = {}
            for index, r in enumerate(eligible):
                if index % 256 == 0:
                    _check_cancel(cancel_check)
                by.setdefault((r["content_md5"], r["size"]), []).append(r)
            groups = []
            for (md5, size), members in by.items():
                if len(members) < 2:
                    continue
                lineages = {m.get("lineage_id") for m in members if m.get("lineage_id")}
                has_ungrouped = sum(1 for m in members if not m.get("lineage_id")) >= 2
                has_mixed = len(lineages) >= 2 or (len(lineages) >= 1 and any(not m.get("lineage_id") for m in members))
                if not (has_ungrouped or has_mixed):
                    continue
                # old analyzer also counted excluded same-lineage pairs only for similar pairs
                groups.append({
                    "contentMd5": md5, "size": size, "count": len(members),
                    "reclaimableBytes": (len(members) - 1) * int(size),
                    "files": [files[m["id"]] for m in members],
                })
            groups.sort(key=lambda g: (-g["reclaimableBytes"], g["contentMd5"]))
            report["exactGroups"] = groups

        if o.include_image_similar:
            cand = []
            for index, r in enumerate(eligible):
                if index % 256 == 0:
                    _check_cancel(cancel_check)
                if r["media_type"] != "image" or r["feature_state"] != "ok":
                    continue
                if r.get("algo_version") != report["phashAlgorithmVersion"]:
                    continue
                if not (r.get("width") or 0) > 0 or not (r.get("height") or 0) > 0:
                    continue
                if min(int(r["width"]), int(r["height"])) < o.min_image_resolution:
                    report["excludedLowInformation"] += 1
                    continue
                if r.get("low_information"):
                    report["excludedLowInformation"] += 1
                    continue
                ph = phash_int(r.get("phash"))
                if ph is None:
                    continue
                cand.append((r, ph))
            cand.sort(key=lambda x: x[0]["id"])
            _image_similar_pairs(cand, files, report, o, cancel_check=cancel_check)
            report["imageSimilar"].sort(
                key=lambda p: (p["hammingDistance"], p["a"]["fileId"], p["b"]["fileId"])
            )

        if o.include_video_similar:
            _check_cancel(cancel_check)
            keyframes_by_id = store.all_keyframes()
            vc = []
            for index, r in enumerate(eligible):
                if index % 256 == 0:
                    _check_cancel(cancel_check)
                if r["media_type"] != "video" or r["feature_state"] != "ok":
                    continue
                if r.get("keyframe_count", 0) <= 0 or not (r.get("duration_ms") or 0) > 0:
                    continue
                frames = [
                    phash_int(k["phash"]) or 0
                    for k in keyframes_by_id.get(r["id"], ())
                    if not k["low_information"]
                ]
                if not frames:
                    continue
                duration = float(r["duration_ms"])
                aspect = (
                    r["width"] / r["height"]
                    if r.get("width") and r.get("height") else None
                )
                vc.append((r, frames, duration, aspect))
            vc.sort(key=lambda x: (x[2], x[0]["id"]))

            def greedy(fa, fb):
                pairs = []
                for i, a in enumerate(fa):
                    for j, b in enumerate(fb):
                        d = hamming(a, b)
                        if d <= o.hamming_threshold:
                            pairs.append((d, i, j))
                pairs.sort()
                used_a, used_b, n = set(), set(), 0
                for _, i, j in pairs:
                    if i in used_a or j in used_b:
                        continue
                    used_a.add(i); used_b.add(j); n += 1
                return n

            for i in range(len(vc)):
                _check_cancel(cancel_check)
                ra, fa, da, ara = vc[i]
                for j in range(i + 1, len(vc)):
                    if j % 1024 == 0:
                        _check_cancel(cancel_check)
                    rb, fb, dbv, arb = vc[j]
                    dd = abs(da - dbv) / max(da, dbv)
                    if dd > o.video_duration_tolerance:
                        break
                    if ara is not None and arb is not None:
                        if abs(ara - arb) / max(ara, arb) > o.max_aspect_ratio_difference:
                            continue
                    if _same_lineage(ra, rb):
                        report["excludedSameLineagePairs"] += 1
                        continue
                    matched = greedy(fa, fb)
                    if matched < o.min_video_frame_matches:
                        continue
                    left, right = (ra, rb) if ra["id"] < rb["id"] else (rb, ra)
                    report["videoSimilar"].append({
                        "a": files[left["id"]], "b": files[right["id"]],
                        "matchedKeyframes": matched,
                        "comparedFrames": max(len(fa), len(fb)),
                        "durationDifferenceRatio": round(dd, 5),
                        "algorithmVersion": report["keyframeAlgorithmVersion"],
                        "confidence": "candidate",
                    })
            report["videoSimilar"].sort(
                key=lambda p: (-p["matchedKeyframes"], p["a"]["fileId"], p["b"]["fileId"])
            )
        return report


def write_duplicate_report(report: dict, out_prefix: str) -> tuple[str, str]:
    """Write both JSON and CSV, accepting either a directory or a stem path."""
    if os.path.isdir(out_prefix) or out_prefix.endswith(("/", os.sep)):
        os.makedirs(out_prefix, exist_ok=True)
        json_path = os.path.join(out_prefix, "duplicates.json")
        csv_path = os.path.join(out_prefix, "duplicates.csv")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(out_prefix)), exist_ok=True)
        json_path = out_prefix + ".json"
        csv_path = out_prefix + ".csv"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    cols = ["kind", "groupId", "path", "otherPath", "size", "otherSize", "contentMd5",
            "otherMd5", "hammingDistance", "matchedKeyframes", "comparedFrames",
            "durationDifferenceRatio", "aspectRatioDifference", "reclaimableBytes",
            "algorithmVersion", "confidence", "state"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for gi, g in enumerate(report.get("exactGroups", [])):
            for i, fi in enumerate(g["files"]):
                w.writerow({"kind": "exact", "groupId": gi, "path": fi["fullPath"],
                            "size": fi["size"], "contentMd5": fi["contentMd5"],
                            "reclaimableBytes": g["reclaimableBytes"] if i else 0,
                            "confidence": "exact", "state": fi["state"]})
        for p in report.get("imageSimilar", []):
            w.writerow({"kind": "image_similar_candidate", "path": p["a"]["fullPath"],
                        "otherPath": p["b"]["fullPath"], "size": p["a"]["size"],
                        "otherSize": p["b"]["size"], "hammingDistance": p["hammingDistance"],
                        "aspectRatioDifference": p["aspectRatioDifference"],
                        "algorithmVersion": p["algorithmVersion"], "confidence": "candidate"})
        for p in report.get("videoSimilar", []):
            w.writerow({"kind": "video_similar_candidate", "path": p["a"]["fullPath"],
                        "otherPath": p["b"]["fullPath"], "size": p["a"]["size"],
                        "otherSize": p["b"]["size"], "matchedKeyframes": p["matchedKeyframes"],
                        "comparedFrames": p["comparedFrames"],
                        "durationDifferenceRatio": p["durationDifferenceRatio"],
                        "algorithmVersion": p["algorithmVersion"], "confidence": "candidate"})
    return json_path, csv_path
