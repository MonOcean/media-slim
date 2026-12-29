"""Journal reconciliation after a crash.

Only edits filesystem entries after checking the persisted intent and the current
filesystem: it never performs a new F8 delete on an existing target.
"""
from __future__ import annotations

import json
import os

from .core import path_policy
from .core.models import ErrorCodes, FileState
from .filelock import JobLockError, acquire_job_lock
from .store import JobStore, utcnow


def _recover_commit(store: JobStore, fs, item: dict, journal: dict, payload: dict) -> str:
    final = payload.get("final_output_path") or item["final_output_path"]
    temp = payload.get("temp_path")
    backup = payload.get("backup_path") if "backup_path" in payload else item.get("backup_path")
    out_size = journal.get("expected_output_size")
    out_digest = journal.get("expected_output_digest")
    proof = store.get_metadata_check(item["id"])
    proof_ok = bool(
        proof and int(proof.get("passed") or 0) == 1
        and (out_digest is None or proof.get("output_digest") == out_digest)
        and (not item.get("source_digest") or proof.get("source_digest") == item.get("source_digest"))
    )
    try:
        if (fs.exists(final) and (out_size is None or fs.entry(final).size == int(out_size))
                and proof_ok):
            store.update_item(item["id"], state=FileState.COMMITTED.value, output_size=out_size,
                              output_digest=out_digest, error_code=None, error_message=None)
            return f"任务 {item['job_id']} 文件 {item['relative_path']}：提交已完成，补记 COMMITTED"
    except OSError:
        pass

    # Not a completed commit (or no passed metadata proof). If the source was already
    # moved to .orig, undo the same-name final so the backup can be restored in place.
    if backup and fs.exists(backup) and not fs.exists(item["original_path"]):
        try:
            fs.rename_no_replace(backup, item["original_path"])
        except OSError:
            pass
    elif (backup and fs.exists(backup) and fs.exists(final)
          and path_policy.paths_equal(final, item["original_path"])):
        try:
            fs.delete_file(final)
            fs.rename_no_replace(backup, item["original_path"])
        except OSError:
            pass
    if temp and fs.exists(temp):
        try:
            fs.delete_file(temp)
        except OSError:
            pass
    if not fs.exists(item["original_path"]) and not fs.exists(item["final_output_path"]):
        store.update_item(item["id"], state=FileState.FAILED.value, error_code=ErrorCodes.SOURCE_MISSING,
                          error_message="崩溃恢复：源文件与提交输出均不存在，未自动清理")
        return f"任务 {item['job_id']} 文件 {item['relative_path']}：源文件缺失，保持失败状态"
    store.update_item(item["id"], state=FileState.FAILED.value,
                      error_code=ErrorCodes.INTERRUPTED_ROLLED_BACK,
                      error_message="崩溃恢复：提交未完成，已回滚并保留（或恢复）源文件")
    return f"任务 {item['job_id']} 文件 {item['relative_path']}：提交意图已对账，源文件保留"


def _recover_cleanup(store: JobStore, fs, item: dict, journal: dict, payload: dict) -> str:
    target = payload.get("cleanup_target_path") or item["cleanup_target_path"]
    trash_destination = payload.get("trash_destination")
    try:
        if trash_destination:
            expected_size = journal.get("expected_source_size")
            if not fs.exists(target):
                if fs.exists(trash_destination):
                    entry = fs.entry(trash_destination)
                    size_ok = (
                        not entry.is_dir
                        and (expected_size is None or entry.size == int(expected_size))
                    )
                    if size_ok and fs.exists(item["final_output_path"]):
                        store.update_item(item["id"], state=FileState.CLEANED.value,
                                          released_bytes=0, trash_path=trash_destination,
                                          error_code=None, error_message=None)
                        return (f"任务 {item['job_id']} 文件 {item['relative_path']}："
                                "已移入回收站，补记 CLEANED")
                    store.update_item(item["id"], state=FileState.FAILED.value,
                                      error_code=ErrorCodes.CLEANUP_VERIFICATION_FAILED,
                                      error_message="崩溃恢复：回收站文件或最终输出校验失败")
                    return (f"任务 {item['job_id']} 文件 {item['relative_path']}："
                            "回收站文件或最终输出校验失败")
                store.update_item(item["id"], state=FileState.FAILED.value,
                                  error_code=ErrorCodes.CLEANUP_VERIFICATION_FAILED,
                                  error_message="崩溃恢复：清理目标与回收站目标均不存在")
                return f"任务 {item['job_id']} 文件 {item['relative_path']}：清理目标与回收站目标均不存在"
            # Target still exists: recovery must NOT move/delete it automatically.
            store.update_item(item["id"], state=FileState.COMMITTED.value,
                              error_code=None, error_message=None)
            return (f"任务 {item['job_id']} 文件 {item['relative_path']}："
                    "清理未发生，回到 COMMITTED（不自动移动）")
        if not fs.exists(target):
            # The journal proves the intent was persisted; the target is gone and the
            # final output must exist. Account release once (journal is removed after).
            if fs.exists(item["final_output_path"]):
                store.update_item(item["id"], state=FileState.CLEANED.value,
                                  released_bytes=int(item["source_size"]),
                                  error_code=None, error_message=None)
                return f"任务 {item['job_id']} 文件 {item['relative_path']}：清理已完成，补记 CLEANED"
            store.update_item(item["id"], state=FileState.FAILED.value,
                              error_code=ErrorCodes.CLEANUP_VERIFICATION_FAILED,
                              error_message="崩溃恢复：清理目标已不存在但最终输出缺失")
            return f"任务 {item['job_id']} 文件 {item['relative_path']}：清理目标缺失且输出缺失"
        # Target still exists: recovery must NOT delete it automatically.
        store.update_item(item["id"], state=FileState.COMMITTED.value,
                          error_code=None, error_message=None)
        return f"任务 {item['job_id']} 文件 {item['relative_path']}：清理未发生，回到 COMMITTED（不自动删除）"
    except OSError as exc:
        store.update_item(item["id"], state=FileState.CLEANUP_FAILED.value,
                          error_code=ErrorCodes.CLEANUP_FAILED, error_message=f"恢复对账失败：{exc}")
        return f"任务 {item['job_id']} 文件 {item['relative_path']}：恢复失败：{exc}"


