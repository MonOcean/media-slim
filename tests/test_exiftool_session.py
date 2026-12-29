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


def test_ready_marker_accepts_lf_and_crlf():
    lf = bytearray(b'{"a":1}\n{ready}\n')
    crlf = bytearray(b'{"a":1}\r\n{ready}\r\n')
    assert ExifToolSession._find_ready(lf) == (8, 16)
    idx, end = ExifToolSession._find_ready(crlf)
    assert idx == 9 and crlf[idx:end] == b"{ready}\r\n"
    assert ExifToolSession._find_ready(bytearray(b'{"x":"{ready} in text"}\n')) == (-1, -1)


def test_session_handles_crlf_ready_marker_from_helper(tmp_path):
    import os
    import sys
    if sys.platform == "win32":
        pytest.skip("shebang test helper is POSIX-only; _find_ready covers CRLF parsing")
    from mediaslim.tools import ToolSet
    helper = tmp_path / "fake_exiftool.py"
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "while True:\n"
        "    line = sys.stdin.buffer.readline()\n"
        "    if not line:\n"
        "        break\n"
        "    if line.strip() == b'-stay_open':\n"
        "        break\n"
        "    if line.strip() == b'-execute':\n"
        "        sys.stdout.buffer.write(b'[{\"IFD0:Make\":\"Test\"}]\\r\\n{ready}\\r\\n')\n"
        "        sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )
    os.chmod(helper, 0o755)
    with ExifToolSession(ToolSet(exiftool=str(helper)), timeout=5.0) as session:
        data = session.read_image_metadata_json(str(tmp_path / "any.jpg"))
    assert '"IFD0:Make"' in data
