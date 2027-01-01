"""Local Flask UI for the Python MediaSlim implementation."""
from __future__ import annotations

import base64
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Any

from flask import Flask, jsonify, render_template, request, send_file

from .. import __version__, display_version
from .. import hardware
from ..app_paths import AppPaths
from ..core.models import FileState, JobStatus
from ..core.state_machine import file_state_label, job_status_label
from ..engine import (PreflightCancelled, create_and_prepare, run_job, run_jobs,
                      normalize_mode, normalize_cleanup,
                      baseline_for, set_metadata_policy)
from ..filelock import JobLockError, RootLockError
from ..oplog import configure_logging, get_logger
from ..platforms import create_filesystem
from ..store import JobStore, utcnow
from ..tools import ToolSet, discover_tools


def _bool(value: Any) -> bool:
    return bool(int(value)) if isinstance(value, (int, str)) else bool(value)


def _status_label(status: str) -> str:
    if status == "PAUSED":
        return "已暂停"
    try:
        return job_status_label(JobStatus(status))
    except Exception:
        return status


def _tone(status: str) -> str:
    if status == "COMPLETED":
        return "good"
    if status in ("PARTIAL", "PAUSED"):
        return "warn"
    if status == "FAILED":
        return "bad"
    if status in ("RUNNING", "CLEANING", "READY"):
        return "info"
    return "muted"


def _extract_summary_payload(summary: Any) -> dict:
    return {
        "rootPath": summary.root, "databasePath": summary.database_path,
        "scope": summary.scope, "filesSeen": summary.files_seen,
        "computed": summary.computed, "unchanged": summary.unchanged,
        "failed": summary.failed, "missing": summary.missing, "reused": summary.reused,
        "donorDatabases": summary.donor_databases,
        "errors": summary.errors[:20],
    }


