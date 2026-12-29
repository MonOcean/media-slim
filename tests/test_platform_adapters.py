from __future__ import annotations

import sys
from pathlib import Path

import pytest

from mediaslim.platforms import create_filesystem
from mediaslim.platforms.macos import MacFilesystem
from mediaslim.platforms.posix import PosixFilesystem
from mediaslim.platforms.windows import WindowsFilesystem
from mediaslim.ports import Entry, Filesystem
from mediaslim.tools import _candidate_dirs


def test_platform_factory_selects_matching_adapter():
    fs = create_filesystem()
    assert isinstance(fs, Filesystem)
    if sys.platform == "win32":
        assert isinstance(fs, WindowsFilesystem) and fs.id == "windows"
    else:
        assert sys.platform == "darwin"
        assert isinstance(fs, MacFilesystem) and fs.id == "macos"


def test_platform_factory_rejects_unsupported_platform(monkeypatch):
    import mediaslim.platforms as platforms
    monkeypatch.setattr(platforms.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="仅支持 Windows 和 macOS"):
        platforms.create_filesystem()


def test_posix_is_case_sensitive_while_mac_and_windows_keys_casefold():
    posix = PosixFilesystem()
    assert posix.path_key("/tmp/Foo") != posix.path_key("/tmp/foo")
    assert MacFilesystem().path_key("/tmp/Foo") == MacFilesystem().path_key("/tmp/foo")
    win = WindowsFilesystem()
    assert win.path_key("C:\\Temp\\A\\File.JPG") == win.path_key("c:/temp/a/file.jpg")


def test_windows_attributes_mark_hidden_and_system_entries():
    base = dict(path="/x/secret.txt", name="secret.txt", is_dir=False, is_symlink=False,
                is_reparse=False, size=1, mtime_ns=0)
    win = WindowsFilesystem()
    assert win.is_hidden(Entry(**base, attributes=0)) is False
    assert win.is_hidden(Entry(**base, attributes=0x2)) is True
    assert win.is_hidden(Entry(**base, attributes=0x4)) is True
    assert win.is_hidden(Entry(**{**base, "name": ".dotfile"}, attributes=0)) is True
    assert win.is_link_or_reparse(Entry(**base, attributes=0x400)) is True


def test_mac_hidden_flag_is_read_from_attributes():
    base = dict(path="/x/secret", name="secret", is_dir=False, is_symlink=False,
                is_reparse=False, size=1, mtime_ns=0)
    assert MacFilesystem().is_hidden(Entry(**base, attributes=0x8000)) is True
    assert MacFilesystem().is_hidden(Entry(**base, attributes=0)) is False


def test_platform_filesystem_rename_never_overwrites(tmp_path):
    fs = create_filesystem()
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    c = tmp_path / "c.bin"
    a.write_bytes(b"AAA")
    b.write_bytes(b"BBB")
    with pytest.raises(FileExistsError):
        fs.rename_no_replace(str(a), str(b))
    assert a.read_bytes() == b"AAA" and b.read_bytes() == b"BBB"
    fs.rename_no_replace(str(a), str(c))
    assert not a.exists() and c.read_bytes() == b"AAA"
    with pytest.raises(FileExistsError):
        fs.write_new_file(str(c), b"replacement")
    assert c.read_bytes() == b"AAA"


def test_tool_candidates_follow_repo_root_layout():
    root = Path(__file__).resolve().parents[1]
    dirs = _candidate_dirs()
    assert str(root / ".tools" / "bin") in dirs
    assert str(root / "tools") in dirs


def test_ensure_directory_creates_nested_and_refuses_file_or_symlink(tmp_path):
    fs = create_filesystem()
    target = tmp_path / "a" / "b" / "c"
    fs.ensure_directory(str(target))
    assert target.is_dir()
    fs.ensure_directory(str(target))
    file_path = tmp_path / "plain.txt"
    file_path.write_text("x")
    with pytest.raises(OSError):
        fs.ensure_directory(str(file_path))
    link = tmp_path / "link"
    try:
        link.symlink_to(tmp_path / "a")
    except OSError:
        pytest.skip("symlink not available")
    with pytest.raises(OSError):
        fs.ensure_directory(str(link / "d"))


def test_terminate_active_processes_kills_registered_children():
    import subprocess
    import sys
    from mediaslim.tools import register_process, terminate_active_processes
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    register_process(proc)
    try:
        terminate_active_processes(timeout=1.0)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
