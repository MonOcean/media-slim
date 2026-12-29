from __future__ import annotations

import json

from mediaslim.app_paths import AppPaths
from mediaslim.core.models import ErrorCodes
from mediaslim.platforms import create_filesystem
from mediaslim.recovery import recover_incomplete
from mediaslim.store import JobStore


def _setup(tmp_path):
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    store = JobStore(paths.jobs_db)
    job = store.create_job(str(tmp_path), "image", "after", "general", 82, True, False, 1)
    return store, job


def _add_item(store, job, original, final, backup=None, cleanup=None, state="CLEANING"):
    store.add_items(job["id"], [{
        "relative_path": original.name, "original_path": str(original),
        "final_output_path": str(final), "backup_path": str(backup) if backup else None,
        "cleanup_target_path": str(cleanup or original), "kind": "JPEG",
        "source_size": original.stat().st_size if original.exists() else 100,
        "source_mtime_ns": original.stat().st_mtime_ns if original.exists() else 1,
        "state": state,
    }])
    return store.get_items(job["id"])[0]


def test_cleanup_journal_after_delete_is_reconciled_once(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    final = tmp_path / "a.webp"
    final.write_bytes(b"output")
    item = _add_item(store, job, original, final, state="CLEANING")
    # Simulate the crash just after the deletion.
    store.save_journal(item["id"], "cleanup", "F8_INTENT", 100, 1, 6, "d",
                       {"cleanup_target_path": str(original), "final_output_path": str(final)})
    messages = recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "CLEANED"
    assert it["released_bytes"] == 100
    assert store.get_journals() == []
    assert any("清理已完成" in m for m in messages)
    # Idempotent: another recovery must not add released bytes again.
    recover_incomplete(store, fs)
    assert store.get_item(item["id"])["released_bytes"] == 100


def test_cleanup_journal_with_existing_target_never_deletes_it(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    original.write_bytes(b"source")
    final = tmp_path / "a.webp"
    final.write_bytes(b"output")
    item = _add_item(store, job, original, final, state="CLEANING")
    store.save_journal(item["id"], "cleanup", "F8_INTENT", original.stat().st_size,
                       original.stat().st_mtime_ns, 6, "d",
                       {"cleanup_target_path": str(original), "final_output_path": str(final)})
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert original.exists(), "recovery must not perform a new F8 delete"
    assert it["state"] == "COMMITTED"
    assert it["released_bytes"] == 0
    assert store.get_journals() == []


def test_commit_journal_with_completed_output_is_recorded_as_committed(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    original.write_bytes(b"source")
    final = tmp_path / "a.webp"
    final.write_bytes(b"output")
    item = _add_item(store, job, original, final, state="COMMITTING")
    store.save_metadata_check(item["id"], passed=True, output_digest="d")
    store.save_journal(item["id"], "commit", "F5_INTENT", original.stat().st_size,
                       original.stat().st_mtime_ns, 6, "d",
                       {"original_path": str(original), "final_output_path": str(final),
                        "backup_path": None, "temp_path": str(tmp_path / ".mediaslim.x.tmp")})
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "COMMITTED"
    assert it["output_size"] == 6
    assert store.get_journals() == []


def test_commit_journal_without_metadata_proof_rolls_back_same_name_video(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "clip.mp4"
    backup = tmp_path / "clip.orig.mp4"
    original.write_bytes(b"NEW-OUTPUT-BYTES")
    backup.write_bytes(b"SOURCE-ORIGINAL-VIDEO-BYTES")
    item = _add_item(store, job, original, original, backup, state="COMMITTING")
    store.save_journal(item["id"], "commit", "F5_INTENT", backup.stat().st_size,
                       backup.stat().st_mtime_ns, original.stat().st_size, "new-digest",
                       {"original_path": str(original), "final_output_path": str(original),
                        "backup_path": str(backup), "temp_path": str(tmp_path / ".mediaslim.tmp.tmp")})
    messages = recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "FAILED"
    assert it["error_code"] == ErrorCodes.INTERRUPTED_ROLLED_BACK
    assert original.read_bytes() == b"SOURCE-ORIGINAL-VIDEO-BYTES"
    assert not backup.exists()
    assert store.get_journals() == []
    assert any("源文件保留" in m for m in messages)


def test_commit_journal_rolls_back_backup_to_original_when_final_missing(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "clip.mp4"
    backup = tmp_path / "clip.orig.mp4"
    final = tmp_path / "clip.mp4"  # same-name video: final == original
    temp = tmp_path / ".mediaslim.temp.tmp"
    backup.write_bytes(b"source")
    temp.write_bytes(b"unfinished")
    item = _add_item(store, job, original, final, backup, state="COMMITTING")
    store.save_journal(item["id"], "commit", "F5_INTENT", backup.stat().st_size,
                       backup.stat().st_mtime_ns, 3, "x",
                       {"original_path": str(original), "final_output_path": str(final),
                        "backup_path": str(backup), "temp_path": str(temp)})
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert original.exists()
    assert original.read_bytes() == b"source"
    assert not backup.exists()
    assert not temp.exists()
    assert it["state"] == "FAILED"
    assert it["error_code"] == ErrorCodes.INTERRUPTED_ROLLED_BACK


def test_unstick_running_job_requeues_encoding_items_and_pauses(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "x.jpg"
    original.write_bytes(b"x")
    final = tmp_path / "x.webp"
    item = _add_item(store, job, original, final, state="ENCODING")
    store.update_job(job["id"], status="RUNNING")
    messages = recover_incomplete(store, fs)
    assert store.get_job(job["id"])["status"] == "PAUSED"
    assert store.get_item(item["id"])["state"] == "QUEUED"
    assert any("转为暂停" in m for m in messages)


def test_f5_intent_without_rename_rolls_back_and_preserves_source(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    original.write_bytes(b"source")
    final = tmp_path / "a.webp"
    temp = tmp_path / ".mediaslim.x.tmp"
    temp.write_bytes(b"unfinished")
    item = _add_item(store, job, original, final, state="COMMITTING")
    store.save_journal(item["id"], "commit", "F5_INTENT", original.stat().st_size,
                       original.stat().st_mtime_ns, 5, "d",
                       {"original_path": str(original), "final_output_path": str(final),
                        "backup_path": None, "temp_path": str(temp)})
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "FAILED"
    assert it["error_code"] == ErrorCodes.INTERRUPTED_ROLLED_BACK
    assert original.read_bytes() == b"source"
    assert not final.exists() and not temp.exists()
    assert store.get_journals() == []


def test_committing_without_journal_fails_commit_unknown_and_preserves_scene(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    original.write_bytes(b"source")
    final = tmp_path / "a.webp"
    final.write_bytes(b"maybe-output")
    item = _add_item(store, job, original, final, state="COMMITTING")
    store.update_job(job["id"], status="RUNNING")
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "FAILED" and it["error_code"] == "COMMIT_UNKNOWN"
    assert original.read_bytes() == b"source"
    assert final.read_bytes() == b"maybe-output"
    assert store.get_job(job["id"])["status"] == "PAUSED"


def test_trash_cleanup_journal_after_move_is_reconciled_once_without_released_bytes(tmp_path):
    store, _ = _setup(tmp_path)
    job = store.create_job(str(tmp_path), "image", "trash", "general", 82, True, False, 1)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    original = root / "a.jpg"
    final = root / "a.webp"
    final.write_bytes(b"output")
    trash_dest = tmp_path / "A-trash" / "a.jpg"
    trash_dest.parent.mkdir()
    trash_dest.write_bytes(b"source-bytes-123")
    item = _add_item(store, job, original, final, state="CLEANING")
    store.save_journal(item["id"], "cleanup", "F8_INTENT", len(b"source-bytes-123"), 1, 6, "d",
                       {"cleanup_target_path": str(original), "final_output_path": str(final),
                        "move_to_trash": True, "trash_root": str(tmp_path / "A-trash"),
                        "trash_destination": str(trash_dest)})
    messages = recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "CLEANED"
    assert it["released_bytes"] == 0
    assert it["trash_path"] == str(trash_dest)
    assert store.get_journals() == []
    assert any("回收站" in m for m in messages)
    recover_incomplete(store, fs)
    assert store.get_item(item["id"])["released_bytes"] == 0


def test_trash_cleanup_journal_with_existing_target_never_moves_it(tmp_path):
    store, _ = _setup(tmp_path)
    job = store.create_job(str(tmp_path), "image", "trash", "general", 82, True, False, 1)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    original = root / "a.jpg"
    original.write_bytes(b"source")
    final = root / "a.webp"
    final.write_bytes(b"output")
    trash_dest = tmp_path / "A-trash" / "a.jpg"
    item = _add_item(store, job, original, final, state="CLEANING")
    store.save_journal(item["id"], "cleanup", "F8_INTENT", original.stat().st_size,
                       original.stat().st_mtime_ns, 6, "d",
                       {"cleanup_target_path": str(original), "final_output_path": str(final),
                        "move_to_trash": True, "trash_destination": str(trash_dest)})
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert original.exists()
    assert not trash_dest.exists()
    assert it["state"] == "COMMITTED"
    assert it["released_bytes"] == 0
    assert store.get_journals() == []


def test_trash_cleanup_journal_missing_both_target_and_trash_fails_verification(tmp_path):
    store, _ = _setup(tmp_path)
    job = store.create_job(str(tmp_path), "image", "trash", "general", 82, True, False, 1)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    original = root / "a.jpg"
    final = root / "a.webp"
    final.write_bytes(b"output")
    trash_dest = tmp_path / "A-trash" / "a.jpg"
    item = _add_item(store, job, original, final, state="CLEANING")
    store.save_journal(item["id"], "cleanup", "F8_INTENT", 100, 1, 6, "d",
                       {"cleanup_target_path": str(original), "final_output_path": str(final),
                        "move_to_trash": True, "trash_destination": str(trash_dest)})
    recover_incomplete(store, fs)
    it = store.get_item(item["id"])
    assert it["state"] == "FAILED"
    assert it["error_code"] == ErrorCodes.CLEANUP_VERIFICATION_FAILED
    assert store.get_journals() == []


def test_recovery_skips_job_whose_lock_is_held(tmp_path):
    from mediaslim.filelock import acquire_job_lock
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    final = tmp_path / "a.webp"
    final.write_bytes(b"output")
    item = _add_item(store, job, original, final, state="CLEANING")
    store.save_journal(item["id"], "cleanup", "F8_INTENT", 100, 1, 6, "d",
                       {"cleanup_target_path": str(original), "final_output_path": str(final)})
    store.update_job(job["id"], status="RUNNING")
    with acquire_job_lock(store.db_path, job["id"]):
        messages = recover_incomplete(store, fs)
    assert any("跳过" in m for m in messages)
    assert store.get_item(item["id"])["state"] == "CLEANING"
    assert store.get_item(item["id"])["released_bytes"] == 0
    assert len(store.get_journals()) == 1
    assert store.get_job(job["id"])["status"] == "RUNNING"


def test_recovery_resets_cleanup_pending_to_committed(tmp_path):
    store, job = _setup(tmp_path)
    fs = create_filesystem()
    original = tmp_path / "a.jpg"
    original.write_bytes(b"source")
    final = tmp_path / "a.webp"
    final.write_bytes(b"output")
    _add_item(store, job, original, final, state="CLEANUP_PENDING")
    store.update_job(job["id"], status="CLEANING")
    messages = recover_incomplete(store, fs)
    item = store.get_items(job["id"])[0]
    assert item["state"] == "COMMITTED"
    assert original.exists()
    assert store.get_job(job["id"])["status"] == "PAUSED"
    assert any("暂停" in m for m in messages)