class Runtime:
    def __init__(self, paths: AppPaths):
        self.paths = paths
        self.logger = configure_logging(paths.logs)
        self.store = JobStore(paths.jobs_db)
        self.fs = create_filesystem()
        self.tools: ToolSet = discover_tools()
        self.active: dict[str, threading.Thread] = {}
        self.lock = threading.Lock()
        self.batch_threads: list[threading.Thread] = []
        self.extract_tasks: dict[str, dict] = {}
        self.prepare_tasks: dict[str, dict] = {}
        self.duplicate_tasks: dict[str, dict] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self.recovery_messages: list[str] = []
        try:
            from ..sample import cleanup_sample_cache
            cleanup_sample_cache(self.paths)
        except Exception:
            pass
        self.recovery_job_ids: list[str] = []
        try:
            from ..recovery import recover_incomplete
            self.recovery_messages = recover_incomplete(self.store, self.fs)
        except Exception as exc:
            self.recovery_messages = [f"崩溃恢复检查失败：{exc}"]
        for message in self.recovery_messages:
            for job_id in re.findall(r"任务\s+([0-9A-Za-z_-]+)", str(message)):
                if job_id not in self.recovery_job_ids:
                    self.recovery_job_ids.append(job_id)

    # ---------- job serialization ----------
    def job_dict(self, job: dict) -> dict:
        d = dict(job)
        for k in ("adaptive", "extract", "pause_requested", "cancel_requested", "allow_metadata_loss"):
            d[k] = _bool(d.get(k))
        d["status"] = str(d.get("status") or "DRAFT")
        d["status_label"] = _status_label(d["status"])
        d["tone"] = _tone(d["status"])
        d["mode_label"] = "图片 → WebP" if d.get("mode") == "image" else "视频 → HEVC"
        d["min_saving_percent"] = round(float(d.get("min_saving_ratio") or 0.10) * 100, 4)
        d["video_encoder"] = d.get("video_encoder") or "software"
        d["video_encoder_label"] = "硬件加速" if d["video_encoder"] == "hardware" else "软件 x265"
        d["cleanup_label"] = {
            "after": "转换结束后统一清理",
            "oncommit": "成功后立即清理",
            "keep": "仅转换，保留源文件",
            "trash": "转换结束后移入回收站",
        }.get(d.get("cleanup"), d.get("cleanup"))
        return d

    def job_summary(self, job: dict) -> dict:
        d = self.job_dict(job)
        c = self.store.counts(job["id"])
        d["counts"] = c
        d["total"] = c["total"]
        d["progress"] = self.progress(job["id"], c)
        return d

    def progress(self, job_id: str, counts: dict | None = None) -> int:
        c = counts or self.store.counts(job_id)
        if not c["total"]:
            return 100 if c.get("by_state") is None else 0
        unresolved = sum(c["by_state"].get(s, 0) for s in (
            "QUEUED", "ENCODING", "VERIFYING", "COMMITTING", "CLEANUP_PENDING", "CLEANING"
        ))
        partial = self.store.encoding_progress_total(job_id)
        score = 100.0 * (c["total"] - unresolved) / c["total"] + partial / c["total"]
        return max(0, min(100, round(score)))

    def item_dict(self, item: dict) -> dict:
        d = dict(item)
        try:
            d["state_label"] = file_state_label(FileState(item["state"]))
        except Exception:
            d["state_label"] = str(item.get("state"))
        if item.get("state") == "CLEANED" and item.get("trash_path"):
            d["state_label"] = "已移入回收站"
        d["file_name"] = os.path.basename(item.get("original_path") or "")
        d["encode_progress"] = round(float(item.get("encode_progress") or 0.0), 1)
        d["tone"] = {
            "CLEANED": "good", "COMMITTED": "good", "SKIPPED": "warn",
            "FAILED": "bad", "CLEANUP_FAILED": "bad", "CANCELLED": "muted",
            "ENCODING": "info", "VERIFYING": "info", "COMMITTING": "info",
            "CLEANING": "info", "CLEANUP_PENDING": "info", "QUEUED": "muted",
        }.get(item["state"], "muted")
        return d

    def detail(self, job_id: str) -> dict | None:
        job = self.store.get_job(job_id)
        if job is None:
            return None
        out_job = self.job_dict(job)
        counts = self.store.counts(job_id)
        items = [self.item_dict(i) for i in self.store.get_recent_items(job_id, 200)]
        failed_items = [self.item_dict(i) for i in self.store.get_failed_items(job_id, 100)]
        pf = None
        if job.get("preflight_json"):
            try:
                pf = json.loads(job["preflight_json"])
            except json.JSONDecodeError:
                pf = None
        return {
            "job": out_job, "counts": counts, "items": items,
            "failed_items": failed_items,
            "preflight": pf, "progress": self.progress(job_id, counts),
            "tools": self.tools.to_dict(), "data_dir": self.paths.root,
            "fallback_notice": self.paths.notice,
        }

    def start_prepare(self, params: dict) -> str:
        from ..engine import create_and_prepare

        task_id = uuid.uuid4().hex
        cancel_event = threading.Event()
        task: dict[str, Any] = {
            "taskId": task_id,
            "status": "running",
            "phase": "scan",
            "completed": 0,
            "total": 0,
            "percent": 0.0,
            "currentPath": "",
            "message": "",
            "error": None,
            "result": None,
            "cancelRequested": False,
            "startedAt": utcnow(),
            "finishedAt": None,
        }
        with self.lock:
            self.prepare_tasks[task_id] = task
            self.cancel_events[task_id] = cancel_event
            finished = [
                tid for tid, item in self.prepare_tasks.items()
                if item.get("status") != "running"
            ]
            for tid in finished[:-10]:
                self.prepare_tasks.pop(tid, None)

        def on_progress(info: dict) -> None:
            with self.lock:
                task["phase"] = str(info.get("phase") or task.get("phase") or "")
                task["completed"] = int(info.get("completed") or 0)
                task["total"] = int(info.get("total") or 0)
                task["percent"] = float(info.get("percent") or 0.0)
                task["currentPath"] = str(info.get("currentPath") or "")
                task["message"] = str(info.get("message") or "")

        def worker() -> None:
            try:
                job = create_and_prepare(
                    self.store, self.fs, self.tools,
                    progress_callback=on_progress,
                    cancel_check=cancel_event.is_set,
                    **params,
                )
                result = self.detail(job["id"])
                with self.lock:
                    task.update(status="completed", phase="done", percent=100.0,
                                result=result, finishedAt=utcnow())
            except PreflightCancelled:
                with self.lock:
                    task.update(status="cancelled", phase="cancelled",
                                error=None, result=None, finishedAt=utcnow())
            except Exception as exc:
                self.logger.exception("预检任务失败 task=%s", task_id)
                with self.lock:
                    task.update(status="failed", error=str(exc), finishedAt=utcnow())
            finally:
                with self.lock:
                    self.cancel_events.pop(task_id, None)

        threading.Thread(
            target=worker, daemon=True, name=f"mediaslim-prepare-{task_id[:8]}"
        ).start()
        return task_id

    def prepare_status(self, task_id: str) -> dict | None:
        with self.lock:
            task = self.prepare_tasks.get(task_id)
            return dict(task) if task is not None else None

    def cancel_prepare(self, task_id: str) -> dict | None:
        with self.lock:
            task = self.prepare_tasks.get(task_id)
            if task is None:
                return None
            event = self.cancel_events.get(task_id)
            if event is not None and task.get("status") == "running":
                event.set()
                task["cancelRequested"] = True
            return dict(task)

    def start_extract_features(self, root: str, scope: str, concurrency: int) -> str:
        from ..features import FeatureOperationCancelled, extract_features

        task_id = uuid.uuid4().hex
        cancel_event = threading.Event()
        task: dict[str, Any] = {
            "taskId": task_id,
            "status": "running",
            "phase": "scan",
            "completed": 0,
            "total": 0,
            "percent": 0.0,
            "currentPath": "",
            "error": None,
            "result": None,
            "cancelRequested": False,
            "startedAt": utcnow(),
            "finishedAt": None,
        }
        with self.lock:
            self.extract_tasks[task_id] = task
            self.cancel_events[task_id] = cancel_event
            finished = [
                tid for tid, item in self.extract_tasks.items()
                if item.get("status") != "running"
            ]
            for tid in finished[:-10]:
                self.extract_tasks.pop(tid, None)

        def on_progress(info: dict) -> None:
            with self.lock:
                task["phase"] = str(info.get("phase") or task.get("phase") or "")
                task["completed"] = int(info.get("completed") or 0)
                task["total"] = int(info.get("total") or 0)
                task["percent"] = float(info.get("percent") or 0.0)
                task["currentPath"] = str(info.get("currentPath") or "")

        def worker() -> None:
            try:
                summary = extract_features(
                    self.fs, self.tools, root, scope,
                    concurrency=concurrency, progress_callback=on_progress,
                    cancel_check=cancel_event.is_set,
                    lock_db_path=self.store.db_path,
                )
                payload = _extract_summary_payload(summary)
                with self.lock:
                    task.update(status="completed", phase="done", percent=100.0,
                                result=payload, finishedAt=utcnow())
            except FeatureOperationCancelled:
                with self.lock:
                    task.update(status="cancelled", phase="cancelled",
                                error=None, finishedAt=utcnow())
            except Exception as exc:
                self.logger.exception("特征提取失败 task=%s root=%s", task_id, root)
                with self.lock:
                    task.update(status="failed", error=str(exc), finishedAt=utcnow())
            finally:
                with self.lock:
                    self.cancel_events.pop(task_id, None)

        threading.Thread(
            target=worker, daemon=True, name=f"mediaslim-extract-{task_id[:8]}"
        ).start()
        return task_id

    def extract_status(self, task_id: str) -> dict | None:
        with self.lock:
            task = self.extract_tasks.get(task_id)
            return dict(task) if task is not None else None

    def cancel_extract(self, task_id: str) -> dict | None:
        with self.lock:
            task = self.extract_tasks.get(task_id)
            if task is None:
                return None
            event = self.cancel_events.get(task_id)
            if event is not None and task.get("status") == "running":
                event.set()
                task["cancelRequested"] = True
            return dict(task)

    def start_duplicate_analysis(self, root: str, threshold: int) -> str:
        from ..features import (
            DuplicateOptions, FeatureOperationCancelled, analyze_duplicates,
        )

        task_id = uuid.uuid4().hex
        cancel_event = threading.Event()
        task: dict[str, Any] = {
            "taskId": task_id,
            "status": "running",
            "phase": "analyze",
            "error": None,
            "result": None,
            "cancelRequested": False,
            "startedAt": utcnow(),
            "finishedAt": None,
        }
        with self.lock:
            self.duplicate_tasks[task_id] = task
            self.cancel_events[task_id] = cancel_event
            finished = [
                tid for tid, item in self.duplicate_tasks.items()
                if item.get("status") != "running"
            ]
            for tid in finished[:-10]:
                self.duplicate_tasks.pop(tid, None)

        def worker() -> None:
            try:
                report = analyze_duplicates(
                    root, DuplicateOptions(hamming_threshold=threshold),
                    cancel_check=cancel_event.is_set,
                    lock_db_path=self.store.db_path,
                )
                with self.lock:
                    task.update(status="completed", phase="done", result=report,
                                finishedAt=utcnow())
            except FeatureOperationCancelled:
                with self.lock:
                    task.update(status="cancelled", phase="cancelled",
                                error=None, finishedAt=utcnow())
            except Exception as exc:
                self.logger.exception("重复分析失败 task=%s root=%s", task_id, root)
                with self.lock:
                    task.update(status="failed", error=str(exc), finishedAt=utcnow())
            finally:
                with self.lock:
                    self.cancel_events.pop(task_id, None)

        threading.Thread(
            target=worker, daemon=True, name=f"mediaslim-duplicates-{task_id[:8]}"
        ).start()
        return task_id

    def duplicate_status(self, task_id: str) -> dict | None:
        with self.lock:
            task = self.duplicate_tasks.get(task_id)
            return dict(task) if task is not None else None

    def cancel_duplicate_analysis(self, task_id: str) -> dict | None:
        with self.lock:
            task = self.duplicate_tasks.get(task_id)
            if task is None:
                return None
            event = self.cancel_events.get(task_id)
            if event is not None and task.get("status") == "running":
                event.set()
                task["cancelRequested"] = True
            return dict(task)

    def _worker(self, job_id: str) -> None:
        try:
            run_job(self.store, self.fs, self.tools, job_id)
        except JobLockError as exc:
            # Another process/operation already owns this job/root; keep READY with a
            # clear message instead of reporting a false failure.
            self.logger.info("任务未启动（锁冲突） job=%s: %s", job_id, exc)
            self.store.update_job(job_id, status="READY", error_message=str(exc))
        except Exception as exc:  # keep a failure visible in history instead of an unhandled thread
            self.logger.exception("任务 worker 异常 job=%s", job_id)
            self.store.update_job(job_id, status="FAILED", finished_at=utcnow(),
                                  error_message=f"运行失败：{exc}")
        finally:
            with self.lock:
                self.active.pop(job_id, None)

    def start(self, job_id: str) -> tuple[dict | None, str | None]:
        job = self.store.get_job(job_id)
        if job is None:
            return None, "任务不存在"
        if job["status"] not in ("READY", "PAUSED"):
            return self.detail(job_id), "当前状态不能开始"
        pf = {}
        if job.get("preflight_json"):
            try:
                pf = json.loads(job["preflight_json"])
            except json.JSONDecodeError:
                pf = {}
        if not pf.get("passed"):
            return self.detail(job_id), "预检尚未通过"
        with self.lock:
            t = self.active.get(job_id)
            if t is not None and t.is_alive():
                return self.detail(job_id), None
            if job["status"] == "PAUSED" or job.get("pause_requested"):
                self.store.update_job(job_id, pause_requested=False)
            # Mark RUNNING before returning the response: the browser polls on this status,
            # and the worker thread can take a moment to enter run_job.
            self.store.update_job(job_id, error_message=None, status="RUNNING",
                                  started_at=job.get("started_at") or utcnow(), finished_at=None)
            t = threading.Thread(target=self._worker, args=(job_id,), daemon=True, name=f"mediaslim-{job_id}")
            self.active[job_id] = t
            t.start()
        return self.detail(job_id), None

    def start_many(self, job_ids: list[str], parallel: int = 2) -> list[str]:
        """Start READY/PAUSED jobs through one bounded run-jobs batch thread."""
        with self.lock:
            valid = []
            for jid in dict.fromkeys(job_ids):
                job = self.store.get_job(jid)
                if job is None or job["status"] not in ("READY", "PAUSED"):
                    continue
                if job["status"] == "PAUSED":
                    self.store.set_pause(jid, False)
                if job["status"] == "READY":
                    pf = json.loads(job.get("preflight_json") or "{}")
                    if not pf.get("passed"):
                        continue
                self.store.update_job(jid, status="RUNNING", started_at=job.get("started_at") or utcnow(),
                                      finished_at=None, error_message=None)
                valid.append(jid)
            if not valid:
                return []

            def batch() -> None:
                try:
                    results = run_jobs(self.store, self.fs, self.tools, valid, parallel)
                    for res in results or []:
                        if not res.get("error"):
                            continue
                        jid = str(res.get("jobId") or "")
                        job = self.store.get_job(jid) if jid else None
                        if not job or job["status"] not in ("RUNNING", "CLEANING"):
                            continue
                        if res.get("lock_error"):
                            self.store.update_job(jid, status="READY",
                                                  error_message=str(res["error"]))
                        else:
                            self.store.update_job(
                                jid, status="FAILED", finished_at=utcnow(),
                                error_message=f"批量运行失败：{res['error']}",
                            )
                except Exception as exc:
                    self.logger.exception("批量运行异常: %s", exc)
                    for jid in valid:
                        j = self.store.get_job(jid)
                        if j and j["status"] in ("RUNNING", "CLEANING"):
                            self.store.update_job(jid, status="FAILED", finished_at=utcnow(),
                                                  error_message=f"批量运行失败：{exc}")
                finally:
                    current = threading.current_thread()
                    with self.lock:
                        for jid in valid:
                            if self.active.get(jid) is current:
                                self.active.pop(jid, None)
                        try:
                            self.batch_threads.remove(current)
                        except ValueError:
                            pass

            t = threading.Thread(target=batch, daemon=True, name="mediaslim-batch")
            self.batch_threads.append(t)
            for jid in valid:
                self.active[jid] = t
            t.start()
        return valid


