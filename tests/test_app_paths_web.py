from __future__ import annotations

import os

import pytest

import mediaslim.app_paths as app_paths
from mediaslim.app_paths import AppPaths, DataDirectoryError, configure_process_temp, resolve_data_paths
from mediaslim.web.server import create_app


def test_default_data_dir_is_sibling_of_executable(tmp_path, monkeypatch):
    exe = tmp_path / "app" / "MediaSlim.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"exe")
    monkeypatch.setattr(app_paths.sys, "platform", "win32")
    monkeypatch.setattr(app_paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_paths.sys, "executable", str(exe))
    assert app_paths._default_candidates() == [str(exe.parent / "MediaSlimData")]

    app_exe = tmp_path / "Apps" / "MediaSlim.app" / "Contents" / "MacOS" / "MediaSlim"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"exe")
    monkeypatch.setattr(app_paths.sys, "platform", "darwin")
    monkeypatch.setattr(app_paths.sys, "executable", str(app_exe))
    assert app_paths._default_candidates() == [str(tmp_path / "Apps" / "MediaSlimData")]


def test_resolve_data_paths_redirects_tempfile_and_env_to_sibling_dir(tmp_path, monkeypatch):
    import shutil
    import tempfile
    monkeypatch.setattr(app_paths.sys, "platform", "win32")
    monkeypatch.setattr(app_paths, "application_dir", lambda: str(tmp_path / "app"))
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    for key in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(key, "")
    paths = resolve_data_paths()
    assert paths.root == str(tmp_path / "app" / "MediaSlimData")
    assert paths.temp == str(tmp_path / "app" / "MediaSlimData" / "tmp")
    assert os.path.isdir(paths.temp) and os.path.isdir(paths.cache)
    assert tempfile.gettempdir() == paths.temp
    for key in ("TMP", "TEMP", "TMPDIR"):
        assert os.environ[key] == paths.temp
    created = tempfile.mkdtemp(prefix="mediaslim-test-")
    try:
        assert os.path.dirname(created) == paths.temp
    finally:
        shutil.rmtree(created, ignore_errors=True)


def test_configure_process_temp_creates_missing_tmp(tmp_path, monkeypatch):
    import tempfile
    paths = AppPaths(str(tmp_path / "data"))
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    for key in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(key, "")
    configure_process_temp(paths)
    assert os.path.isdir(paths.temp)
    assert tempfile.tempdir == paths.temp


def test_data_dir_falls_back_when_first_candidate_is_a_file(tmp_path, monkeypatch):
    blocked = tmp_path / "MediaSlim"
    blocked.write_text("not a directory")
    fallback = tmp_path / "fallback"
    monkeypatch.setattr(app_paths, "_default_candidates", lambda: [str(blocked), str(fallback)])
    paths = resolve_data_paths()
    assert paths.is_fallback
    assert paths.root == str(fallback)
    assert paths.fallback_from == str(blocked)
    assert os.path.isdir(paths.reports) and os.path.isdir(paths.locks)
    assert paths.jobs_db.endswith("jobs-python.db")
    assert "备用数据目录" in (paths.notice or "")


def test_unsupported_platform_is_rejected(monkeypatch, capsys):
    import mediaslim.app_paths as app_paths_mod
    import mediaslim.cli as cli
    monkeypatch.setattr(app_paths_mod.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="仅支持 Windows 和 macOS"):
        app_paths_mod._default_candidates()
    monkeypatch.setattr(cli.sys, "platform", "linux")
    assert cli.main(["version"]) == 2
    assert "仅支持 Windows 和 macOS" in capsys.readouterr().err


def test_explicit_data_dir_is_never_silently_replaced(tmp_path):
    blocked = tmp_path / "MediaSlim"
    blocked.write_text("not a directory")
    with pytest.raises(DataDirectoryError) as exc:
        resolve_data_paths(str(blocked))
    assert str(blocked) in str(exc.value)
    assert "MEDIASLIM_DATA_DIR" in str(exc.value)