def _remove_app_temps(fs, directory: str) -> None:
    try:
        for entry in fs.iter_children(directory):
            if not entry.is_dir and path_policy.is_temp_file_name(entry.name):
                try:
                    fs.delete_file(entry.path)
                except OSError:
                    pass
    except OSError:
        pass


def recover_incomplete(store: JobStore, fs) -> list[str]:
    """Reconcile all persisted journal intents and un-stick RUNNING/CLEANING jobs.

    Returns human-readable messages; safe to call multiple times. It never starts a new
    cleanup delete and never modifies a source that a journal says was preserved.
    """
    messages: list[str] = []
    for journal in store.get_journals():
        item = store.get_item(journal["item_id"])
        if item is None:
            store.clear_journal(journal["item_id"])
            continue
        try:
            lock = acquire_job_lock(store.db_path, item["job_id"]).acquire()
        except JobLockError:
            messages.append(f"任务 {item['job_id']} 正被其他进程运行，跳过 journal 恢复对账")
            continue
        try:
            try:
                payload = json.loads(journal.get("payload_json") or "{}")
            except json.JSONDecodeError:
                payload = {}
            try:
                if journal["op"] == "commit":
                    messages.append(_recover_commit(store, fs, item, journal, payload))
                elif journal["op"] == "cleanup":
                    messages.append(_recover_cleanup(store, fs, item, journal, payload))
            except Exception as exc:
                # Keep the intent when reconciliation itself raised; clearing it here would
                # erase the only durable evidence for the next recovery attempt.
                messages.append(f"任务 {item['job_id']} 恢复异常：{exc}")
            else:
                store.clear_journal(journal["item_id"])
        finally:
            lock.release()

    # Jobs without an active worker but stuck in a non-terminal "running" state.
    for job in store.list_jobs(1000):
        if job["status"] not in ("RUNNING", "CLEANING"):
            continue
        try:
            lock = acquire_job_lock(store.db_path, job["id"]).acquire()
        except JobLockError:
            continue
        try:
            _recover_stuck_job(store, fs, job, messages)
        finally:
            lock.release()
    return messages


def _recover_stuck_job(store: JobStore, fs, job: dict, messages: list[str]) -> None:
    for it in store.get_items(job["id"]):
        try:
            state = FileState(it["state"])
        except ValueError:
            continue
        if state in (FileState.ENCODING, FileState.VERIFYING):
            _remove_app_temps(fs, os.path.dirname(it["original_path"]))
            store.update_item(it["id"], state=FileState.QUEUED.value, error_code=None, error_message=None)
        elif state == FileState.COMMITTING:
            store.update_item(it["id"], state=FileState.FAILED.value, error_code=ErrorCodes.COMMIT_UNKNOWN,
                              error_message="崩溃恢复：提交状态不明确，未自动清理")
        elif state == FileState.CLEANUP_PENDING:
            store.update_item(it["id"], state=FileState.COMMITTED.value,
                              error_code=None, error_message=None)
        elif state == FileState.CLEANING:
            target = it["cleanup_target_path"]
            try:
                if fs.exists(target):
                    store.update_item(it["id"], state=FileState.COMMITTED.value,
                                      error_code=None, error_message=None)
                elif str(job.get("cleanup") or "").strip().lower() == "trash":
                    trash_dest = None
                    try:
                        rel = path_policy.trash_relative_path(job["root_path"], target)
                        trash_dest = fs.normalize(
                            path_policy.get_trash_destination(job["root_path"], rel)
                        )
                    except ValueError:
                        trash_dest = None
                    dest_ok = False
                    if trash_dest and fs.exists(trash_dest):
                        dest_entry = fs.entry(trash_dest)
                        dest_ok = (not dest_entry.is_dir
                                   and dest_entry.size == int(it["source_size"]))
                    if dest_ok and fs.exists(it["final_output_path"]):
                        store.update_item(it["id"], state=FileState.CLEANED.value,
                                          released_bytes=0, trash_path=trash_dest,
                                          error_code=None, error_message=None)
                    else:
                        store.update_item(
                            it["id"], state=FileState.CLEANUP_FAILED.value,
                            error_code=ErrorCodes.CLEANUP_VERIFICATION_FAILED,
                            error_message="崩溃恢复：回收站目标缺失或校验失败，未自动移动源文件",
                        )
                elif fs.exists(it["final_output_path"]):
                    store.update_item(it["id"], state=FileState.CLEANED.value,
                                      released_bytes=int(it["source_size"]),
                                      error_code=None, error_message=None)
            except OSError:
                pass
    store.update_job(job["id"], status="PAUSED", finished_at=None,
                     error_message="上次运行中断，已恢复安全状态；可在历史任务中继续")
    messages.append(f"任务 {job['id']} 上次运行中断，已转为暂停；未自动开始新的清理")
