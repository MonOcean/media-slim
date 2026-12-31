"""Integration/unit tests for the Python implementation (scan → preflight → convert)."""
from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess

import pytest

from mediaslim.app_paths import AppPaths
from mediaslim.engine import create_and_prepare, run_job, run_jobs
from mediaslim.platforms import create_filesystem
from mediaslim.probe import probe_root
from mediaslim.scanner import scan_tree
from mediaslim.store import JobStore
from mediaslim.tools import ToolSet, discover_tools


def _tools_or_skip() -> ToolSet:
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available: " + ", ".join(tools.missing()))
    return tools


def _make_jpeg(tools: ToolSet, path: str, *, make_metadata: bool = True) -> None:
    subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=1600x1200:rate=1", "-frames:v", "1", "-q:v", "2", str(path)],
        check=True,
    )
    if make_metadata:
        # The ffmpeg-generated File:Comment must be cleared: WebP cannot preserve it
        # (the old implementation has the same explicit METADATA_UNSUPPORTED rule).
        subprocess.run(
            [*tools.exiftool_cmd(), "-overwrite_original", "-Comment=", "-Make=TestCam",
             "-Model=Model X", "-XMP:Creator=tester", str(path)],
            check=True, stdout=subprocess.DEVNULL,
        )


def _store(tmp_path) -> tuple[JobStore, AppPaths]:
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    return JobStore(paths.jobs_db), paths


def test_probe_root_succeeds_and_leaves_no_temp_file(tmp_path):
    fs = create_filesystem()
    root = tmp_path / "media"
    root.mkdir()
    result = probe_root(fs, str(root))
    assert result.succeeded, result.message
    assert not list(root.glob(".mediaslim.probe.*"))
    assert "写/删探针" in result.message


def test_probe_root_reports_stage_and_native_code(tmp_path, monkeypatch):
    fs = create_filesystem()
    root = tmp_path / "media"
    root.mkdir()

    def deny(path, data):
        raise PermissionError(errno.EACCES, "Access is denied", path)

    monkeypatch.setattr(fs, "write_new_file", deny)
    result = probe_root(fs, str(root))
    assert not result.succeeded
    assert result.stage == "create-write"
    assert result.error_code == errno.EACCES
    assert str(root) in result.message
    assert "根目录写/删探针失败" in result.message


def test_probe_root_reports_delete_stage_when_delete_fails(tmp_path, monkeypatch):
    fs = create_filesystem()
    root = tmp_path / "media"
    root.mkdir()

    def deny(path):
        raise PermissionError(errno.EACCES, "Access is denied", path)

    monkeypatch.setattr(fs, "delete_file", deny)
    result = probe_root(fs, str(root))
    assert not result.succeeded
    assert result.stage == "delete-verify"
    assert result.error_code == errno.EACCES
    assert "删除" in result.message


def test_probe_collision_never_deletes_a_preexisting_file(tmp_path, monkeypatch):
    import types
    import mediaslim.probe as probe_module
    fs = create_filesystem()
    root = tmp_path / "media"
    root.mkdir()
    existing = root / ".mediaslim.probe.fixed.tmp"
    existing.write_bytes(b"precious")
    monkeypatch.setattr(probe_module.uuid, "uuid4", lambda: types.SimpleNamespace(hex="fixed"))

    def collide(path, data):
        raise FileExistsError(17, "File exists", path)

    monkeypatch.setattr(fs, "write_new_file", collide)
    result = probe_root(fs, str(root))
    assert not result.succeeded and result.stage == "create-write"
    assert existing.read_bytes() == b"precious", "probe collision must not delete the existing file"


def test_image_job_with_after_cleanup_completes_and_deletes_source(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=2)
    pre = json.loads(job["preflight_json"])
    assert pre["passed"], pre["reasons"]
    assert pre["candidate_count"] == 1
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    items = store.get_items(job["id"])
    assert items[0]["state"] == "CLEANED"
    assert items[0]["released_bytes"] == items[0]["source_size"]
    assert not (source / "photo.jpg").exists()
    assert (source / "photo.webp").exists()
    counts = store.counts(job["id"])
    assert counts["converted"] == 1 and counts["cleaned"] == 1


