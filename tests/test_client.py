import sys
import types
import pytest
from mediaslim.app_paths import AppPaths


def _fake_webview():
    created = {}
    started = []
    mod = types.ModuleType("webview")

    def create_window(title, url, **kwargs):
        created["title"] = title
        created["url"] = url
        created["kwargs"] = kwargs
        return object()

    mod.create_window = create_window
    mod.start = lambda *a, **k: started.append(True)
    return mod, created, started


def test_gui_opens_native_window_without_browser(tmp_path, monkeypatch):
    import webbrowser
    import mediaslim.gui as gui
    fake, created, started = _fake_webview()
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(gui, "resolve_data_paths", lambda: paths)
    monkeypatch.setattr(gui, "_start_server", lambda paths, port: None)
    monkeypatch.setattr(gui, "_wait_for_server", lambda port, timeout=10.0: None)
    monkeypatch.setattr(webbrowser, "open",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("browser opened")))
    assert gui.main() == 0
    assert created["title"] == "MediaSlim"
    assert created["url"].startswith("http://127.0.0.1:")
    assert started == [True]


def test_gui_reports_missing_pywebview(monkeypatch, capsys):
    import mediaslim.gui as gui
    monkeypatch.setitem(sys.modules, "webview", None)
    assert gui.main() == 1
    captured = capsys.readouterr()
    assert "pywebview" in (captured.err + captured.out)