_TK_FOLDER_SCRIPT = (
    "import base64, sys\n"
    "import tkinter as tk\n"
    "from tkinter import filedialog\n"
    "root = tk.Tk()\n"
    "root.withdraw()\n"
    "try:\n"
    "    root.attributes('-topmost', True)\n"
    "except Exception:\n"
    "    pass\n"
    "root.update()\n"
    "path = filedialog.askdirectory(parent=root, title='选择目录', mustexist=True)\n"
    "root.destroy()\n"
    "if path:\n"
    "    sys.stdout.write(base64.b64encode(path.encode('utf-8')).decode('ascii'))\n"
)


def _decode_picker_output(data: bytes | None) -> str | None:
    encoded = (data or b"").decode("ascii", "ignore").strip()
    if not encoded:
        return None
    try:
        return base64.b64decode(encoded).decode("utf-8", "replace").strip() or None
    except Exception as exc:
        raise RuntimeError(f"无法解析文件夹选择结果：{exc}") from exc


def _pick_folder_windows_tkinter() -> str | None:
    r = subprocess.run(
        [sys.executable, "-c", _TK_FOLDER_SCRIPT],
        capture_output=True, timeout=900,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(msg[:400] or "Tkinter 文件夹选择器不可用")
    return _decode_picker_output(r.stdout)


def _pick_folder_windows_powershell() -> str | None:
    script = (
        "$ErrorActionPreference='Stop'; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d=New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$d.Description='选择目录'; "
        "$d.ShowNewFolderButton=$true; "
        "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){ "
        "[Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($d.SelectedPath)) }"
    )
    r = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
        capture_output=True, timeout=900,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(msg[:400] or "无法打开文件夹选择器")
    return _decode_picker_output(r.stdout)


def _pick_folder() -> str | None:
    if sys.platform == "darwin":
        script = 'POSIX path of (choose folder with prompt "选择要处理的目录")'
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip()
            if "-128" in msg or "User canceled" in msg:
                return None
            raise RuntimeError(msg[:400] or "无法打开文件夹选择器")
        p = (r.stdout or "").strip()
        if not p:
            return None
        return p.rstrip("/") or "/"
    if sys.platform == "win32":
        if not getattr(sys, "frozen", False):
            try:
                return _pick_folder_windows_tkinter()
            except Exception:
                pass
        return _pick_folder_windows_powershell()
    return None

def _open_folder_in_file_manager(path: str) -> None:
    path = os.path.abspath(path)
    if sys.platform == "darwin":
        cmd = ["open", path]
        kwargs = {}
    elif sys.platform == "win32":
        cmd = ["explorer", os.path.normpath(path)]
        kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    else:
        raise RuntimeError("MediaSlim 仅支持 Windows 和 macOS。")
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)


