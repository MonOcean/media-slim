from __future__ import annotations

import os

import pytest

import mediaslim.app_paths as app_paths
from mediaslim.app_paths import AppPaths, DataDirectoryError, resolve_data_paths
from mediaslim.web.server import create_app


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
        "preset": "recommended", "adaptive": True, "extract": False, "concurrency": 2,
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    d = r.get_json()
    assert d["job"]["status"] == "READY"
    assert d["preflight"]["passed"] is True
    assert (src / "photo.jpg").exists() and not (src / "photo.webp").exists()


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
        "preset": "recommended", "adaptive": True, "extract": False, "concurrency": 1,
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
        "root_path": str(src), "mode": "image", "preset": "recommended",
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