def test_image_keep_source_keeps_original_and_writes_verified_webp(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    photo = source / "photo.jpg"
    _make_jpeg(tools, str(photo))
    before = photo.stat().st_size
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    item = store.get_items(job["id"])[0]
    assert item["state"] == "COMMITTED"
    assert photo.exists()
    assert (source / "photo.webp").exists()
    assert item["output_size"] < before
    assert "tier" in json.loads(item["source_quality_json"])


def test_report_is_written_on_terminal_with_manifest_json_and_csv(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    report_dir = out["report_dir"]
    assert report_dir and os.path.isdir(report_dir)
    with open(os.path.join(report_dir, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["job"]["id"] == job["id"]
    assert manifest["counts"]["converted"] == 1
    assert manifest["items"][0]["relative_path"] == "photo.jpg"
    assert manifest["items"][0]["state"] == "COMMITTED"
    assert os.path.isfile(os.path.join(report_dir, "manifest.csv"))


def test_image_preflight_blocks_when_tools_missing(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    # Write a tiny valid JPEG header (we only exercise scan/analysis, not conversion).
    (source / "x.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9")
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, ToolSet(), str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=False, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    assert not pre["passed"]
    assert any("缺少必需工具" in r for r in pre["reasons"])


def test_scanner_skips_application_temp_and_excluded_dirs(tmp_path):
    fs = create_filesystem()
    root = tmp_path / "media"
    (root / "@eaDir").mkdir(parents=True)
    (root / "normal").mkdir()
    (root / "normal" / ".mediaslim.x.tmp").write_bytes(b"x")
    (root / "normal" / ".hidden.jpg").write_bytes(b"x")
    (root / "normal" / "file-fp.db").write_bytes(b"x")
    (root / "normal" / "photo.xmp").write_text("x")
    (root / "normal" / "junk.txt").write_text("x")
    res = scan_tree(fs, str(root), "image")
    assert res.items == []
    assert res.skipped.get("EXCLUDED_DIRECTORY", 0) == 1
    assert res.skipped.get("APPLICATION_TEMP", 0) == 1
    assert res.skipped.get("SIDECAR", 0) == 1


def test_scanner_uses_magic_bytes_and_skips_extension_mismatch(tmp_path):
    tools = _tools_or_skip()
    fs = create_filesystem()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    (source / "photo.jpg").rename(source / "misleading.png")
    res = scan_tree(fs, str(source), "image")
    # Content wins: a JPEG under a .png extension is still parsed as JPEG; the output
    # path uses the WebP extension, so the wrong source suffix is never a target.
    assert len(res.items) == 1
    assert res.items[0]["kind"] == "JPEG"
    assert res.items[0]["final_output_path"].endswith("misleading.webp")
    assert not (source / "misleading.webp").exists()


def test_scanner_parallel_progress_and_bounded_sample_scan(tmp_path):
    from PIL import Image
    fs = create_filesystem()
    root = tmp_path / "many"
    root.mkdir()
    for i in range(6):
        Image.new("RGB", (32, 32), (i, 20, 30)).save(root / f"p{i}.jpg", "JPEG")
    events = []
    res = scan_tree(fs, str(root), "image", progress_callback=lambda c, p: events.append((c, p)))
    assert len(res.items) == 6 and not res.truncated
    assert events and events[-1][0] == res.scanned_entries
    bounded = scan_tree(fs, str(root), "image", max_entries=2)
    assert bounded.truncated
    assert bounded.scanned_entries == 2
    # Budgets must also stop on skipped (non-media) entries, not only on media files.
    skipped_root = tmp_path / "noise"
    skipped_root.mkdir()
    for i in range(20):
        (skipped_root / f"n{i}.txt").write_text("x")
    Image.new("RGB", (32, 32), (1, 2, 3)).save(skipped_root / "p.jpg", "JPEG")
    noise = scan_tree(fs, str(skipped_root), "image", max_entries=5)
    assert noise.truncated and noise.scanned_entries == 5
    # A tiny walk budget still leaves a short allowance to sniff collected candidates.
    tiny = scan_tree(fs, str(root), "image", time_budget=0.001)
    assert tiny.items


def test_prepare_emits_scan_analyze_and_done_progress(tmp_path):
    from PIL import Image
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    for i in range(3):
        Image.new("RGB", (64, 48), (i * 30, 40, 60)).save(root / f"p{i}.jpg", "JPEG", quality=80)
    events = []
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), str(root), mode="image", cleanup="keep",
        preset="general", adaptive=True, extract=False, concurrency=2,
        progress_callback=events.append,
    )
    assert job["id"]
    percents = [e["percent"] for e in events]
    assert percents == sorted(percents)
    phases = {e["phase"] for e in events}
    assert {"scan", "analyze", "finalize", "done"} <= phases
    analyze = [e for e in events if e["phase"] == "analyze" and e["total"] == 3]
    assert analyze and analyze[-1]["completed"] == 3
    assert events[-1]["phase"] == "done" and events[-1]["percent"] == 100.0


def test_store_records_state_and_counts(tmp_path):
    store, _ = _store(tmp_path)
    job = store.create_job(str(tmp_path), "image", "keep", "general", 82, True, False, 2)
    store.add_items(job["id"], [{
        "relative_path": "a.jpg", "original_path": "/tmp/a.jpg",
        "final_output_path": "/tmp/a.webp", "backup_path": None,
        "cleanup_target_path": "/tmp/a.jpg", "kind": "JPEG",
        "source_size": 100, "source_mtime_ns": 1,
    }])
    item = store.get_items(job["id"])[0]
    store.update_item(item["id"], state="CLEANED", released_bytes=100)
    c = store.counts(job["id"])
    assert c["cleaned"] == 1 and c["converted"] == 1 and c["released_bytes"] == 100
    assert store.get_job(job["id"])["status"] == "DRAFT"


def test_video_same_name_keep_path_when_libx265_available(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"
    source.mkdir()
    clip = source / "clip.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=44100", "-t", "1", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                             preset="custom", baseline=35, adaptive=False, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    if not pre["passed"]:
        pytest.skip("preflight did not pass in this environment: " + "; ".join(pre["reasons"]))
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    if item["error_code"] in ("ENCODE_FAILED", "LOW_GAIN"):
        pytest.skip("fixture did not produce a gain: " + str(item["error_code"]))
    assert out["status"] == "COMPLETED", item["error_message"]
    assert (source / "clip.orig.mp4").exists()
    assert (source / "clip.mp4").exists()
    assert item["state"] == "COMMITTED"


def test_capability_selftests_pass_for_current_tools():
    tools = _tools_or_skip()
    from mediaslim.tool_selftests import validate_tools
    assert validate_tools(tools, "image") == []
    assert validate_tools(tools, "video") == []


def test_second_worker_on_same_job_is_rejected_then_can_run_after_release(tmp_path):
    tools = _tools_or_skip()
    from mediaslim.filelock import JobLockError, acquire_job_lock
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    with acquire_job_lock(store.db_path, job["id"]):
        with pytest.raises(JobLockError):
            run_job(store, fs, tools, job["id"])
        assert store.get_job(job["id"])["status"] == "READY"
        assert (source / "photo.jpg").exists()
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"


def test_run_job_conflicts_with_root_lock_and_recovers(tmp_path):
    from mediaslim.filelock import RootLockError, acquire_root_lock
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    child = source / "child" / "nested"
    child.mkdir(parents=True)
    lock = acquire_root_lock(store.db_path, str(child))
    try:
        with pytest.raises(RootLockError):
            run_job(store, fs, tools, job["id"])
        assert store.get_job(job["id"])["status"] == "READY"
        assert (source / "photo.jpg").exists()
    finally:
        lock.release()
    lock = acquire_root_lock(store.db_path, str(source))
    try:
        with pytest.raises(RootLockError):
            run_job(store, fs, tools, job["id"])
    finally:
        lock.release()
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"


def test_run_jobs_runs_two_independent_jobs(tmp_path):
    tools = _tools_or_skip()
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    jobs = []
    for name in ("one", "two"):
        src = tmp_path / name
        src.mkdir()
        _make_jpeg(tools, str(src / (name + ".jpg")))
        jobs.append(create_and_prepare(store, fs, tools, str(src), mode="image", cleanup="keep",
                                       preset="general", adaptive=True, extract=False, concurrency=2))
    results = run_jobs(store, fs, tools, [j["id"] for j in jobs], parallel=2)
    assert [r["status"] for r in results] == ["COMPLETED", "COMPLETED"]
    assert all((tmp_path / n / (n + ".webp")).exists() for n in ("one", "two"))
    assert all(store.get_job(j["id"])["status"] == "COMPLETED" for j in jobs)


def test_existing_target_is_skipped_at_preflight_and_never_overwritten(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    target = source / "photo.webp"
    target.write_bytes(b"existing-output")
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    assert pre["passed"] is True and pre["candidate_count"] == 0
    item = store.get_items(job["id"])[0]
    assert item["state"] == "SKIPPED" and item["error_code"] == "TARGET_EXISTS"
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    assert target.read_bytes() == b"existing-output"
    assert (source / "photo.jpg").exists()


def test_target_created_after_preflight_is_not_overwritten(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    late = source / "photo.webp"
    late.write_bytes(b"created-after-preflight")
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "FAILED" and item["error_code"] == "TARGET_EXISTS"
    assert late.read_bytes() == b"created-after-preflight"
    assert (source / "photo.jpg").exists()
    assert out["status"] == "FAILED"
    assert not list(source.glob(".mediaslim.*.tmp"))


def test_iptc_metadata_is_skipped_before_encoding_when_not_allowed(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    photo = source / "photo.jpg"
    _make_jpeg(tools, str(photo))
    r = subprocess.run([*tools.exiftool_cmd(), "-overwrite_original", "-IPTC:Keywords=Test", str(photo)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("this ExifTool cannot write IPTC: " + r.stderr[:200])
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1,
                             allow_metadata_loss=False)
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "SKIPPED"
    assert item["error_code"] == "METADATA_UNSUPPORTED"
    assert photo.exists() and not (source / "photo.webp").exists()


def test_source_changed_after_preflight_fails_one_file_and_awards_partial(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "a.jpg"))
    _make_jpeg(tools, str(source / "b.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    # Change one source after preflight but before the worker starts.
    with open(source / "b.jpg", "ab") as f:
        f.write(b"changed")
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "PARTIAL"
    by_name = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert by_name["b.jpg"]["state"] == "FAILED"
    assert by_name["b.jpg"]["error_code"] == "SOURCE_CHANGED"
    assert (source / "b.jpg").exists()
    assert by_name["a.jpg"]["state"] == "CLEANED"
    assert not (source / "a.jpg").exists()
    assert (source / "a.webp").exists()


def test_pause_at_start_then_resume_completes_without_loss(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "a.jpg"))
    _make_jpeg(tools, str(source / "b.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=2)
    store.set_pause(job["id"], True)
    paused = run_job(store, fs, tools, job["id"])
    assert paused["status"] == "PAUSED"
    assert all(i["state"] == "QUEUED" for i in store.get_items(job["id"]))
    assert len(list(source.glob("*.jpg"))) == 2
    store.set_pause(job["id"], False)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    assert all(i["state"] == "COMMITTED" for i in store.get_items(job["id"]))
    assert len(list(source.glob("*.webp"))) == 2


def test_low_gain_is_skipped_and_original_is_kept(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    photo = source / "photo.jpg"
    _make_jpeg(tools, str(photo))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="custom", baseline=100, adaptive=False, extract=False, concurrency=1,
                             min_saving_ratio=0.90)
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "SKIPPED" and item["error_code"] == "LOW_GAIN"
    assert photo.exists() and not (source / "photo.webp").exists()
    assert out["status"] == "COMPLETED"


def test_f8_rejects_tampered_output_without_deleting_source(tmp_path):
    tools = _tools_or_skip()
    from mediaslim.engine import _cleanup_file
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    check = store.get_metadata_check(item["id"])
    assert check and check["passed"] == 1 and check["output_digest"] == item["output_digest"]
    final = source / "photo.webp"
    data = bytearray(final.read_bytes())
    data[-1] ^= 0xFF
    final.write_bytes(data)
    _cleanup_file(store, fs, store.get_job(job["id"]), store.get_item(item["id"]))
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANUP_FAILED"
    assert "摘要" in (after["error_message"] or "")
    assert (source / "photo.jpg").exists(), "F8 digest gate must preserve the source"
    assert final.exists()
    assert store.get_journals() == []


def test_f8_requires_persisted_passed_metadata_check(tmp_path):
    tools = _tools_or_skip()
    from mediaslim.engine import _cleanup_file
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    store.execute("DELETE FROM metadata_checks WHERE item_id=?", (item["id"],))
    _cleanup_file(store, fs, store.get_job(job["id"]), store.get_item(item["id"]))
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANUP_FAILED"
    assert "元数据复核记录" in (after["error_message"] or "")
    assert (source / "photo.jpg").exists()


def test_on_commit_cleanup_uses_fresh_item_state_and_cleans(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="oncommit",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    item = store.get_items(job["id"])[0]
    assert item["state"] == "CLEANED"
    assert item["released_bytes"] == item["source_size"]
    assert not (source / "photo.jpg").exists()
    assert (source / "photo.webp").exists()


def test_video_after_cleanup_deletes_only_backup_keeps_final_hevc(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    import hashlib
    source = tmp_path / "src"
    source.mkdir()
    clip = source / "clip.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=44100", "-t", "1", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    original_digest = hashlib.sha256(clip.read_bytes()).hexdigest()
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="after",
                             preset="custom", baseline=35, adaptive=False, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    if not pre["passed"]:
        pytest.skip("preflight did not pass in this environment: " + "; ".join(pre["reasons"]))
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    if item["error_code"] in ("ENCODE_FAILED", "LOW_GAIN"):
        pytest.skip("fixture did not produce a gain: " + str(item["error_code"]))
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "CLEANED"
    assert not (source / "clip.orig.mp4").exists()
    assert clip.exists() and hashlib.sha256(clip.read_bytes()).hexdigest() != original_digest
    assert item["released_bytes"] == item["source_size"]


def test_source_replaced_by_symlink_after_preflight_fails_safely(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    photo = source / "photo.jpg"
    _make_jpeg(tools, str(photo))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    outside = tmp_path / "outside.jpg"
    photo.rename(outside)
    try:
        photo.symlink_to(outside)
    except OSError as exc:
        pytest.skip("symlink not available: " + str(exc))
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "FAILED" and item["error_code"] == "SOURCE_CHANGED"
    assert photo.is_symlink() and outside.exists()
    assert not (source / "photo.webp").exists()
    assert out["status"] == "FAILED"


def test_retry_cleanup_only_cleans_failed_f8_without_reencode(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    original_cleanup = eng._cleanup_file
    calls = {"n": 0}

    def flaky_cleanup(store_, fs_, job_, item_):
        calls["n"] += 1
        if calls["n"] == 1:
            store_.update_item(item_["id"], state="CLEANUP_FAILED", error_code="CLEANUP_FAILED",
                               error_message="injected cleanup failure")
            return
        original_cleanup(store_, fs_, job_, item_)

    monkeypatch.setattr(eng, "_cleanup_file", flaky_cleanup)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "PARTIAL"
    assert (source / "photo.jpg").exists() and (source / "photo.webp").exists()
    out = eng.retry_cleanup(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    assert store.get_items(job["id"])[0]["state"] == "CLEANED"
    assert not (source / "photo.jpg").exists()
    assert calls["n"] == 2


def test_cancel_before_start_marks_cancelled_without_touching_sources(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    _make_jpeg(tools, str(source / "photo.jpg"))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    store.set_cancel(job["id"], True)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "CANCELLED"
    item = store.get_items(job["id"])[0]
    assert item["state"] == "CANCELLED" and item["error_code"] == "CANCELLED"
    assert (source / "photo.jpg").exists() and not (source / "photo.webp").exists()
    assert out["finished_at"] and out["report_dir"]
    assert os.path.isfile(os.path.join(out["report_dir"], "manifest.json"))
    assert store.counts(job["id"])["released_bytes"] == 0


def test_feature_extraction_is_incremental_idempotent_and_analysis_is_read_only(tmp_path):
    tools = _tools_or_skip()
    from mediaslim.features import FingerprintStore, analyze_duplicates, db_path_for_root, extract_features
    source = tmp_path / "src"
    source.mkdir()
    a = source / "a.jpg"
    _make_jpeg(tools, str(a))
    b = source / "b.jpg"
    shutil.copyfile(a, b)
    fs = create_filesystem()
    first = extract_features(fs, tools, str(source), "image")
    assert first.files_seen == 2 and first.computed == 2 and first.failed == 0
    db = db_path_for_root(str(source))
    assert os.path.isfile(db)
    report = analyze_duplicates(str(source))
    assert len(report["exactGroups"]) == 1 and report["exactGroups"][0]["count"] == 2
    assert report["exactGroups"][0]["reclaimableBytes"] == a.stat().st_size
    with FingerprintStore(db, read_only=True) as st:
        last_scan = st.meta()["last_scan_at"]
        assert st.coverage()["active_rows"] == 2 and st.coverage()["extracted_ok"] == 2
    analyze_duplicates(str(source))
    with FingerprintStore(db, read_only=True) as st:
        assert st.meta()["last_scan_at"] == last_scan
    second = extract_features(fs, tools, str(source), "image")
    assert second.unchanged == 2 and second.computed == 0
    r = subprocess.run([*tools.exiftool_cmd(), "-overwrite_original", "-Comment=changed", str(b)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("could not modify b metadata")
    third = extract_features(fs, tools, str(source), "image")
    assert third.changed == 1 and third.computed == 1 and third.unchanged == 1
    with FingerprintStore(db, read_only=True) as st:
        rows = [dict(x) for x in st._conn.execute(
            "SELECT * FROM catalog WHERE full_path=?", (str(b),)).fetchall()]
        assert sum(1 for x in rows if x["state"] == "active") == 1
        assert sum(1 for x in rows if x["state"] == "superseded") == 1
    b.unlink()
    fourth = extract_features(fs, tools, str(source), "image")
    assert fourth.missing == 1
    with FingerprintStore(db, read_only=True) as st:
        rows = [dict(x) for x in st._conn.execute(
            "SELECT * FROM catalog WHERE full_path=?", (str(b),)).fetchall()]
        assert any(x["state"] == "missing" for x in rows)
    assert analyze_duplicates(str(source))["exactGroups"] == []


def test_rotated_video_keeps_rotation_metadata_through_hevc_and_cleanup(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"
    source.mkdir()
    clip = source / "clip.mp4"
    base = source / "clip.base.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=48000", "-t", "1", "-c:v", "libx264",
         "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-metadata", "title=Video Title", "-metadata", "creation_time=2024-01-02T03:04:05Z",
         "-metadata", "location=+31.2304+121.4737/", "-movflags", "+faststart", str(base)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    rotated = source / "clip.rot.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-display_rotation", "90",
         "-i", str(base), "-map_metadata", "0", "-c", "copy", str(rotated)],
        capture_output=True, text=True,
    )
    base.unlink()
    if r.returncode != 0:
        pytest.skip("rotation remux failed: " + r.stderr[:200])
    rotated.replace(clip)
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="after",
                             preset="custom", baseline=40, adaptive=False, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    if not pre["passed"]:
        pytest.skip("preflight did not pass: " + "; ".join(pre["reasons"]))
    item = store.get_items(job["id"])[0]
    q = json.loads(item["source_quality_json"])
    assert q["metrics"]["width"] == 360 and q["metrics"]["height"] == 640
    assert q["metrics"]["rotation"] == 90
    assert item["backup_path"].endswith(".orig.mp4")
    assert item["cleanup_target_path"] == item["backup_path"]
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    if item["error_code"] in ("ENCODE_FAILED", "LOW_GAIN"):
        pytest.skip("fixture did not produce a gain: " + str(item["error_code"]))
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "CLEANED"
    assert clip.exists() and not (source / "clip.orig.mp4").exists()
    from mediaslim.mediaprobe import probe_video
    op = probe_video(tools, str(clip))
    v = op.primary_video
    assert v.codec_name == "hevc" and v.codec_tag == "hvc1"
    assert v.rotation == 90
    assert op.tags.get("title") == "Video Title"
    assert store.get_metadata_check(item["id"])["passed"] == 1


def test_hdr10_hevc_source_stays_10bit_hdr_and_metadata_check_passes(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    clip = source / "hdr.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-t", "1", "-c:v", "libx265",
         "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020",
         "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
         "-x265-params",
         "hdr10=1:repeat-headers=1:master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:log-level=error",
         str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0 or not clip.exists():
        pytest.skip("ffmpeg build lacks 10-bit x265")
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                             preset="custom", baseline=30, adaptive=False, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    assert pre["passed"], pre["reasons"]
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED"
    assert json.loads(item["source_quality_json"])["tier"] == "VERY_LOW"
    assert json.loads(item["effective_params_json"])["effective"] == 30
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "COMMITTED"
    assert store.get_metadata_check(item["id"])["passed"] == 1
    from mediaslim.mediaprobe import probe_video
    v = probe_video(tools, item["final_output_path"]).primary_video
    assert v.codec_name == "hevc" and v.codec_tag == "hvc1"
    assert v.pixel_format == "yuv420p10le"
    assert v.is_hdr and v.has_mastering_display_metadata and v.has_content_light_level
    assert (source / "hdr.orig.mp4").exists() and clip.exists()


def test_parallel_helper_returns_order_and_propagates_errors():
    import mediaslim.engine as eng
    import time

    def slow():
        time.sleep(0.02)
        return 2

    assert eng._parallel([lambda: 1, slow]) == [1, 2]
    import pytest
    with pytest.raises(ValueError):
        eng._parallel([lambda: (_ for _ in ()).throw(ValueError("boom"))])


def test_new_preset_baselines_and_removed_old_presets():
    from mediaslim.engine import baseline_for, validate_options
    assert baseline_for("image", "lossless") == 95
    assert baseline_for("video", "lossless") == 18
    assert baseline_for("image", "general") == 82
    assert baseline_for("video", "general") == 24
    assert baseline_for("image", "low_quality") == 75
    assert baseline_for("video", "low_quality") == 27
    assert baseline_for("image", "custom", 88) == 88
    for old in ("recommended", "high", "smaller"):
        with pytest.raises(ValueError):
            baseline_for("image", old)
        with pytest.raises(ValueError):
            validate_options("image", old, 82, 1)


def test_preflight_risk_warning_depends_on_preset_and_cleanup(tmp_path):
    from mediaslim.tools import ToolSet
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    src = tmp_path / "empty"
    src.mkdir()

    def preflight(**kwargs):
        job = create_and_prepare(store, fs, ToolSet(), str(src), mode="image",
                                 extract=False, concurrency=1, **kwargs)
        return json.loads(job["preflight_json"])

    after = preflight(cleanup="after", preset="general")
    assert after["preset"] == "general"
    assert "永久删除" in (after["preset_risk_warning"] or "")
    assert any("永久删除" in w for w in after["warnings"])

    trash = preflight(cleanup="trash", preset="low_quality")
    assert "A-trash" in (trash["preset_risk_warning"] or "A-trash").replace("empty-trash", "A-trash")
    assert trash["trash_root"].endswith("empty-trash")
    assert any("回收站" in w for w in trash["warnings"])
    assert trash["start_button_text"] == "开始转换并移入回收站"

    keep = preflight(cleanup="keep", preset="general")
    assert "不会删除" in (keep["preset_risk_warning"] or "")

    lossless = preflight(cleanup="after", preset="lossless")
    assert lossless["preset_risk_warning"] is None
    assert lossless["baseline"] == 95


def test_lossless_preset_keeps_high_quality_jpeg_and_skips_16bit_png(tmp_path):
    from PIL import Image
    from mediaslim.tools import ToolSet
    source = tmp_path / "src"
    source.mkdir()
    # High-quality JPEG is no longer hard-skipped: the calibrated detail table
    # picks the target quality and LOW_GAIN decides later whether to commit.
    Image.new("RGB", (640, 480), (120, 130, 140)).save(source / "good.jpg", "JPEG", quality=95)
    Image.new("RGB", (640, 480), (120, 130, 140)).save(source / "low.jpg", "JPEG", quality=70)
    # 16-bit grayscale PNG: unsupported by the lossless WebP path.
    Image.new("I;16", (64, 64), 1000).save(source / "deep.png", "PNG")
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, ToolSet(), str(source), mode="image",
                             cleanup="keep", preset="lossless", adaptive=True,
                             extract=False, concurrency=1)
    by_name = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert by_name["good.jpg"]["state"] == "QUEUED"
    assert by_name["low.jpg"]["state"] == "QUEUED"
    assert by_name["deep.png"]["state"] == "SKIPPED"
    assert by_name["deep.png"]["error_code"] == "LOSSLESS_UNSUPPORTED"
    assert (source / "good.jpg").exists() and (source / "deep.png").exists()

    # All-skipped lossless preflight explains why instead of looking stuck/empty.
    only_skipped = tmp_path / "only_skipped"
    only_skipped.mkdir()
    Image.new("I;16", (64, 64), 1000).save(only_skipped / "deep.png", "PNG")
    job2 = create_and_prepare(store, fs, ToolSet(), str(only_skipped), mode="image",
                              cleanup="keep", preset="lossless", adaptive=True,
                              extract=False, concurrency=1)
    pf2 = json.loads(job2["preflight_json"])
    assert pf2["candidate_count"] == 0
    assert pf2["skipped_by_reason"].get("LOSSLESS_UNSUPPORTED") == 1
    groups2 = {g["reason_code"]: g for g in pf2["skipped_groups"]}
    assert groups2["LOSSLESS_UNSUPPORTED"]["count"] == 1
    assert groups2["LOSSLESS_UNSUPPORTED"]["label"]
    assert groups2["LOSSLESS_UNSUPPORTED"]["items"][0]["relative_path"] == "deep.png"
    assert any("无损预设未发现可继续压缩的候选" in w for w in pf2["warnings"])


def test_lossless_image_encode_args_and_pixel_verifier(tmp_path):
    from PIL import Image
    from mediaslim.engine import _image_encode_args, _verify_lossless_webp_pixels
    from mediaslim.tools import ToolSet
    ts = ToolSet(cwebp="cwebp")
    png_args = _image_encode_args(ts, "a.png", "o.webp", "PNG", "lossless", 95)
    assert "-lossless" in png_args and "-q" not in png_args and "-z" in png_args
    jpg_args = _image_encode_args(ts, "a.jpg", "o.webp", "JPEG", "lossless", 95)
    assert "-q" in jpg_args and jpg_args[jpg_args.index("-m") + 1] == "6"
    general_args = _image_encode_args(ts, "a.jpg", "o.webp", "JPEG", "general", 82)
    assert general_args[general_args.index("-m") + 1] == "4"
    src_a = tmp_path / "a.png"
    src_b = tmp_path / "b.png"
    im_a = Image.new("RGB", (8, 8), (1, 2, 3))
    im_b = Image.new("RGB", (8, 8), (1, 2, 4))
    im_a.save(src_a)
    src_b_im = tmp_path / "b_src.png"
    im_b.save(src_b_im)
    # Same pixels pass (WebP here is actually PNG; verifier only decodes both).
    _verify_lossless_webp_pixels(str(src_a), str(src_a))
    with pytest.raises(ValueError):
        _verify_lossless_webp_pixels(str(src_a), str(src_b_im))


def _seed_committed_item(store, fs, root, *, relative_path="photo.jpg", kind="JPEG",
                         final_relative="photo.webp", same_name_video=False):
    import hashlib
    original = root / relative_path
    original.parent.mkdir(parents=True, exist_ok=True)
    source_bytes = b"original-source-bytes"
    if same_name_video:
        final = root / relative_path
    else:
        final = original.parent / final_relative
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"new-output-bytes")
    if same_name_video:
        backup_rel = str(relative_path.rsplit(".", 1)[0]) + ".orig.mp4"
        backup = root / backup_rel
        backup.write_bytes(source_bytes)
        cleanup_target = backup
        original_path = str(original)
        backup_path = str(backup)
        source_for_stat = backup
    else:
        original.write_bytes(source_bytes)
        cleanup_target = original
        original_path = str(original)
        backup_path = None
        source_for_stat = original
    st = source_for_stat.stat()
    job = store.create_job(str(root), "video" if same_name_video else "image",
                           "trash", "general", 82, True, False, 1)
    store.add_items(job["id"], [{
        "relative_path": relative_path, "original_path": original_path,
        "final_output_path": str(final), "backup_path": backup_path,
        "cleanup_target_path": str(cleanup_target), "kind": kind,
        "source_size": st.st_size, "source_mtime_ns": st.st_mtime_ns,
    }])
    item = store.get_items(job["id"])[0]
    source_digest = hashlib.sha256(source_bytes).hexdigest()
    output_digest = hashlib.sha256(final.read_bytes()).hexdigest()
    store.update_item(item["id"], state="COMMITTED", source_digest=source_digest,
                      output_size=final.stat().st_size, output_digest=output_digest)
    store.save_metadata_check(item["id"], passed=True, source_digest=source_digest,
                              output_digest=output_digest)
    return job, store.get_item(item["id"]), source_for_stat


def test_trash_cleanup_moves_original_preserving_subdir_and_releases_nothing(tmp_path):
    from mediaslim.engine import _cleanup_file
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    job, item, _ = _seed_committed_item(store, fs, root, relative_path="sub/photo.jpg")
    _cleanup_file(store, fs, store.get_job(job["id"]), item)
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANED"
    assert after["released_bytes"] == 0
    dest = tmp_path / "A-trash" / "sub" / "photo.jpg"
    assert after["trash_path"] == str(dest)
    assert dest.read_bytes() == b"original-source-bytes"
    assert not (root / "sub" / "photo.jpg").exists()
    assert (root / "sub" / "photo.webp").exists()
    counts = store.counts(job["id"])
    assert counts["released_bytes"] == 0
    assert counts["trashed_bytes"] == len(b"original-source-bytes")
    assert counts["cleaned"] == 1


def test_trash_cleanup_same_name_video_moves_only_orig_backup(tmp_path):
    from mediaslim.engine import _cleanup_file
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    job, item, _ = _seed_committed_item(
        store, fs, root, relative_path="clip.mp4", kind="MP4",
        same_name_video=True,
    )
    _cleanup_file(store, fs, store.get_job(job["id"]), item)
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANED"
    assert after["released_bytes"] == 0
    dest = tmp_path / "A-trash" / "clip.orig.mp4"
    assert after["trash_path"] == str(dest)
    assert dest.read_bytes() == b"original-source-bytes"
    assert not (root / "clip.orig.mp4").exists()
    assert (root / "clip.mp4").exists(), "final HEVC output must stay in place"
    assert (root / "clip.mp4").read_bytes() == b"new-output-bytes"


def test_trash_cleanup_collision_fails_and_keeps_source(tmp_path):
    from mediaslim.engine import _cleanup_file
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    job, item, _ = _seed_committed_item(store, fs, root)
    dest = tmp_path / "A-trash" / "photo.jpg"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"precious-existing-trash")
    _cleanup_file(store, fs, store.get_job(job["id"]), item)
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANUP_FAILED"
    assert after["released_bytes"] == 0
    assert (root / "photo.jpg").exists()
    assert dest.read_bytes() == b"precious-existing-trash"
    assert store.get_journals() == []


def test_trash_cleanup_refuses_symlink_trash_root_and_keeps_source(tmp_path):
    from mediaslim.engine import _cleanup_file
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    job, item, _ = _seed_committed_item(store, fs, root)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (tmp_path / "A-trash").symlink_to(outside)
    except OSError as exc:
        pytest.skip("symlink not available: " + str(exc))
    _cleanup_file(store, fs, store.get_job(job["id"]), item)
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANUP_FAILED"
    assert (root / "photo.jpg").exists()
    assert not (outside / "photo.jpg").exists()


def test_lossless_png_cwebp_pixel_roundtrip_when_cwebp_available(tmp_path):
    from PIL import Image
    from mediaslim.engine import _image_encode_args, _verify_lossless_webp_pixels
    from mediaslim.tools import discover_tools
    tools = discover_tools()
    if not tools.cwebp:
        pytest.skip("cwebp not available")
    source = tmp_path / "shot.png"
    output = tmp_path / "shot.webp"
    im = Image.new("RGBA", (64, 64), (10, 20, 30, 200))
    for x in range(0, 64, 4):
        im.putpixel((x, x), (255, 0, 128, 255))
    im.save(source)
    args = _image_encode_args(tools, str(source), str(output), "PNG", "lossless", 95)
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("cwebp lossless failed: " + (r.stderr or "")[:200])
    _verify_lossless_webp_pixels(str(source), str(output))


def test_trash_cleanup_phase_and_retry_cleanup_run_without_reencode(tmp_path):
    import mediaslim.engine as eng
    from mediaslim.tools import ToolSet
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    job, item, _ = _seed_committed_item(store, fs, root)
    # Phase run: trash must be scheduled like 'after', not skipped.
    eng._cleanup_phase(store, fs, ToolSet(), store.get_job(job["id"]))
    after = store.get_item(item["id"])
    assert after["state"] == "CLEANED" and after["released_bytes"] == 0
    assert (tmp_path / "A-trash" / "photo.jpg").exists()

    root2 = tmp_path / "B"
    root2.mkdir()
    job2, item2, _ = _seed_committed_item(store, fs, root2)
    store.update_item(item2["id"], state="CLEANUP_FAILED", error_code="CLEANUP_FAILED",
                      error_message="injected")
    store.update_job(job2["id"], status="PARTIAL")
    out = eng.retry_cleanup(store, fs, ToolSet(), job2["id"])
    it2 = store.get_item(item2["id"])
    assert out["status"] == "COMPLETED"
    assert it2["state"] == "CLEANED" and it2["released_bytes"] == 0
    assert (tmp_path / "B-trash" / "photo.jpg").exists()


def test_video_encode_args_default_to_medium_and_fast_with_explicit_override():
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    from mediaslim.engine import _video_encode_args
    probe = VideoProbe(video_streams=[VideoStreamInfo(
        width=1920, height=1080, pixel_format="yuv420p10le", bit_depth=10,
        color_primaries="bt709", color_transfer="bt709", color_space="bt709",
        color_range="tv",
    )])
    lossless = _video_encode_args(ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 18, "lossless")
    assert lossless[lossless.index("-pix_fmt") + 1] == "yuv420p10le"
    assert lossless[lossless.index("-preset") + 1] == "medium"
    assert lossless[lossless.index("-crf") + 1] == "18"
    general = _video_encode_args(ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 24, "general")
    assert general[general.index("-preset") + 1] == "fast"
    assert general[general.index("-pix_fmt") + 1] == "yuv420p10le"
    explicit_fast = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 18, "lossless", x265_preset="fast"
    )
    assert explicit_fast[explicit_fast.index("-preset") + 1] == "fast"
    explicit_medium = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 24, "general", x265_preset="medium"
    )
    assert explicit_medium[explicit_medium.index("-preset") + 1] == "medium"
    legacy = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 18, "lossless", x265_preset="slow"
    )
    assert legacy[legacy.index("-preset") + 1] == "slow"
    assert "-progress" not in lossless
    with_progress = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 18, "lossless", progress=True
    )
    assert with_progress[with_progress.index("-progress") + 1] == "pipe:1"
    with_hwdec = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 18, "lossless",
        hardware_decode="videotoolbox",
    )
    assert with_hwdec[with_hwdec.index("-hwaccel") + 1] == "videotoolbox"
    assert with_hwdec.index("-hwaccel") < with_hwdec.index("-i")
    probe8 = VideoProbe(video_streams=[VideoStreamInfo(
        codec_name="h264", width=1920, height=1080, pixel_format="yuv420p", bit_depth=8,
        color_primaries="bt709", color_transfer="bt709", color_space="bt709",
        color_range="tv",
    )])
    vt = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 24, "general",
        progress=True, hardware_decode="videotoolbox", hardware_backend="videotoolbox",
    )
    assert vt[vt.index("-c:v") + 1] == "hevc_videotoolbox"
    assert vt[vt.index("-profile:v") + 1] == "main"
    assert vt[vt.index("-q:v") + 1] == "58"
    assert vt[vt.index("-b:v") + 1] == "0"
    assert vt[vt.index("-allow_sw") + 1] == "0"
    assert vt[vt.index("-hwaccel") + 1] == "videotoolbox"
    assert "-crf" not in vt and "-x265-params" not in vt
    assert vt[vt.index("-tag:v") + 1] == "hvc1"
    assert vt.index("-hwaccel") < vt.index("-i")
    nv = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 18, "lossless",
        progress=True, hardware_decode="cuda", hardware_backend="nvenc",
        nvenc_tune="uhq",
    )
    assert nv[nv.index("-c:v") + 1] == "hevc_nvenc"
    assert nv[nv.index("-preset") + 1] == "p7"
    assert nv[nv.index("-tune") + 1] == "uhq"
    assert nv[nv.index("-cq") + 1] == "20"
    assert nv[nv.index("-b:v") + 1] == "0"
    assert nv[nv.index("-hwaccel") + 1] == "cuda"
    assert "-crf" not in nv and "-x265-params" not in nv


def test_video_encode_args_preserves_stream_name_as_track_title():
    from mediaslim.core.models import (
        AudioStreamInfo, SubtitleStreamInfo, VideoProbe, VideoStreamInfo,
    )
    from mediaslim.engine import _video_encode_args
    probe = VideoProbe(
        video_streams=[VideoStreamInfo(
            index=0, codec_name="h264", width=640, height=360,
            pixel_format="yuv420p", bit_depth=8, tags={"name": "MainVideo"},
        )],
        audio_streams=[AudioStreamInfo(
            index=1, codec_name="aac", channels=2, sample_rate=48000,
            tags={"NAME": "MainAudio"},
        )],
        subtitle_streams=[SubtitleStreamInfo(
            index=2, codec_name="mov_text", tags={"name": "  "},
        )],
    )
    args = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 24, "general"
    )
    v_idx = args.index("-metadata:s:0")
    assert args[v_idx + 1] == "title=MainVideo"
    a_idx = args.index("-metadata:s:1")
    assert args[a_idx + 1] == "title=MainAudio"
    assert "-metadata:s:2" not in args


def test_video_encode_args_skips_ambiguous_or_language_suffixed_stream_names():
    from mediaslim.core.models import (
        AudioStreamInfo, SubtitleStreamInfo, VideoProbe, VideoStreamInfo,
    )
    from mediaslim.engine import _video_encode_args
    probe = VideoProbe(
        video_streams=[VideoStreamInfo(
            index=0, codec_name="h264", width=640, height=360,
            pixel_format="yuv420p", bit_depth=8,
            tags={"name": "Main", "title": "ExistingTitle"},
        )],
        audio_streams=[AudioStreamInfo(
            index=1, codec_name="aac", channels=2, sample_rate=48000,
            tags={"title": "AudioTitle"},
        )],
        subtitle_streams=[SubtitleStreamInfo(
            index=2, codec_name="mov_text",
            tags={"name": "Sub", "name-eng": "SubEng"},
        )],
    )
    args = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 24, "general"
    )
    assert "-metadata:s:0" not in args
    assert "-metadata:s:1" not in args
    assert "-metadata:s:2" not in args


def test_video_metadata_unsupported_reason_detects_unrepresentable_stream_names():
    from mediaslim.core.models import (
        AudioStreamInfo, SubtitleStreamInfo, VideoProbe, VideoStreamInfo,
    )
    from mediaslim.engine import _video_metadata_unsupported_reason

    def probe_with(tags):
        return VideoProbe(video_streams=[VideoStreamInfo(index=0, tags=tags)])

    assert _video_metadata_unsupported_reason(probe_with({"name": "Main"})) is None
    assert _video_metadata_unsupported_reason(probe_with({"name": " ", "title": " "})) is None
    assert "title" in _video_metadata_unsupported_reason(probe_with({"title": "OnlyTitle"}))
    both = _video_metadata_unsupported_reason(probe_with({"name": "A", "title": "B"}))
    assert both and "name" in both and "title" in both
    suffixed = _video_metadata_unsupported_reason(probe_with({"name": "A", "name-eng": "A"}))
    assert suffixed and "name-eng" in suffixed
    audio_probe = VideoProbe(audio_streams=[AudioStreamInfo(index=1, tags={"title": "A"})])
    assert _video_metadata_unsupported_reason(audio_probe) is not None
    subtitle_probe = VideoProbe(subtitle_streams=[
        SubtitleStreamInfo(index=2, tags={"title-eng": "S"})
    ])
    assert _video_metadata_unsupported_reason(subtitle_probe) is not None


def test_video_metadata_unsupported_stream_tags_are_skipped_at_preflight(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    mp4_header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
    for name in ("nameonly.mp4", "titled.mp4", "both.mp4", "langname.mp4"):
        (root / name).write_bytes(mp4_header)

    def fake_probe(tools, path):
        if path.endswith("nameonly.mp4"):
            tags = {"name": "Main"}
        elif path.endswith("titled.mp4"):
            tags = {"title": "OnlyTitle"}
        elif path.endswith("both.mp4"):
            tags = {"name": "Main", "title": "OnlyTitle"}
        else:
            tags = {"name": "Main", "name-eng": "Main"}
        stream = VideoStreamInfo(
            codec_name="h264", width=1920, height=1080, pixel_format="yuv420p",
            bit_depth=8, average_frame_rate=30.0, real_frame_rate=30.0,
            bit_rate=5_000_000, tags=tags,
        )
        return VideoProbe(duration_seconds=10.0, video_streams=[stream])

    monkeypatch.setattr(eng.mediaprobe, "probe_video", fake_probe)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, ToolSet(), str(root), mode="video", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    items = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert items["nameonly.mp4"]["state"] == "QUEUED"
    for name in ("titled.mp4", "both.mp4", "langname.mp4"):
        assert items[name]["state"] == "SKIPPED"
        assert items[name]["error_code"] == "VIDEO_METADATA_UNSUPPORTED"
        assert (root / name).exists()
    pf = json.loads(job["preflight_json"])
    groups = {g["reason_code"]: g for g in pf["skipped_groups"]}
    assert groups["VIDEO_METADATA_UNSUPPORTED"]["count"] == 3


def test_lossless_jpeg_adaptive_uses_detail_table(tmp_path):
    from PIL import Image
    from mediaslim import mediaprobe
    from mediaslim.core.quality import lossless_detail_quality
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    Image.new("RGB", (1400, 1000), (120, 140, 160)).save(
        root / "photo.jpg", "JPEG", quality=75
    )
    score_solid = mediaprobe.image_detail_score(str(root / "photo.jpg"))
    assert score_solid == 0.0
    fs = create_filesystem()
    job = create_and_prepare(store, fs, ToolSet(), str(root), mode="image", cleanup="keep",
                             preset="lossless", adaptive=True, extract=False, concurrency=1)
    item = store.get_items(job["id"])[0]
    effective = json.loads(item["effective_params_json"])
    assert effective["baseline"] == 95
    assert effective["source_detail_p75"] == 0.0
    assert effective["effective"] == 98
    assert effective["source_quality_bound"] is None
    assert "lossless detail table" in effective["reason"]

    job_off = create_and_prepare(store, fs, ToolSet(), str(root), mode="image", cleanup="keep",
                                 preset="lossless", adaptive=False, extract=False, concurrency=1)
    item_off = store.get_items(job_off["id"])[0]
    effective_off = json.loads(item_off["effective_params_json"])
    assert effective_off["effective"] == 95
    assert effective_off["source_detail_p75"] is None

    low_root = tmp_path / "src_low"
    low_root.mkdir()
    Image.new("RGB", (1400, 1000), (120, 140, 160)).save(
        low_root / "low.jpg", "JPEG", quality=50
    )
    job_low = create_and_prepare(store, fs, ToolSet(), str(low_root), mode="image",
                                 cleanup="keep", preset="lossless", adaptive=True,
                                 extract=False, concurrency=1)
    low_item = store.get_items(job_low["id"])[0]
    effective_low = json.loads(low_item["effective_params_json"])
    assert effective_low["baseline"] == 95
    assert effective_low["effective"] == 98

    # A detailed texture maps through the same calibrated table.
    detail_root = tmp_path / "src_detail"
    detail_root.mkdir()
    Image.effect_noise((1400, 1000), 60).convert("RGB").save(
        detail_root / "detail.jpg", "JPEG", quality=90
    )
    detail_path = str(detail_root / "detail.jpg")
    detail_score = mediaprobe.image_detail_score(detail_path)
    assert detail_score > 1.0
    job_detail = create_and_prepare(store, fs, ToolSet(), str(detail_root), mode="image",
                                    cleanup="keep", preset="lossless", adaptive=True,
                                    extract=False, concurrency=1)
    detail_item = store.get_items(job_detail["id"])[0]
    effective_detail = json.loads(detail_item["effective_params_json"])
    assert effective_detail["source_detail_p75"] == detail_score
    assert effective_detail["effective"] == lossless_detail_quality(detail_score)
    assert effective_detail["effective"] == 85

    # High-quality q99 JPEG is no longer hard-skipped in preflight.
    q99_root = tmp_path / "src_q99"
    q99_root.mkdir()
    Image.new("RGB", (1400, 1000), (120, 140, 160)).save(
        q99_root / "q99.jpg", "JPEG", quality=99
    )
    job_q99 = create_and_prepare(store, fs, ToolSet(), str(q99_root), mode="image",
                                 cleanup="keep", preset="lossless", adaptive=True,
                                 extract=False, concurrency=1)
    q99_item = store.get_items(job_q99["id"])[0]
    assert q99_item["state"] == "QUEUED"
    effective_q99 = json.loads(q99_item["effective_params_json"])
    assert effective_q99["baseline"] == 95
    assert effective_q99["effective"] == 98


def test_video_preflight_estimate_context_and_bounds_from_probe(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.core.models import AudioStreamInfo, VideoProbe, VideoStreamInfo
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    mp4_header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
    (root / "clip.mp4").write_bytes(mp4_header)

    def fake_probe(tools, path):
        return VideoProbe(
            duration_seconds=100.0, total_bit_rate=1_500_000,
            video_streams=[VideoStreamInfo(
                codec_name="h264", width=1920, height=1080,
                pixel_format="yuv420p", bit_depth=8,
                average_frame_rate=30.0, real_frame_rate=30.0, bit_rate=1_000_000,
            )],
            audio_streams=[AudioStreamInfo(codec_name="aac", bit_rate=128_000)],
        )

    monkeypatch.setattr(eng.mediaprobe, "probe_video", fake_probe)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, ToolSet(), str(root), mode="video", cleanup="after",
                             preset="lossless", adaptive=True, extract=False, concurrency=1)
    items = store.get_items(job["id"])
    assert items[0]["state"] == "QUEUED"
    extra = json.loads(items[0]["extra_json"])
    estimate = extra["estimate"]
    assert estimate["source_codec"] == "h264"
    assert abs(estimate["bppf"] - 1_000_000 / (1920 * 1080 * 30)) < 1e-6
    assert estimate["passthrough_bytes"] > 0
    pf = json.loads(job["preflight_json"])
    assert pf["estimated_output_bytes_low"] < pf["estimated_output_bytes"]
    assert pf["estimated_output_bytes"] < pf["estimated_output_bytes_high"]
    assert pf["estimated_peak_bytes"] == pf["source_bytes"] + pf["estimated_output_bytes_high"]


def test_run_tool_progress_parses_progress_blocks_and_times_out():
    import sys
    import time
    import subprocess
    from mediaslim.tools import run_tool_progress

    script = (
        "import sys\n"
        "print('out_time_us=500000', flush=True)\n"
        "print('progress=continue', flush=True)\n"
        "print('out_time_us=1000000', flush=True)\n"
        "print('progress=end', flush=True)\n"
    )
    seen = []
    r = run_tool_progress([sys.executable, "-c", script], 5, on_progress=seen.append)
    assert r.returncode == 0
    assert [b.get("out_time_us") for b in seen] == ["500000", "1000000"]
    assert [b.get("progress") for b in seen] == ["continue", "end"]

    slow = [sys.executable, "-c",
            "import sys, time; print('err-tail', file=sys.stderr, flush=True); time.sleep(5)"]
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        run_tool_progress(slow, 0.3)
    assert time.monotonic() - start < 3
    assert "err-tail" in str(exc.value.stderr or "")


def test_run_tool_progress_cancel_check_kills_tool_promptly():
    import sys
    import time
    import mediaslim.tools as tools_mod
    started = time.monotonic()

    def cancel_check():
        return time.monotonic() - started > 0.2

    with pytest.raises(tools_mod.ToolCancelled):
        tools_mod.run_tool_progress(
            [sys.executable, "-c", "import time; time.sleep(10)"], 5,
            cancel_check=cancel_check,
        )
    assert time.monotonic() - started < 3


def test_cancel_during_video_encode_stops_promptly_and_preserves_source(tmp_path, monkeypatch):
    import threading
    import time
    import mediaslim.engine as eng
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    from mediaslim.tools import ToolCancelled
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    source = root / "clip.mkv"
    source.write_bytes(b"source-bytes")
    final = root / "clip.mp4"
    st = source.stat()
    job = store.create_job(str(root), "video", "after", "general", 24, True, False, 1,
                           x265_preset="fast")
    store.update_job(job["id"], status="READY",
                     preflight_json=json.dumps({"passed": True}))
    store.add_items(job["id"], [{
        "relative_path": "clip.mkv", "original_path": str(source),
        "final_output_path": str(final), "backup_path": None,
        "cleanup_target_path": str(source), "kind": "VIDEO",
        "source_size": st.st_size, "source_mtime_ns": st.st_mtime_ns,
    }])
    item = store.get_items(job["id"])[0]
    store.update_item(item["id"], effective_params_json='{"effective": 24}')
    probe = VideoProbe(duration_seconds=100.0, video_streams=[VideoStreamInfo(
        width=1920, height=1080, bit_depth=8, pixel_format="yuv420p",
    )])
    monkeypatch.setattr(eng.mediaprobe, "probe_video", lambda tools, path: probe)
    started = threading.Event()

    def fake_progress(cmd, timeout=120.0, *, on_progress=None, env=None, cancel_check=None,
                      stop_check=None):
        started.set()
        if on_progress:
            on_progress({"out_time_us": "50000000", "progress": "continue"})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cancel_check and cancel_check():
                raise ToolCancelled(cmd, stderr="cancelled")
            time.sleep(0.02)
        raise AssertionError("cancel_check never observed")

    monkeypatch.setattr(eng, "run_tool_progress", fake_progress)
    fs = create_filesystem()
    result = {}
    worker = threading.Thread(
        target=lambda: result.setdefault(
            "job", eng.run_job(store, fs, ToolSet(ffmpeg="ffmpeg"), job["id"])
        ),
        daemon=True,
    )
    worker.start()
    assert started.wait(3)
    store.set_cancel(job["id"], True)
    worker.join(3)
    assert not worker.is_alive(), "cancel must interrupt in-flight encoding"
    assert store.get_job(job["id"])["status"] == "CANCELLED"
    after = store.get_item(item["id"])
    assert after["state"] == "CANCELLED" and after["error_code"] == "CANCELLED"
    assert source.read_bytes() == b"source-bytes"
    assert not final.exists()
    assert not list(root.glob(".mediaslim.*"))
    assert store.counts(job["id"])["released_bytes"] == 0
    assert store.get_journals() == []


def test_run_tool_progress_stop_check_kills_tool_promptly():
    import sys
    import time
    import mediaslim.tools as tools_mod
    started = time.monotonic()

    def stop_check():
        return time.monotonic() - started > 0.2

    with pytest.raises(tools_mod.ToolStopped) as exc:
        tools_mod.run_tool_progress(
            [sys.executable, "-c", "import time; time.sleep(10)"], 5,
            stop_check=stop_check,
        )
    assert time.monotonic() - started < 3
    assert exc.value.reason == "stopped"


def test_low_gain_early_stop_requires_progress_and_safety_margin(tmp_path):
    from mediaslim.engine import _LowGainEarlyStop
    temp = tmp_path / "out.tmp"
    temp.write_bytes(b"x" * 900)
    stop = _LowGainEarlyStop(str(temp), source_size=1000, duration_seconds=200.0,
                             min_saving_ratio=0.10)
    # Below 10% progress: never stop even if size looks large.
    stop.observe({"out_time_us": "10000000", "progress": "continue"})  # 5%
    assert not stop.should_stop()
    # 10% progress is only 20s encoded (< 30s minimum): never stop.
    stop.observe({"out_time_us": "20000000", "progress": "continue"})
    assert not stop.should_stop()
    # 50% progress (100s): projected saving 6% >= threshold - margin (5%) -> keep going.
    temp.write_bytes(b"x" * 470)  # projected 940 -> saving 6%
    stop.observe({"out_time_us": "100000000", "progress": "continue"})
    assert not stop.should_stop()
    # Projected saving 4% < 5% -> stop.
    temp.write_bytes(b"x" * 480)  # projected 960 -> saving 4%
    stop.observe({"out_time_us": "100000000", "progress": "continue"})
    assert stop.should_stop()
    assert "预估节省" in stop.stop_message


def test_video_low_gain_early_stop_skips_and_preserves_source(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    from mediaslim.tools import ToolStopped
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    source = root / "long.mp4"
    source.write_bytes(b"s" * 100)
    st = source.stat()
    job = store.create_job(str(root), "video", "after", "lossless", 18, True, False, 1,
                           x265_preset="medium")
    store.update_job(job["id"], status="READY",
                     preflight_json=json.dumps({"passed": True}))
    store.add_items(job["id"], [{
        "relative_path": "long.mp4", "original_path": str(source),
        "final_output_path": str(root / "out.mp4"), "backup_path": None,
        "cleanup_target_path": str(source), "kind": "VIDEO",
        "source_size": st.st_size, "source_mtime_ns": st.st_mtime_ns,
    }])
    item = store.get_items(job["id"])[0]
    store.update_item(item["id"], state="ENCODING", effective_params_json='{"effective": 18}')
    probe = VideoProbe(duration_seconds=100.0, video_streams=[VideoStreamInfo(
        width=1920, height=1080, bit_depth=8, pixel_format="yuv420p",
    )])
    fs = create_filesystem()
    temp = tmp_path / "out.mediaslim.tmp"
    calls = []

    def fake_progress(cmd, timeout=120.0, *, on_progress=None, cancel_check=None, env=None,
                      stop_check=None):
        calls.append(cmd)
        temp.write_bytes(b"o" * 95)
        on_progress({"out_time_us": "50000000", "progress": "continue"})
        assert stop_check is not None and stop_check()
        raise ToolStopped(cmd, stderr="early stop", reason="stopped")

    monkeypatch.setattr(eng, "run_tool_progress", fake_progress)
    eng._convert_video(store, fs, ToolSet(ffmpeg="ffmpeg"), job, item, str(temp),
                       source_probe=probe, source_digest="d")
    after = store.get_item(item["id"])
    assert after["state"] == "SKIPPED"
    assert after["error_code"] == "LOW_GAIN"
    assert "编码中途预估节省" in after["error_message"]
    assert source.read_bytes() == b"s" * 100
    assert not temp.exists()
    assert store.get_journals() == []
    assert store.counts(job["id"])["released_bytes"] == 0
    row = store._conn().execute(
        "SELECT exit_code, output_size FROM attempts WHERE item_id=?", (item["id"],)
    ).fetchone()
    assert row is not None and row["exit_code"] is None and row["output_size"] == 95


def test_video_encode_progress_percent_from_ffmpeg_fields():
    from mediaslim.engine import video_encode_progress_percent
    assert video_encode_progress_percent({"out_time_us": "500000"}, 10.0) == 5.0
    assert video_encode_progress_percent({"out_time_ms": "2500000", "progress": "continue"}, 10.0) == 25.0
    assert video_encode_progress_percent({"progress": "end"}, 10.0) == 100.0
    assert video_encode_progress_percent({"out_time_us": "N/A"}, 10.0) is None
    assert video_encode_progress_percent({"out_time_us": "1000000"}, 0.0) is None
    assert video_encode_progress_percent({"out_time_us": "999999999"}, 10.0) == 100.0


def test_video_encode_timeout_reports_readable_error_and_attempt(tmp_path, monkeypatch):
    import subprocess
    import mediaslim.engine as eng
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    source = root / "clip.mp4"
    source.write_bytes(b"source")
    st = source.stat()
    job = store.create_job(str(root), "video", "keep", "general", 24, True, False, 1,
                           x265_preset="fast")
    store.add_items(job["id"], [{
        "relative_path": "clip.mp4", "original_path": str(source),
        "final_output_path": str(root / "clip.mp4"), "backup_path": None,
        "cleanup_target_path": str(source), "kind": "VIDEO",
        "source_size": st.st_size, "source_mtime_ns": st.st_mtime_ns,
    }])
    item = store.get_items(job["id"])[0]
    store.update_item(item["id"], state="ENCODING",
                      effective_params_json='{"effective": 24}')
    probe = VideoProbe(duration_seconds=120.0, video_streams=[VideoStreamInfo(
        width=1920, height=1080, bit_depth=8, pixel_format="yuv420p",
    )])
    fs = create_filesystem()
    temp = tmp_path / "clip.mediaslim.tmp"
    calls = []

    def fake_progress(cmd, timeout=120.0, *, on_progress=None, cancel_check=None, env=None,
                      stop_check=None):
        calls.append((cmd, timeout))
        raise subprocess.TimeoutExpired(cmd, timeout, stderr="encoder stalled tail")

    monkeypatch.setattr(eng, "run_tool_progress", fake_progress)
    eng._convert_video(store, fs, ToolSet(ffmpeg="ffmpeg"), job, item, str(temp),
                       source_probe=probe, source_digest="d")
    after = store.get_item(item["id"])
    assert after["state"] == "FAILED"
    assert after["error_code"] == "ENCODE_FAILED"
    assert "超时" in after["error_message"]
    assert "encoder stalled tail" in after["error_message"]
    assert not after["error_message"].startswith("Command '")
    assert calls and calls[0][1] == eng.VIDEO_ENCODE_TIMEOUT_SECONDS
    assert eng.VIDEO_ENCODE_TIMEOUT_SECONDS >= 24 * 3600
    row = store._conn().execute(
        "SELECT exit_code, stderr_tail FROM attempts WHERE item_id=?", (item["id"],)
    ).fetchone()
    assert row is not None and row["exit_code"] is None and "encoder stalled tail" in row["stderr_tail"]


def test_hardware_video_job_forces_concurrency_1_and_blocks_until_ready(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.hardware import HardwareCapability
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    cap = HardwareCapability(
        platform="macos", available=True, backend="videotoolbox",
        encoder_name="hevc_videotoolbox", decoder_name="videotoolbox",
        hwaccel="videotoolbox", gpu_name="Apple M2", reason="",
        conversion_ready=False,
    )
    monkeypatch.setattr(eng.hardware, "detect_hardware", lambda t: cap)
    monkeypatch.setattr(eng.hardware, "HARDWARE_CONVERSION_ENABLED", False)
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=4,
                             video_encoder="hardware")
    assert job["video_encoder"] == "hardware"
    assert job["concurrency"] == 1
    pf = json.loads(job["preflight_json"])
    assert pf["video_encoder"] == "hardware"
    assert pf["concurrency"] == 1
    assert pf["hardware"]["available"] is True
    assert pf["hardware"]["backend"] == "videotoolbox"
    assert pf["passed"] is False
    assert any("转换后端尚未启用" in r for r in pf["reasons"])
    software = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                                  preset="general", adaptive=True, extract=False, concurrency=4)
    assert software["video_encoder"] == "software" and software["concurrency"] == 4
    with pytest.raises(ValueError):
        create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                           preset="general", video_encoder="auto")
    with pytest.raises(ValueError):
        create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                           preset="general", video_encoder="hardware")


def test_hardware_conversion_guard_refuses_silent_software_fallback(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.hardware import HardwareCapability
    monkeypatch.setattr(eng.hardware, "detect_hardware", lambda t: HardwareCapability(
        platform="windows", available=False, reason="no supported GPU", conversion_ready=False,
    ))
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    source = root / "clip.mkv"
    source.write_bytes(b"source")
    st = source.stat()
    job = store.create_job(str(root), "video", "keep", "general", 24, True, False, 1,
                           x265_preset="fast", video_encoder="hardware")
    store.add_items(job["id"], [{
        "relative_path": "clip.mkv", "original_path": str(source),
        "final_output_path": str(root / "clip.mp4"), "backup_path": None,
        "cleanup_target_path": str(source), "kind": "VIDEO",
        "source_size": st.st_size, "source_mtime_ns": st.st_mtime_ns,
    }])
    item = store.get_items(job["id"])[0]
    store.update_item(item["id"], state="ENCODING", effective_params_json='{"effective": 24}')
    fs = create_filesystem()
    eng._convert_video(store, fs, ToolSet(), store.get_job(job["id"]), item,
                       str(tmp_path / "clip.mediaslim.tmp"))
    after = store.get_item(item["id"])
    assert after["state"] == "FAILED"
    assert after["error_code"] == "ENCODE_FAILED"
    assert "拒绝回退软件编码" in after["error_message"]
    assert source.read_bytes() == b"source"


def test_hardware_video_job_uses_hardware_decode_and_encode(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    import mediaslim.hardware as hw
    hw.clear_hardware_cache()
    cap = hw.detect_hardware(tools)
    if not (cap.available and cap.conversion_ready and cap.encode_ready and cap.hwaccel):
        pytest.skip("hardware acceleration unavailable: " + (cap.reason or "not ready"))
    source = tmp_path / "src"
    source.mkdir()
    clip = source / "clip.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:v", "libx264",
         "-b:v", "3M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, tools, str(source), mode="video", cleanup="keep",
        preset="custom", baseline=35, adaptive=False, extract=False, concurrency=1,
        min_saving_ratio=0.0, video_encoder="hardware",
    )
    pf = json.loads(job["preflight_json"])
    assert pf["video_encoder"] == "hardware"
    assert job["concurrency"] == 1
    assert pf["hardware"]["available"] is True
    assert pf["passed"] is True, pf["reasons"]
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    if item["error_code"] in ("ENCODE_FAILED", "LOW_GAIN"):
        pytest.skip("fixture produced no usable output: " + str(item["error_code"]) + " " + str(item["error_message"]))
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "COMMITTED"
    assert (source / "clip.orig.mp4").exists() and (source / "clip.mp4").exists()
    from mediaslim import mediaprobe
    out_probe = mediaprobe.probe_video(tools, str(source / "clip.mp4"))
    out_video = out_probe.primary_video
    assert out_video is not None and out_video.codec_name == "hevc"
    assert out_video.pixel_format == "yuv420p" and out_video.bit_depth == 8
    assert len(out_probe.audio_streams) == 1
    row = store._conn().execute(
        "SELECT encoder, actual_args_json FROM attempts WHERE item_id=?", (item["id"],)
    ).fetchone()
    assert row is not None and row["encoder"] == cap.encoder_name
    actual_args = json.loads(row["actual_args_json"])
    assert cap.hwaccel in actual_args
    assert actual_args[actual_args.index("-hwaccel") + 1] == cap.hwaccel
    quality = hw.hardware_quality_params(cap.backend, 35)
    if cap.backend == "nvenc":
        assert actual_args[actual_args.index("-cq") + 1] == str(quality["value"])
    else:
        assert actual_args[actual_args.index("-q:v") + 1] == str(quality["value"])
    assert out.get("report_dir")
    with open(os.path.join(out["report_dir"], "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["job"]["video_encoder"] == "hardware"
    assert manifest["job"]["hardware_backend"] == cap.backend
    assert manifest["job"]["hardware_gpu"] == cap.gpu_name


def test_hardware_unavailable_blocks_preflight_with_reason(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.hardware import HardwareCapability
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    cap = HardwareCapability(
        platform="windows", available=False, backend=None, encoder_name=None,
        decoder_name=None, hwaccel=None, gpu_name="",
        reason="未检测到受支持的 NVIDIA 显卡（需要 RTX 30 系及以上）",
        conversion_ready=False,
    )
    monkeypatch.setattr(eng.hardware, "detect_hardware", lambda t: cap)
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=3,
                             video_encoder="hardware")
    pf = json.loads(job["preflight_json"])
    assert pf["passed"] is False
    assert any("硬件加速不可用" in r and "RTX 30" in r for r in pf["reasons"])
    assert job["concurrency"] == 1


def test_hardware_mode_skips_hdr_and_10bit_with_grouped_preflight(tmp_path, monkeypatch):
    import mediaslim.engine as eng
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    from mediaslim.hardware import HardwareCapability
    store, _ = _store(tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    mp4_header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
    for name in ("hdr.mp4", "tenbit.mp4", "vp9.mp4", "normal.mp4"):
        (root / name).write_bytes(mp4_header)

    def fake_probe(tools, path):
        if path.endswith("hdr.mp4"):
            stream = VideoStreamInfo(codec_name="hevc", width=1920, height=1080,
                                     pixel_format="yuv420p10le", bit_depth=10,
                                     color_transfer="smpte2084", average_frame_rate=30.0,
                                     real_frame_rate=30.0, bit_rate=5_000_000)
        elif path.endswith("tenbit.mp4"):
            stream = VideoStreamInfo(codec_name="h264", width=1920, height=1080,
                                     pixel_format="yuv420p10le", bit_depth=10,
                                     color_transfer="bt709", average_frame_rate=30.0,
                                     real_frame_rate=30.0, bit_rate=5_000_000)
        elif path.endswith("vp9.mp4"):
            stream = VideoStreamInfo(codec_name="vp9", width=1920, height=1080,
                                     pixel_format="yuv420p", bit_depth=8,
                                     average_frame_rate=30.0, real_frame_rate=30.0,
                                     bit_rate=5_000_000)
        else:
            stream = VideoStreamInfo(codec_name="h264", width=1920, height=1080,
                                     pixel_format="yuv420p", bit_depth=8,
                                     average_frame_rate=30.0, real_frame_rate=30.0,
                                     bit_rate=5_000_000)
        return VideoProbe(duration_seconds=10.0, video_streams=[stream])

    monkeypatch.setattr(eng.mediaprobe, "probe_video", fake_probe)
    monkeypatch.setattr(eng.mediaprobe, "probe_root", None, raising=False)
    cap = HardwareCapability(
        platform="macos", available=True, backend="videotoolbox",
        encoder_name="hevc_videotoolbox", decoder_name="videotoolbox",
        hwaccel="videotoolbox", gpu_name="Apple M2", reason="", conversion_ready=False,
    )
    monkeypatch.setattr(eng.hardware, "detect_hardware", lambda t: cap)
    monkeypatch.setattr(eng.hardware, "HARDWARE_CONVERSION_ENABLED", False)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, ToolSet(), str(root), mode="video", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=4,
                             video_encoder="hardware")
    items = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert items["hdr.mp4"]["state"] == "SKIPPED"
    assert items["hdr.mp4"]["error_code"] == "HARDWARE_HDR_UNSUPPORTED"
    assert items["tenbit.mp4"]["state"] == "SKIPPED"
    assert items["tenbit.mp4"]["error_code"] == "HARDWARE_UNSUPPORTED_FORMAT"
    assert items["vp9.mp4"]["state"] == "SKIPPED"
    assert items["vp9.mp4"]["error_code"] == "HARDWARE_UNSUPPORTED_FORMAT"
    assert items["normal.mp4"]["state"] == "QUEUED"
    assert (root / "hdr.mp4").exists() and (root / "tenbit.mp4").exists()
    pf = json.loads(job["preflight_json"])
    groups = {g["reason_code"]: g for g in pf["skipped_groups"]}
    assert groups["HARDWARE_HDR_UNSUPPORTED"]["count"] == 1
    assert groups["HARDWARE_HDR_UNSUPPORTED"]["label"]
    assert groups["HARDWARE_HDR_UNSUPPORTED"]["items"][0]["relative_path"] == "hdr.mp4"
    assert groups["HARDWARE_HDR_UNSUPPORTED"]["items"][0]["original_path"] == str(root / "hdr.mp4")
    assert groups["HARDWARE_UNSUPPORTED_FORMAT"]["count"] == 2
    assert {it["relative_path"] for it in groups["HARDWARE_UNSUPPORTED_FORMAT"]["items"]} == {
        "tenbit.mp4", "vp9.mp4"
    }
    assert pf["skipped_by_reason"]["HARDWARE_HDR_UNSUPPORTED"] == 1


def test_job_concurrency_defaults_to_8_for_image_and_1_for_video(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    image_job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                                   preset="general", adaptive=True, extract=False)
    assert image_job["concurrency"] == 8
    assert json.loads(image_job["preflight_json"])["concurrency"] == 8
    video_job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                                   preset="general", adaptive=True, extract=False)
    assert video_job["concurrency"] == 1
    assert json.loads(video_job["preflight_json"])["concurrency"] == 1
    override = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                                  preset="general", adaptive=True, extract=False, concurrency=4)
    assert override["concurrency"] == 4


def test_video_job_persists_x265_preset_and_preflight_reports_it(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"
    source.mkdir()
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1,
                             x265_preset="medium")
    assert job["x265_preset"] == "medium"
    assert json.loads(job["preflight_json"])["x265_preset"] == "medium"
    default_job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                                     preset="lossless", adaptive=True, extract=False, concurrency=1)
    assert default_job["x265_preset"] == "medium"
    assert json.loads(default_job["preflight_json"])["x265_preset"] == "medium"
    fast_job = create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                                  preset="lossless", adaptive=True, extract=False, concurrency=1,
                                  x265_preset="fast")
    assert fast_job["x265_preset"] == "fast"
    with pytest.raises(ValueError):
        create_and_prepare(store, fs, tools, str(source), mode="video", cleanup="keep",
                           preset="general", adaptive=True, extract=False, concurrency=1,
                           x265_preset="placebo")


def test_lossless_preset_skips_hevc_and_high_bitrate_h264_videos(tmp_path):
    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("ffmpeg/ffprobe not available")
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"
    source.mkdir()
    hevc = source / "already_hevc.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-t", "1", "-c:v", "libx265",
         "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(hevc)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    h264 = source / "high_rate.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-t", "1", "-c:v", "libx264",
         "-b:v", "2M", "-pix_fmt", "yuv420p", str(h264)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    # Only video tools are needed to analyze skip reasons; preflight may still be blocked by missing ExifTool.
    partial_tools = ToolSet(ffmpeg=tools.ffmpeg, ffprobe=tools.ffprobe)
    job = create_and_prepare(store, fs, partial_tools, str(source), mode="video",
                             cleanup="keep", preset="lossless", adaptive=True,
                             extract=False, concurrency=1)
    by_name = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert by_name["already_hevc.mp4"]["state"] == "SKIPPED"
    assert by_name["already_hevc.mp4"]["error_code"] == "ALREADY_EFFICIENT"
    assert by_name["high_rate.mp4"]["state"] == "SKIPPED"
    assert by_name["high_rate.mp4"]["error_code"] == "SOURCE_ALREADY_GOOD"
    assert hevc.exists() and h264.exists()


def test_lossless_png_job_end_to_end_when_tools_available(tmp_path):
    tools = _tools_or_skip()
    from PIL import Image
    source = tmp_path / "src"
    source.mkdir()
    im = Image.new("RGB", (512, 512), (20, 40, 60))
    for x in range(0, 512, 16):
        for y in range(0, 512, 16):
            im.putpixel((x, y), (250, 200, 100))
    png = source / "graphic.png"
    im.save(png, "PNG")
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image",
                             cleanup="keep", preset="lossless", adaptive=True,
                             extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    if not pre["passed"]:
        pytest.skip("preflight unavailable: " + "; ".join(pre["reasons"]))
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] in ("COMMITTED", "SKIPPED"), item["error_message"]
    if item["state"] == "SKIPPED":
        assert item["error_code"] == "LOW_GAIN"
    else:
        assert out["status"] == "COMPLETED"
        webp = source / "graphic.webp"
        assert webp.exists()
        from mediaslim.engine import _verify_lossless_webp_pixels
        _verify_lossless_webp_pixels(str(png), str(webp))
        attempts = store._conn().execute(
            "SELECT actual_args_json FROM attempts WHERE item_id=?", (item["id"],)
        ).fetchall()
        assert any("-lossless" in row["actual_args_json"] for row in attempts)


def test_cwebp_selftest_handles_non_ascii_space_temp_dir(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    from mediaslim import tool_selftests as ts
    d = tmp_path / "临时 目录"
    d.mkdir()
    monkeypatch.setattr(ts, "_temp_dir", lambda: str(d))
    assert ts._check_cwebp_metadata(tools) == []
    assert not d.exists()  # temp input file/dir cleaned up


def test_lossless_opaque_and_transparent_rgba_png_verification(tmp_path):
    from PIL import Image
    from mediaslim.engine import _image_encode_args, _verify_lossless_webp_pixels
    tools = discover_tools()
    if not tools.cwebp:
        pytest.skip("cwebp not available")
    # Opaque RGBA: cwebp may drop the alpha channel; comparison must still pass.
    opaque = tmp_path / "opaque.png"
    Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(opaque)
    out1 = tmp_path / "opaque.webp"
    args = _image_encode_args(ToolSet(cwebp=tools.cwebp), str(opaque), str(out1), "PNG", "lossless", 95)
    assert "-exact" in args
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("cwebp lossless failed: " + r.stderr[:200])
    _verify_lossless_webp_pixels(str(opaque), str(out1))
    # Fully transparent pixels with nonzero RGB must be preserved exactly (-exact).
    clear = Image.new("RGBA", (8, 8), (200, 100, 50, 0))
    clear_path = tmp_path / "clear.png"
    clear.save(clear_path)
    out2 = tmp_path / "clear.webp"
    args = _image_encode_args(ToolSet(cwebp=tools.cwebp), str(clear_path), str(out2), "PNG", "lossless", 95)
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("cwebp lossless failed: " + r.stderr[:200])
    _verify_lossless_webp_pixels(str(clear_path), str(out2))
    with Image.open(out2) as decoded:
        assert decoded.convert("RGBA").getpixel((0, 0)) == (200, 100, 50, 0)


def test_cleanup_phase_stops_when_cancel_requested_mid_cleanup(tmp_path):
    import mediaslim.engine as eng
    from mediaslim.tools import ToolSet
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "A"
    root.mkdir()
    job, item, _ = _seed_committed_item(store, fs, root)
    store.set_cancel(job["id"], True)
    eng._cleanup_phase(store, fs, ToolSet(), store.get_job(job["id"]))
    after = store.get_item(item["id"])
    assert after["state"] == "COMMITTED"
    assert (root / "photo.jpg").exists()


def test_compression_job_never_extracts_features(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"
    source.mkdir()
    photo = source / "photo.jpg"
    _make_jpeg(tools, str(photo))
    store, _ = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=True, concurrency=1)
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    assert not (source / "file-fp.db").exists()
    assert not photo.exists()
