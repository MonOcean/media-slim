import json
import os
import sqlite3
import subprocess

import pytest

from mediaslim.app_paths import AppPaths
from mediaslim.core.models import MetadataComparisonResult
from mediaslim.engine import create_and_prepare, run_job, set_metadata_policy
from mediaslim.platforms import create_filesystem
from mediaslim.store import JobStore, utcnow
from mediaslim.tools import discover_tools


def test_store_migrates_old_database_and_persists_metadata_policy(tmp_path):
    db = tmp_path / "jobs-python.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
    CREATE TABLE jobs (id TEXT PRIMARY KEY, root_path TEXT NOT NULL, mode TEXT NOT NULL,
      cleanup TEXT NOT NULL, preset TEXT NOT NULL, baseline INTEGER NOT NULL,
      adaptive INTEGER NOT NULL, extract INTEGER NOT NULL, concurrency INTEGER NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
      pause_requested INTEGER NOT NULL DEFAULT 0, cancel_requested INTEGER NOT NULL DEFAULT 0,
      preflight_json TEXT, error_message TEXT, report_dir TEXT);
    CREATE TABLE metadata_checks (item_id INTEGER PRIMARY KEY, required_fields_json TEXT NOT NULL DEFAULT '[]',
      missing_fields_json TEXT NOT NULL DEFAULT '[]', changed_fields_json TEXT NOT NULL DEFAULT '[]',
      passed INTEGER NOT NULL, source_digest TEXT, output_digest TEXT, checked_at TEXT NOT NULL);
    """)
    conn.execute(
        "INSERT INTO jobs(id,root_path,mode,cleanup,preset,baseline,adaptive,extract,concurrency,"
        "status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-lossless", str(tmp_path), "video", "keep", "lossless", 18, 1, 0, 1,
         "READY", utcnow()),
    )
    conn.execute(
        "INSERT INTO jobs(id,root_path,mode,cleanup,preset,baseline,adaptive,extract,concurrency,"
        "status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-general", str(tmp_path), "video", "keep", "general", 24, 1, 0, 1,
         "READY", utcnow()),
    )
    conn.commit()
    conn.close()
    store = JobStore(str(db))
    assert store.get_job("legacy-lossless")["x265_preset"] == "slow"
    assert store.get_job("legacy-general")["x265_preset"] == "medium"
    assert store.get_job("legacy-lossless")["video_encoder"] == "software"
    assert store.get_job("legacy-general")["video_encoder"] == "software"
    job = store.create_job(str(tmp_path), "image", "keep", "general", 82, True, False, 2,
                           allow_metadata_loss=True, x265_preset="fast")
    assert store.get_job(job["id"])["allow_metadata_loss"] == 1
    assert store.get_job(job["id"])["min_saving_ratio"] == 0.10
    assert store.get_job(job["id"])["x265_preset"] == "fast"
    assert store.get_job(job["id"])["video_encoder"] == "software"
    hw_job = store.create_job(str(tmp_path), "video", "keep", "general", 24, True, False, 1,
                              video_encoder="hardware")
    assert store.get_job(hw_job["id"])["video_encoder"] == "hardware"
    store.add_items(job["id"], [{
        "relative_path": "a.jpg", "original_path": "/tmp/a.jpg",
        "final_output_path": "/tmp/a.webp", "backup_path": None,
        "cleanup_target_path": "/tmp/a.jpg", "kind": "JPEG",
        "source_size": 100, "source_mtime_ns": 1,
    }])
    item = store.get_items(job["id"])[0]
    store.save_metadata_check(item["id"], passed=True, ignored_fields=["IPTC:Keywords"],
                              source_digest="s", output_digest="o")
    check = store.get_metadata_check(item["id"])
    assert json.loads(check["ignored_fields_json"]) == ["IPTC:Keywords"]
    assert check["passed"] == 1


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    return tools


def _store(tmp_path):
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    return JobStore(paths.jobs_db), paths


def _make_jpeg(tools, path):
    from tests_helpers import make_jpeg
    make_jpeg(tools, path)


def _add_iptc(tools, path):
    r = subprocess.run([*tools.exiftool_cmd(), "-overwrite_original",
                        "-IPTC:Keywords=Test", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("ExifTool cannot write IPTC: " + r.stderr[:200])


def test_preflight_lists_unsupported_and_denied_skips_only_bad_file(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    good = source / "good.jpg"; bad = source / "bad.jpg"
    _make_jpeg(tools, str(good)); _make_jpeg(tools, str(bad)); _add_iptc(tools, bad)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1,
                             allow_metadata_loss=False)
    pre = json.loads(job["preflight_json"])
    assert pre["passed"] is True
    assert pre["allow_metadata_loss"] is False
    assert pre["metadata_unsupported_count"] == 1
    assert pre["metadata_unsupported_field_counts"].get("IPTC:Keywords") == 1
    entry = pre["metadata_unsupported_items"][0]
    assert entry["relative_path"] == "bad.jpg" and "IPTC:Keywords" in entry["fields"]
    out = run_job(store, fs, tools, job["id"])
    by_name = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert by_name["good.jpg"]["state"] == "COMMITTED"
    assert by_name["bad.jpg"]["state"] == "SKIPPED"
    assert by_name["bad.jpg"]["error_code"] == "METADATA_UNSUPPORTED"
    assert bad.exists() and not (source / "bad.webp").exists()
    assert (source / "good.webp").exists()


def test_metadata_loss_allowed_by_default_and_huge_lists_are_aggregated(tmp_path, monkeypatch):
    from PIL import Image
    import mediaslim.engine as eng
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    for i in range(25):
        Image.new("RGB", (32, 32), (i, 20, 30)).save(source / f"p{i:02d}.jpg", "JPEG")
    fake_meta = json.dumps([{"SourceFile": "x", "IPTC:Keywords": "Test", "IFD0:Make": "Cam"}])
    monkeypatch.setattr(eng, "_read_metadata", lambda *a, **k: fake_meta)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    assert pre["allow_metadata_loss"] is True
    assert pre["metadata_unsupported_count"] == 25
    assert len(pre["metadata_unsupported_items"]) == 20
    assert pre["metadata_unsupported_field_counts"].get("IPTC:Keywords") == 25
    assert pre["min_saving_percent"] == 10.0


def test_job_min_saving_threshold_is_configurable(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1,
                             min_saving_ratio=0.25)
    pre = json.loads(job["preflight_json"])
    assert pre["min_saving_ratio"] == 0.25 and pre["min_saving_percent"] == 25.0
    assert store.get_job(job["id"])["min_saving_ratio"] == 0.25


def test_allow_metadata_loss_converts_and_reports_ignored_fields(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    bad = source / "bad.jpg"; _make_jpeg(tools, str(bad)); _add_iptc(tools, bad)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    set_metadata_policy(store, job["id"], True)
    assert json.loads(store.get_job(job["id"])["preflight_json"])["allow_metadata_loss"] is True
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "COMMITTED" and (source / "bad.webp").exists()
    check = store.get_metadata_check(item["id"])
    assert check["passed"] == 1
    assert "IPTC:Keywords" in json.loads(check["ignored_fields_json"])
    with open(os.path.join(out["report_dir"], "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["items"][0]["ignored_fields"] and "IPTC:Keywords" in manifest["items"][0]["ignored_fields"]
    assert manifest["job"]["allow_metadata_loss"] is True


def test_allow_metadata_loss_rejects_new_unapproved_fields(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    photo = source / "photo.jpg"; _make_jpeg(tools, str(photo))
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    _add_iptc(tools, photo)
    item = store.get_items(job["id"])[0]
    st = fs.entry(str(photo))
    store.update_item(item["id"], source_size=st.size, source_mtime_ns=st.mtime_ns)
    set_metadata_policy(store, job["id"], True)
    out = run_job(store, fs, tools, job["id"])
    after = store.get_items(job["id"])[0]
    assert after["state"] == "FAILED" and after["error_code"] == "METADATA_UNSUPPORTED"
    assert out["status"] == "FAILED"
    assert photo.exists() and not (source / "photo.webp").exists()


def test_allow_metadata_loss_still_fails_other_metadata_mismatch(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    import mediaslim.engine as eng
    source = tmp_path / "src"; source.mkdir()
    photo = source / "photo.jpg"; _make_jpeg(tools, str(photo)); _add_iptc(tools, photo)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    set_metadata_policy(store, job["id"], True)
    monkeypatch.setattr(eng, "compare_images",
                        lambda a, b, ignored_fields=None: MetadataComparisonResult(False, ["IFD0:Make"], []))
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "FAILED" and item["error_code"] == "METADATA_MISMATCH"
    assert out["status"] == "FAILED"
    assert photo.exists() and not (source / "photo.webp").exists()


def test_metadata_policy_only_allowed_before_run(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    store.update_job(job["id"], status="RUNNING")
    with pytest.raises(ValueError):
        set_metadata_policy(store, job["id"], True)


def test_cli_metadata_policy_toggle(tmp_path):
    from mediaslim import cli
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    store, paths = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="general", adaptive=True, extract=False, concurrency=1)
    assert cli.main(["--data-dir", str(paths.root), "metadata-policy", job["id"], "--allow"]) == 0
    assert store.get_job(job["id"])["allow_metadata_loss"] == 1
    assert store.get_job(job["id"])["min_saving_ratio"] == 0.10
    assert cli.main(["--data-dir", str(paths.root), "metadata-policy", job["id"], "--deny"]) == 0
    assert store.get_job(job["id"])["allow_metadata_loss"] == 0
