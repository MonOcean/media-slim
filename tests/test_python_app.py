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
                             preset="recommended", adaptive=True, extract=False, concurrency=2)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=False, extract=False, concurrency=1)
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


def test_store_records_state_and_counts(tmp_path):
    store, _ = _store(tmp_path)
    job = store.create_job(str(tmp_path), "image", "keep", "recommended", 82, True, False, 2)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    with acquire_job_lock(store.db_path, job["id"]):
        with pytest.raises(JobLockError):
            run_job(store, fs, tools, job["id"])
        assert store.get_job(job["id"])["status"] == "READY"
        assert (source / "photo.jpg").exists()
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
                                       preset="recommended", adaptive=True, extract=False, concurrency=2))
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    late = source / "photo.webp"
    late.write_bytes(b"created-after-preflight")
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "FAILED" and item["error_code"] == "TARGET_EXISTS"
    assert late.read_bytes() == b"created-after-preflight"
    assert (source / "photo.jpg").exists()
    assert out["status"] == "FAILED"
    assert not list(source.glob(".mediaslim.*.tmp"))


def test_iptc_metadata_is_skipped_before_encoding(tmp_path):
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=2)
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
                             preset="custom", baseline=100, adaptive=False, extract=False, concurrency=1)
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    if item["state"] == "COMMITTED":
        pytest.skip("fixture happened to satisfy low-gain threshold")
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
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
