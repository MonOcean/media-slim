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

    def start(*a, storage_path=None, **k):
        started.append(True)
        created["storage_path"] = storage_path

    mod.start = start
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
    shutdown = []
    monkeypatch.setattr(gui, "_shutdown_and_exit", lambda: shutdown.append(True))
    monkeypatch.setattr(webbrowser, "open",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("browser opened")))
    assert gui.main() == 0
    assert created["title"].startswith("MediaSlim v")
    assert created["url"].startswith("http://127.0.0.1:")
    assert created["storage_path"] == paths.cache
    assert started == [True]
    assert shutdown == [True]


def test_gui_reports_missing_pywebview(monkeypatch, capsys):
    import mediaslim.gui as gui
    monkeypatch.setitem(sys.modules, "webview", None)
    assert gui.main() == 1
    captured = capsys.readouterr()
    assert "pywebview" in (captured.err + captured.out)


def test_api_pick_folder_uses_window_dialog_with_pywebview6_enum():
    import types
    import mediaslim.gui as gui
    calls = {}

    class FileDialog:
        FOLDER = 20

    class Window:
        def create_file_dialog(self, dialog_type, directory=""):
            calls["dialog_type"] = dialog_type
            calls["directory"] = directory
            return ("C:\\Photos",)

    fake = types.SimpleNamespace(FileDialog=FileDialog)
    api = gui._Api(fake)
    api.set_window(Window())
    assert api.pick_folder() == "C:\\Photos"
    assert calls["dialog_type"] == 20
    assert calls["directory"]
    # No window / missing dialog API must fail soft instead of raising.
    assert gui._Api(fake).pick_folder() is None


def test_close_hook_registers_and_shutdown_is_idempotent(monkeypatch):
    import types
    import mediaslim.gui as gui
    recorded = []

    class ClosedEvent:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    event = ClosedEvent()
    window = types.SimpleNamespace(events=types.SimpleNamespace(closed=event))
    gui._bind_close_hook(window, lambda *_: recorded.append("closed"))
    assert len(event.handlers) == 1
    event.handlers[0]()
    assert recorded == ["closed"]

    killed = []
    monkeypatch.setattr(gui, "terminate_active_processes", lambda: killed.append(True))
    monkeypatch.setattr(gui.os, "_exit", lambda code: (_ for _ in ()).throw(SystemExit(code)))
    with pytest.raises(SystemExit) as exc:
        gui._shutdown_and_exit()
    assert exc.value.code == 0 and killed == [True]