def test_web_bootstrap_and_index(tmp_path):
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    app = create_app(paths)
    client = app.test_client()
    r = client.get("/")
    assert r.status_code == 200
    assert b"MediaSlim" in r.data
    b = client.get("/api/bootstrap")
    assert b.status_code == 200
    body = b.get_json()
    assert "jobs" in body and "tools" in body
    assert body["data_dir"] == paths.root
    from mediaslim import __version__
    assert body["version"] == __version__
    assert f"v{__version__}".encode() in r.data
    assert f"app.js?v={__version__}".encode() in r.data
    assert "no-store" in (r.headers.get("Cache-Control") or "")
    js = client.get("/static/app.js")
    assert "no-store" in (js.headers.get("Cache-Control") or "")


def test_package_version_matches_pyproject():
    from pathlib import Path
    from mediaslim import __version__
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{__version__}"' in text


def test_web_prepare_returns_preflight_without_starting_conversion(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools()
    src = tmp_path / "src"
    src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "general", "adaptive": True, "extract": False, "concurrency": 2,
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    d = r.get_json()
    assert d["job"]["status"] == "READY"
    assert d["preflight"]["passed"] is True
    assert (src / "photo.jpg").exists() and not (src / "photo.webp").exists()


def test_web_progress_includes_partial_encoding_progress(tmp_path):
    from mediaslim.store import JobStore, utcnow
    from mediaslim.web.server import Runtime, create_app as make_app
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    runtime = Runtime(paths)
    store = JobStore(paths.jobs_db)
    root = tmp_path / "src"
    root.mkdir()
    job = store.create_job(str(root), "video", "keep", "general", 24, True, False, 1)
    store.update_job(job["id"], status="RUNNING", started_at=utcnow())
    store.add_items(job["id"], [
        {"relative_path": "a.mp4", "original_path": str(root / "a.mp4"),
         "final_output_path": str(root / "a.mp4"), "backup_path": None,
         "cleanup_target_path": str(root / "a.mp4"), "kind": "VIDEO",
         "source_size": 100, "source_mtime_ns": 1},
        {"relative_path": "b.mp4", "original_path": str(root / "b.mp4"),
         "final_output_path": str(root / "b.mp4"), "backup_path": None,
         "cleanup_target_path": str(root / "b.mp4"), "kind": "VIDEO",
         "source_size": 100, "source_mtime_ns": 1},
    ])
    items = store.get_items(job["id"])
    store.update_item(items[0]["id"], state="COMMITTED")
    store.update_item(items[1]["id"], state="ENCODING", encode_progress=50.0)
    client = make_app(runtime).test_client()
    r = client.get(f"/api/jobs/{job['id']}")
    assert r.status_code == 200
    body = r.get_json()
    assert body["progress"] == 75
    enc = [i for i in body["items"] if i["state"] == "ENCODING"][0]
    assert enc["encode_progress"] == 50.0
    js = client.get("/static/app.js")
    assert b"encode_progress" in js.data


def test_web_prepare_concurrency_defaults_by_mode(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools()
    src = tmp_path / "src"
    src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep", "preset": "general",
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    assert r.get_json()["job"]["concurrency"] == 8
    assert r.get_json()["preflight"]["concurrency"] == 8
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "video", "cleanup": "keep", "preset": "general",
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    assert r.get_json()["job"]["concurrency"] == 1
    assert r.get_json()["preflight"]["concurrency"] == 1
    page = client.get("/")
    assert b'id="concurrency"' in page.data
    assert b'value="8"' in page.data


def test_web_hardware_encoder_plumbing_and_bootstrap_capability(tmp_path):
    import json
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    src = tmp_path / "src"
    src.mkdir()
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    b = client.get("/api/bootstrap")
    assert b.status_code == 200
    body = b.get_json()
    assert "hardware" in body and "available" in body["hardware"]
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "video", "cleanup": "keep", "preset": "general",
        "concurrency": 4, "video_encoder": "hardware",
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    d = r.get_json()
    assert d["job"]["video_encoder"] == "hardware"
    assert d["job"]["concurrency"] == 1
    assert d["preflight"]["video_encoder"] == "hardware"
    assert d["preflight"]["concurrency"] == 1
    assert d["preflight"]["hardware"] is not None
    assert isinstance(d["preflight"]["skipped_groups"], list)
    if d["preflight"]["hardware"]["available"] and d["preflight"]["hardware"].get("conversion_ready"):
        assert d["preflight"]["passed"] is True, d["preflight"]["reasons"]
    else:
        assert d["preflight"]["passed"] is False
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "video", "cleanup": "keep", "preset": "general",
        "video_encoder": "auto",
    })
    assert r.status_code == 400
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep", "preset": "general",
        "video_encoder": "hardware",
    })
    assert r.status_code == 400
    page = client.get("/")
    assert b'id="videoEncoder"' in page.data
    js = client.get("/static/app.js")
    assert b"video_encoder" in js.data and b"skipped_groups" in js.data
    tools_json = client.get("/api/tools").get_json()
    assert "hardware" in tools_json