def _parse_prepare_params(body: dict) -> dict:
    root = str(body.get("root_path") or "").strip()
    if not root:
        raise ValueError("请先选择目录")
    mode = normalize_mode(body.get("mode") or "image")
    cleanup = normalize_cleanup(body.get("cleanup") or "after")
    preset = str(body.get("preset") or "lossless")
    baseline = body.get("baseline")
    baseline = baseline_for(
        mode, preset, int(baseline) if baseline is not None and baseline != "" else None
    )
    adaptive = bool(body.get("adaptive", True))
    raw_concurrency = body.get("concurrency")
    concurrency = None if raw_concurrency in (None, "") else int(raw_concurrency)
    video_encoder = str(body.get("video_encoder") or "software")
    allow_metadata_loss = bool(body.get("allow_metadata_loss", True))
    raw_min_saving = body.get("min_saving_percent", 10)
    min_saving_percent = float(raw_min_saving)
    if not 0.0 <= min_saving_percent <= 100.0:
        raise ValueError("最小节省比例必须在 0–100 之间")
    x265_preset = body.get("x265_preset")
    return {
        "root": root,
        "mode": mode,
        "cleanup": cleanup,
        "preset": preset,
        "baseline": baseline,
        "adaptive": adaptive,
        "concurrency": concurrency,
        "allow_metadata_loss": allow_metadata_loss,
        "min_saving_ratio": min_saving_percent / 100.0,
        "x265_preset": x265_preset,
        "video_encoder": video_encoder,
    }


