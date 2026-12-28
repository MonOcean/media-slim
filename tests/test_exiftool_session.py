import json

import pytest
from mediaslim.exiftool import ExifToolError, ExifToolPool, ExifToolSession, read_image_metadata_json
from mediaslim.tools import discover_tools


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    return tools


def test_session_matches_one_shot_for_multiple_files(tmp_path):
    tools = _tools_or_skip()
    paths = [str(tmp_path / f"p{i}.jpg") for i in range(3)]
    from tests_helpers import make_jpeg
    for p in paths:
        make_jpeg(tools, p)
    with ExifToolSession(tools) as session:
        for p in paths:
            streamed = session.read_image_metadata_json(p)
            one_shot = read_image_metadata_json(tools, p)
            # Reading a file updates System:FileAccessDate; compare the metadata
            # fields that the safety gate actually uses.
            def normalize(text):
                return {k: v for k, v in json.loads(text)[0].items()
                        if not k.startswith("System:")}
            assert normalize(streamed) == normalize(one_shot)


def test_pool_reuses_and_recovers_after_broken_session(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    from tests_helpers import make_jpeg
    p = str(tmp_path / "p.jpg")
    make_jpeg(tools, p)
    original = ExifToolSession.read_image_metadata_json
    calls = {"n": 0}

    def flaky(self, path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ExifToolError("simulated dead session")
        return original(self, path)

    monkeypatch.setattr(ExifToolSession, "read_image_metadata_json", flaky)
    pool = ExifToolPool(tools)
    try:
        assert '"IFD0:Make"' in pool.read_image_metadata_json(p)
        assert '"IFD0:Make"' in pool.read_image_metadata_json(p)
        assert calls["n"] == 2
    finally:
        pool.close()


def test_session_raises_on_missing_file(tmp_path):
    tools = _tools_or_skip()
    with ExifToolSession(tools) as session:
        with pytest.raises(ExifToolError):
            session.read_image_metadata_json(str(tmp_path / "missing.jpg"))