def test_cli_tools_json_includes_hardware_capability(tmp_path, capsys):
    import json
    from mediaslim import cli
    rc = cli.main(["--data-dir", str(tmp_path / "data"), "tools", "--json"])
    assert rc in (0, 4)
    data = json.loads(capsys.readouterr().out)
    assert "hardware" in data and "available" in data["hardware"]


def test_web_prepare_exposes_configurable_video_x265_preset(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools()
    src = tmp_path / "src"
    src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    app = create_app(paths)
    client = app.test_client()
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "general", "adaptive": True, "extract": False, "concurrency": 1,
        "x265_preset": "medium",
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    d = r.get_json()
    assert d["job"]["x265_preset"] == "medium"
    assert d["preflight"]["x265_preset"] == "medium"
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "general", "adaptive": True, "extract": False, "concurrency": 1,
        "x265_preset": "placebo",
    })
    assert r.status_code == 400
    page = client.get("/")
    assert b'id="x265Preset"' in page.data
    for value in (b"veryslow", b"medium", b"fast", b"ultrafast"):
        assert b'value="' + value + b'"' in page.data
    js = client.get("/static/app.js")
    assert b"x265_preset" in js.data


def test_web_metadata_policy_endpoint_updates_job(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools(); src = tmp_path / "src"; src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "general", "adaptive": True, "extract": False, "concurrency": 1,
        "allow_metadata_loss": False,
    })
    assert r.status_code == 200
    job_id = r.get_json()["job"]["id"]
    r = client.post(f"/api/jobs/{job_id}/metadata-policy", json={"allow": True})
    assert r.status_code == 200
    assert r.get_json()["job"]["allow_metadata_loss"] is True
    assert r.get_json()["preflight"]["allow_metadata_loss"] is True
    r = client.post(f"/api/jobs/{job_id}/metadata-policy", json={"allow": "false"})
    assert r.status_code == 400
    r = client.get(f"/api/jobs/{job_id}")
    assert r.get_json()["job"]["allow_metadata_loss"] is True