def create_app(paths: AppPaths | Runtime | None = None) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    if isinstance(paths, Runtime):
        runtime = paths
    else:
        runtime = Runtime(paths or _runtime_paths())
    app.config["MEDIASLIM_RUNTIME"] = runtime
    app.config["JSON_AS_ASCII"] = False

    def rt() -> Runtime:
        return app.config["MEDIASLIM_RUNTIME"]

    @app.after_request
    def _no_cache(response):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    @app.get("/")
    def index():
        return render_template("index.html", app_version=display_version())

    @app.get("/api/bootstrap")
    def api_bootstrap():
        r = rt()
        jobs = [r.job_summary(j) for j in r.store.list_jobs(30)]
        running = next((j for j in jobs if j["status"] in ("RUNNING", "CLEANING")), None)
        recovered = None
        if running is None:
            for job_id in r.recovery_job_ids:
                candidate = next((j for j in jobs if j["id"] == job_id), None)
                if candidate and candidate["status"] in ("PAUSED", "READY"):
                    recovered = candidate
                    break
        return jsonify({
            "version": __version__,
            "display_version": display_version(),
            "tools": r.tools.to_dict(),
            "hardware": hardware.detect_hardware(r.tools).to_dict(),
            "data_dir": r.paths.root,
            "fallback_notice": r.paths.notice,
            "jobs": jobs,
            "active_job_id": running["id"] if running else (recovered["id"] if recovered else None),
            "recovery_messages": r.recovery_messages,
            "recovery_job_ids": r.recovery_job_ids,
        })

    @app.get("/api/tools")
    def api_tools():
        from ..tools import tool_versions
        r = rt()
        return jsonify({
            "tools": r.tools.to_dict(),
            "versions": tool_versions(r.tools),
            "hardware": hardware.detect_hardware(r.tools).to_dict(),
        })

    @app.get("/api/jobs")
    def api_jobs():
        r = rt()
        return jsonify({"jobs": [r.job_summary(j) for j in r.store.list_jobs(100)]})

    @app.get("/api/jobs/<job_id>")
    def api_job(job_id: str):
        d = rt().detail(job_id)
        if d is None:
            return jsonify({"error": "任务不存在"}), 404
        return jsonify(d)

    @app.post("/api/prepare")
    def api_prepare():
        body = request.get_json(silent=True) or {}
        root = str(body.get("root_path") or "").strip()
        if not root:
            return jsonify({"error": "请先选择目录"}), 400
        try:
            params = _parse_prepare_params(body)
            if bool(body.get("async")):
                task_id = rt().start_prepare(params)
                return jsonify({"taskId": task_id, "status": "running", "percent": 0.0}), 202
            job = create_and_prepare(rt().store, rt().fs, rt().tools, **params)
            return jsonify(rt().detail(job["id"]))
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.get("/api/prepare/status/<task_id>")
    def api_prepare_status(task_id: str):
        task = rt().prepare_status(task_id)
        if task is None:
            return jsonify({"error": "预检任务不存在"}), 404
        return jsonify(task)

    @app.post("/api/prepare/cancel/<task_id>")
    def api_prepare_cancel(task_id: str):
        task = rt().cancel_prepare(task_id)
        if task is None:
            return jsonify({"error": "预检任务不存在"}), 404
        return jsonify(task)

    @app.post("/api/jobs/<job_id>/metadata-policy")
    def api_metadata_policy(job_id: str):
        r = rt()
        body = request.get_json(silent=True) or {}
        if "allow" not in body or not isinstance(body.get("allow"), bool):
            return jsonify({"error": "allow 必须是布尔值"}), 400
        if r.store.get_job(job_id) is None:
            return jsonify({"error": "任务不存在"}), 404
        try:
            set_metadata_policy(r.store, job_id, bool(body.get("allow")))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(r.detail(job_id))

    @app.post("/api/jobs/<job_id>/start")
    def api_start(job_id: str):
        detail, err = rt().start(job_id)
        if detail is None:
            return jsonify({"error": err or "任务不存在"}), 404
        if err:
            return jsonify({"error": err, "detail": detail}), 409
        return jsonify(detail)

    @app.post("/api/jobs/<job_id>/pause")
    def api_pause(job_id: str):
        r = rt()
        job = r.store.get_job(job_id)
        if job is None:
            return jsonify({"error": "任务不存在"}), 404
        if job["status"] in ("RUNNING", "CLEANING"):
            r.store.set_pause(job_id, True)
        return jsonify(r.detail(job_id))

    @app.post("/api/jobs/<job_id>/resume")
    def api_resume(job_id: str):
        r = rt()
        job = r.store.get_job(job_id)
        if job is None:
            return jsonify({"error": "任务不存在"}), 404
        if job["status"] != "PAUSED":
            detail, err = r.start(job_id)
        else:
            r.store.set_pause(job_id, False)
            detail, err = r.start(job_id)
        if detail is None:
            return jsonify({"error": err or "任务不存在"}), 404
        if err:
            return jsonify({"error": err, "detail": detail}), 409
        return jsonify(detail)

    @app.post("/api/jobs/<job_id>/cancel")
    def api_cancel(job_id: str):
        r = rt()
        job = r.store.get_job(job_id)
        if job is None:
            return jsonify({"error": "任务不存在"}), 404
        with r.lock:
            current = r.store.get_job(job_id) or job
            if current["status"] in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED"):
                return jsonify(r.detail(job_id))
            t = r.active.get(job_id)
            if (t is not None and t.is_alive()) or current["status"] in (
                "RUNNING", "CLEANING", "PREFLIGHTING",
            ):
                r.store.set_cancel(job_id, True)
            else:
                r.store.update_job(job_id, status="CANCELLED", finished_at=utcnow())
        return jsonify(r.detail(job_id))

    @app.post("/api/jobs/run-many")
    def api_run_many():
        r = rt()
        body = request.get_json(silent=True) or {}
        ids = body.get("job_ids") or []
        if not isinstance(ids, list) or not ids:
            return jsonify({"error": "job_ids 不能为空"}), 400
        try:
            parallel = max(1, min(16, int(body.get("parallel", 2))))
        except (TypeError, ValueError):
            parallel = 2
        started = r.start_many([str(x) for x in ids], parallel)
        if not started:
            return jsonify({"error": "没有可运行的待开始 / 已暂停任务"}), 400
        return jsonify({"jobIds": started, "parallel": parallel})

    @app.get("/api/pick-folder")
    def api_pick_folder():
        try:
            return jsonify({"path": _pick_folder()})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/features/extract")
    def api_features_extract():
        body = request.get_json(silent=True) or {}
        root = str(body.get("root_path") or "").strip()
        scope = str(body.get("mode") or "both")
        if not root:
            return jsonify({"error": "请先选择目录"}), 400
        if scope not in ("image", "video", "both"):
            return jsonify({"error": "mode 必须是 image / video / both"}), 400
        try:
            concurrency = int(body.get("concurrency", 8))
            if not 1 <= concurrency <= 16:
                raise ValueError("concurrency 必须是 1–16 的整数")
            if bool(body.get("async")):
                if not rt().fs.is_dir(rt().fs.normalize(root)):
                    raise ValueError(f"源目录不存在：{root}")
                task_id = rt().start_extract_features(root, scope, concurrency)
                return jsonify({"taskId": task_id, "status": "running", "percent": 0.0}), 202
            from ..features import extract_features
            summary = extract_features(
                rt().fs, rt().tools, root, scope, concurrency=concurrency,
                lock_db_path=rt().store.db_path,
            )
            return jsonify(_extract_summary_payload(summary))
        except RootLockError as exc:
            return jsonify({"error": str(exc)}), 409
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.get("/api/features/extract/status/<task_id>")
    def api_features_extract_status(task_id: str):
        task = rt().extract_status(task_id)
        if task is None:
            return jsonify({"error": "特征提取任务不存在"}), 404
        return jsonify(task)

    @app.post("/api/features/extract/cancel/<task_id>")
    def api_features_extract_cancel(task_id: str):
        task = rt().cancel_extract(task_id)
        if task is None:
            return jsonify({"error": "特征提取任务不存在"}), 404
        return jsonify(task)

    @app.post("/api/samples")
    def api_samples_create():
        r = rt()
        body = request.get_json(silent=True) or {}
        root = str(body.get("root_path") or "").strip()
        if not root:
            return jsonify({"error": "请先选择目录"}), 400
        try:
            mode = normalize_mode(body.get("mode") or "image")
            preset = str(body.get("preset") or "lossless")
            raw_baseline = body.get("baseline")
            baseline = baseline_for(
                mode, preset,
                int(raw_baseline) if raw_baseline not in (None, "") else None,
            )
            adaptive = bool(body.get("adaptive", True))
            video_encoder = str(body.get("video_encoder") or "software")
            x265_preset = body.get("x265_preset")
            from ..sample import create_sample
            result = create_sample(r.paths, r.fs, r.tools, root, mode, preset,
                                   baseline, adaptive, video_encoder=video_encoder,
                                   x265_preset=x265_preset)
            return jsonify(dataclasses.asdict(result))
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.get("/api/samples/<sample_id>")
    def api_sample_get(sample_id: str):
        try:
            from ..sample import load_sample
            return jsonify(dataclasses.asdict(load_sample(rt().paths, sample_id)))
        except (ValueError, OSError):
            return jsonify({"error": "试样不存在"}), 404

    @app.get("/api/samples/<sample_id>/file/<name>")
    def api_sample_file(sample_id: str, name: str):
        try:
            from ..sample import sample_file_path
            path = sample_file_path(rt().paths, sample_id, name)
            if not os.path.isfile(path):
                raise FileNotFoundError(path)
            return send_file(path, conditional=True, max_age=0)
        except (ValueError, OSError):
            return jsonify({"error": "试样文件不存在"}), 404

    @app.post("/api/open-folder")
    def api_open_folder():
        body = request.get_json(silent=True) or {}
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            return jsonify({"error": "缺少目录路径"}), 400
        path = rt().fs.normalize(raw_path)
        if not rt().fs.is_dir(path):
            return jsonify({"error": "目录不存在或不是有效目录"}), 400
        try:
            _open_folder_in_file_manager(path)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"opened": True, "path": path})

    @app.get("/api/duplicates")
    def api_duplicates():
        root = str(request.args.get("root_path") or "").strip()
        if not root:
            return jsonify({"error": "请先选择目录"}), 400
        try:
            threshold = int(request.args.get("threshold", "8"))
            from ..features import DuplicateOptions, analyze_duplicates
            report = analyze_duplicates(
                root, DuplicateOptions(hamming_threshold=threshold),
                lock_db_path=rt().store.db_path,
            )
            return jsonify(report)
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc), "needs_extract": True}), 400
        except RootLockError as exc:
            return jsonify({"error": str(exc)}), 409
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/duplicates/start")
    def api_duplicates_start():
        body = request.get_json(silent=True) or {}
        root = str(body.get("root_path") or "").strip()
        if not root:
            return jsonify({"error": "请先选择目录"}), 400
        try:
            threshold = int(body.get("threshold", 8))
            if not 0 <= threshold <= 64:
                raise ValueError("pHash 阈值必须在 0–64 之间")
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        r = rt()
        try:
            task_id = r.start_duplicate_analysis(root, threshold)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"taskId": task_id, "status": "running"}), 202

    @app.get("/api/duplicates/status/<task_id>")
    def api_duplicates_status(task_id: str):
        task = rt().duplicate_status(task_id)
        if task is None:
            return jsonify({"error": "重复分析任务不存在"}), 404
        return jsonify(task)

    @app.post("/api/duplicates/cancel/<task_id>")
    def api_duplicates_cancel(task_id: str):
        task = rt().cancel_duplicate_analysis(task_id)
        if task is None:
            return jsonify({"error": "重复分析任务不存在"}), 404
        return jsonify(task)

    return app


def _runtime_paths() -> AppPaths:
    from ..app_paths import resolve_data_paths
    return resolve_data_paths()


def find_free_port(start: int = 8765) -> int:
    import socket
    for port in range(start, start + 100):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    return start


def serve(paths: AppPaths | None = None, *, open_browser: bool = True, port: int | None = None) -> None:
    """Run the local UI (blocking)."""
    if paths is None:
        paths = _runtime_paths()
    logger = configure_logging(paths.logs)
    logger.info("启动本地界面服务 data_dir=%s", paths.root)
    app = create_app(paths)
    port = port or find_free_port(8765)
    url = f"http://127.0.0.1:{port}/"
    if open_browser:
        threading.Timer(0.7, lambda: __import__("webbrowser").open(url)).start()
    def emit(message: str) -> None:
        try:
            print(message, flush=True)
        except Exception:
            pass
    emit(f"MediaSlim 本地界面：{url}")
    emit("关闭此终端或按 Ctrl+C 退出。")
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False, threaded=True)