def test_web_sample_api_creates_and_serves_samples(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools(); src = tmp_path / "src"; src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/samples", json={
        "root_path": str(src), "mode": "image", "preset": "general",
        "baseline": 82, "adaptive": True,
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    sample = r.get_json()
    assert sample["id"] and sample["items"][0]["kind"] == "image"
    item = sample["items"][0]
    r = client.get(f"/api/samples/{sample['id']}")
    assert r.status_code == 200 and r.get_json()["id"] == sample["id"]
    name = item["original_preview"]
    r = client.get(f"/api/samples/{sample['id']}/file/{name}", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and len(r.data) == 10
    r = client.get(f"/api/samples/{sample['id']}/file/..%2Foutside")
    assert r.status_code == 404
    assert (src / "photo.jpg").exists() and not list(src.glob("*.webp"))
    r = client.post("/api/samples", json={
        "root_path": str(src), "mode": "image", "preset": "general",
        "baseline": 82, "adaptive": True, "video_encoder": "hardware",
    })
    assert r.status_code == 400
    r = client.post("/api/samples", json={
        "root_path": str(src), "mode": "image", "preset": "general",
        "baseline": 82, "adaptive": True, "video_encoder": "bogus",
    })
    assert r.status_code == 400


def test_web_ui_contains_new_presets_and_trash_option_and_trash_labels(tmp_path):
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    app = create_app(paths)
    client = app.test_client()
    html = client.get("/").get_data(as_text=True)
    for text in ("无损", "一般", "低质转化", "移入回收站", "cleanupRiskHint", "zoomViewer"):
        assert text in html

    from mediaslim.store import JobStore
    store = JobStore(paths.jobs_db)
    root = tmp_path / "A"
    root.mkdir()
    job = store.create_job(str(root), "image", "trash", "general", 82, True, False, 1)
    store.add_items(job["id"], [{
        "relative_path": "photo.jpg", "original_path": str(root / "photo.jpg"),
        "final_output_path": str(root / "photo.webp"), "backup_path": None,
        "cleanup_target_path": str(root / "photo.jpg"), "kind": "JPEG",
        "source_size": 10, "source_mtime_ns": 1,
    }])
    item = store.get_items(job["id"])[0]
    store.update_item(item["id"], state="CLEANED", trash_path=str(tmp_path / "A-trash" / "photo.jpg"))
    d = client.get(f"/api/jobs/{job['id']}").get_json()
    assert d["job"]["cleanup_label"] == "转换结束后移入回收站"
    assert d["items"][0]["state_label"] == "已移入回收站"


def test_windows_folder_picker_prefers_tkinter_and_hides_console(monkeypatch):
    import base64
    import types
    import mediaslim.web.server as server
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        encoded = base64.b64encode("C:\\Pics 中文".encode("utf-8"))
        return types.SimpleNamespace(returncode=0, stdout=encoded + b"\r\n", stderr=b"")

    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server.sys, "frozen", False, raising=False)
    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server._pick_folder() == "C:\\Pics 中文"
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == server.sys.executable and "-c" in args
    assert "askdirectory" in args[2] and "topmost" in args[2]
    assert "creationflags" in kwargs
    assert "-WindowStyle" not in args and "-NonInteractive" not in args


def test_windows_folder_picker_falls_back_to_powershell(monkeypatch):
    import base64
    import types
    import mediaslim.web.server as server
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == server.sys.executable:
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"no tkinter")
        encoded = base64.b64encode("C:\\Pics".encode("utf-8"))
        return types.SimpleNamespace(returncode=0, stdout=encoded + b"\r\n", stderr=b"")

    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server.sys, "frozen", False, raising=False)
    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server._pick_folder() == "C:\\Pics"
    assert len(calls) == 2
    ps_args, ps_kwargs = calls[1]
    assert "powershell.exe" in ps_args[0]
    assert "ToBase64String" in ps_args[-1] and "ShowDialog" in ps_args[-1]
    assert "-NonInteractive" not in ps_args and "-WindowStyle" not in ps_args
    assert "creationflags" in ps_kwargs


def test_windows_folder_picker_cancel_returns_none(monkeypatch):
    import types
    import mediaslim.web.server as server
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server.sys, "frozen", False, raising=False)
    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server._pick_folder() is None
    assert len(calls) == 1


def test_windows_folder_picker_surfaces_failure(monkeypatch):
    import types
    import mediaslim.web.server as server

    def failing_run(args, **kwargs):
        return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"dialog failed")

    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server.sys, "frozen", True, raising=False)
    monkeypatch.setattr(server.subprocess, "run", failing_run)
    try:
        server._pick_folder()
    except RuntimeError as exc:
        assert "dialog failed" in str(exc)
    else:
        raise AssertionError("picker failure must surface an error")


def test_web_prepare_async_reports_progress(tmp_path):
    import time
    from PIL import Image
    src = tmp_path / "src"
    src.mkdir()
    Image.new("RGB", (80, 60), (20, 40, 60)).save(src / "a.jpg", "JPEG", quality=80)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "general", "adaptive": True, "concurrency": 2, "async": True,
    })
    assert r.status_code == 202, r.get_data(as_text=True)[:300]
    task_id = r.get_json()["taskId"]
    deadline = time.monotonic() + 15
    state = r.get_json()
    while time.monotonic() < deadline:
        state = client.get(f"/api/prepare/status/{task_id}").get_json()
        assert state["status"] in ("running", "completed")
        if state["status"] == "completed":
            break
        time.sleep(0.05)
    assert state["status"] == "completed"
    assert state["percent"] == 100.0
    result = state["result"]
    assert result["job"]["root_path"] == str(src)
    assert result["preflight"]["candidate_count"] == 1
    assert client.get("/api/prepare/status/unknown").status_code == 404
    bad = client.post("/api/prepare", json={"root_path": "", "async": True})
    assert bad.status_code == 400


def test_web_duplicate_extract_and_analyze_endpoints(tmp_path):
    from PIL import Image
    src = tmp_path / "src"
    src.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "a.jpg", "JPEG")
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "b.jpg", "JPEG")
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/features/extract", json={"root_path": str(src), "mode": "both", "concurrency": 4})
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    body = r.get_json()
    assert body["filesSeen"] == 2 and body["computed"] == 2 and body["failed"] == 0
    assert (src / "file-fp.db").is_file()
    r2 = client.get("/api/duplicates", query_string={"root_path": str(src), "threshold": 8})
    assert r2.status_code == 200, r2.get_data(as_text=True)[:300]
    report = r2.get_json()
    assert report["activeRows"] == 2 and len(report["exactGroups"]) == 1
    r3 = client.post("/api/features/extract", json={"root_path": "", "mode": "both"})
    assert r3.status_code == 400


def test_web_duplicate_extract_async_reports_progress(tmp_path):
    import time
    from PIL import Image
    src = tmp_path / "src"
    src.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "a.jpg", "JPEG")
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "b.jpg", "JPEG")
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/features/extract", json={
        "root_path": str(src), "mode": "both", "concurrency": 2, "async": True,
    })
    assert r.status_code == 202, r.get_data(as_text=True)[:300]
    body = r.get_json()
    assert body["taskId"] and body["status"] == "running"
    deadline = time.monotonic() + 10
    state = body
    while time.monotonic() < deadline:
        state = client.get(f"/api/features/extract/status/{body['taskId']}").get_json()
        assert state["status"] in ("running", "completed")
        if state["status"] == "completed":
            break
        time.sleep(0.05)
    assert state["status"] == "completed"
    assert state["percent"] == 100.0
    assert state["result"]["filesSeen"] == 2 and state["result"]["computed"] == 2
    assert (src / "file-fp.db").is_file()
    assert client.get("/api/features/extract/status/unknown").status_code == 404
    bad = client.post("/api/features/extract", json={
        "root_path": str(src), "mode": "both", "concurrency": 0, "async": True,
    })
    assert bad.status_code == 400


def test_open_folder_endpoint_launches_file_manager(tmp_path, monkeypatch):
    import types
    import mediaslim.web.server as server
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return types.SimpleNamespace(pid=1)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    folder = tmp_path / "media"; folder.mkdir()
    client = create_app(paths).test_client()
    r = client.post("/api/open-folder", json={"path": str(folder)})
    assert r.status_code == 200 and r.get_json()["opened"] is True
    assert calls and str(folder) in calls[0][0]
    bad = client.post("/api/open-folder", json={"path": str(tmp_path / "missing")})
    assert bad.status_code == 400
    assert client.post("/api/open-folder", json={"path": ""}).status_code == 400


def test_web_duplicate_analysis_async_completes_and_cancels(tmp_path, monkeypatch):
    import time
    from PIL import Image
    import mediaslim.features as features_mod
    src = tmp_path / "src"
    src.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "a.jpg", "JPEG")
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "b.jpg", "JPEG")
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/features/extract", json={"root_path": str(src), "mode": "image", "concurrency": 2})
    assert r.status_code == 200, r.get_data(as_text=True)

    started = client.post("/api/duplicates/start", json={"root_path": str(src), "threshold": 8})
    assert started.status_code == 202
    task_id = started.get_json()["taskId"]
    deadline = time.monotonic() + 10
    state = {}
    while time.monotonic() < deadline:
        state = client.get(f"/api/duplicates/status/{task_id}").get_json()
        if state["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.03)
    assert state["status"] == "completed", state
    assert len(state["result"]["exactGroups"]) == 1

    # Cancellation path with a controllable slow implementation.
    original = features_mod.analyze_duplicates
    entered = {"flag": False}

    def slow_analyze(root, options=None, cancel_check=None, lock_db_path=None):
        entered["flag"] = True
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cancel_check is not None and cancel_check():
                raise features_mod.FeatureOperationCancelled("用户已取消")
            time.sleep(0.02)
        return original(root, options, cancel_check=cancel_check, lock_db_path=lock_db_path)

    monkeypatch.setattr(features_mod, "analyze_duplicates", slow_analyze)
    started2 = client.post("/api/duplicates/start", json={"root_path": str(src), "threshold": 8})
    assert started2.status_code == 202
    task2 = started2.get_json()["taskId"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not entered["flag"]:
        time.sleep(0.02)
    assert entered["flag"]
    cancelled = client.post(f"/api/duplicates/cancel/{task2}")
    assert cancelled.status_code == 200
    deadline = time.monotonic() + 5
    state2 = {}
    while time.monotonic() < deadline:
        state2 = client.get(f"/api/duplicates/status/{task2}").get_json()
        if state2["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.03)
    assert state2["status"] == "cancelled", state2


def test_web_feature_extract_cancel(tmp_path, monkeypatch):
    import time
    from PIL import Image
    import mediaslim.features as features_mod
    src = tmp_path / "src"
    src.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "a.jpg", "JPEG")
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    client = create_app(paths).test_client()
    entered = {"flag": False}

    def slow_extract(*args, **kwargs):
        entered["flag"] = True
        cancel_check = kwargs.get("cancel_check")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cancel_check is not None and cancel_check():
                raise features_mod.FeatureOperationCancelled("用户已取消")
            time.sleep(0.02)
        raise AssertionError("not cancelled")

    monkeypatch.setattr(features_mod, "extract_features", slow_extract)
    started = client.post("/api/features/extract", json={
        "root_path": str(src), "mode": "image", "concurrency": 1, "async": True,
    })
    assert started.status_code == 202
    task_id = started.get_json()["taskId"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not entered["flag"]:
        time.sleep(0.02)
    assert entered["flag"]
    assert client.post(f"/api/features/extract/cancel/{task_id}").status_code == 200
    state = {}
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get(f"/api/features/extract/status/{task_id}").get_json()
        if state["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.03)
    assert state["status"] == "cancelled", state


def test_web_root_conflict_returns_409(tmp_path):
    import mediaslim.features as features_mod
    from PIL import Image
    from mediaslim.filelock import acquire_root_lock
    src = tmp_path / "src"
    src.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(src / "a.jpg", "JPEG")
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    lock = acquire_root_lock(paths.jobs_db, str(src))
    try:
        client = create_app(paths).test_client()
        r = client.post("/api/features/extract", json={"root_path": str(src), "mode": "image"})
        assert r.status_code == 409
        r2 = client.get("/api/duplicates", query_string={"root_path": str(src)})
        assert r2.status_code == 409
    finally:
        lock.release()


def test_operational_log_is_written_for_conversion_cleanup(tmp_path):
    from mediaslim.oplog import configure_logging
    from mediaslim.engine import create_and_prepare, run_job
    from mediaslim.platforms import create_filesystem
    from mediaslim.store import JobStore
    tools = None
    from mediaslim.tools import discover_tools
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    configure_logging(paths.logs)
    src = tmp_path / "src"
    src.mkdir()
    from PIL import Image
    Image.new("RGB", (320, 240), (10, 20, 30)).save(src / "a.jpg", "JPEG")
    store = JobStore(paths.jobs_db)
    fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(src), mode="image", cleanup="after",
                             preset="general", adaptive=True, extract=False, concurrency=1,
                             min_saving_ratio=0.0)
    run_job(store, fs, tools, job["id"])
    log_path = os.path.join(paths.logs, "mediaslim.log")
    text = open(log_path, encoding="utf-8").read()
    assert "任务开始" in text
    assert "清理阶段开始" in text
    assert "F8 清理开始" in text
    assert "任务结束" in text


def test_bootstrap_selects_recovered_job_and_exposes_recovery_ids(tmp_path):
    from mediaslim.store import JobStore
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    src = tmp_path / "src"
    src.mkdir()
    store = JobStore(paths.jobs_db)
    job = store.create_job(str(src), "image", "keep", "general", 82, True, False, 1)
    store.update_job(job["id"], status="RUNNING", started_at="2027-01-01T00:00:00Z")
    client = create_app(paths).test_client()
    body = client.get("/api/bootstrap").get_json()
    assert job["id"] in body["recovery_job_ids"]
    assert any(job["id"] in m for m in body["recovery_messages"])
    assert body["active_job_id"] == job["id"]
    assert store.get_job(job["id"])["status"] == "PAUSED"


def test_web_prepare_async_cancel_propagates(tmp_path, monkeypatch):
    import time
    import mediaslim.engine as engine_mod
    src = tmp_path / "src"
    src.mkdir()
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    entered = {"flag": False}

    def slow_prepare(*args, **kwargs):
        entered["flag"] = True
        cancel_check = kwargs.get("cancel_check")
        assert cancel_check is not None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cancel_check():
                raise engine_mod.PreflightCancelled("预检已取消")
            time.sleep(0.02)
        raise AssertionError("prepare was not cancelled")

    monkeypatch.setattr(engine_mod, "create_and_prepare", slow_prepare)
    client = create_app(paths).test_client()
    started = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "general", "adaptive": True, "async": True,
    })
    assert started.status_code == 202, started.get_data(as_text=True)[:300]
    task_id = started.get_json()["taskId"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not entered["flag"]:
        time.sleep(0.02)
    assert entered["flag"]
    cancelled = client.post(f"/api/prepare/cancel/{task_id}")
    assert cancelled.status_code == 200
    assert cancelled.get_json()["cancelRequested"] is True
    state = {}
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get(f"/api/prepare/status/{task_id}").get_json()
        if state["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.03)
    assert state["status"] == "cancelled", state
    assert state["error"] is None
    assert client.post("/api/prepare/cancel/unknown").status_code == 404
    page = client.get("/")
    assert b'id="prepareCancelBtn"' in page.data
    js = client.get("/static/app.js")
    assert b"/api/prepare/cancel/" in js.data


def test_web_cancel_preflight_job_requests_cancel_flag(tmp_path):
    from mediaslim.store import JobStore
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    store = JobStore(paths.jobs_db)
    root = tmp_path / "src"
    root.mkdir()
    job = store.create_job(
        str(root), "image", "keep", "general", 82, True, False, 1,
        status="PREFLIGHTING",
    )
    client = create_app(paths).test_client()
    r = client.post(f"/api/jobs/{job['id']}/cancel")
    assert r.status_code == 200
    current = store.get_job(job["id"])
    assert bool(current["cancel_requested"]) is True
    assert current["status"] == "PREFLIGHTING"
