"""Native desktop client entry point (pywebview window around the local UI)."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

from . import display_version
from .app_paths import resolve_data_paths
from .oplog import configure_logging, get_logger
from .tools import terminate_active_processes
from .web.server import create_app, find_free_port


def _show_error(message: str) -> None:
    if sys.stderr is not None:
        try:
            print(message, file=sys.stderr)
            return
        except Exception:
            pass
    try:
        import tkinter.messagebox
        tkinter.messagebox.showerror("MediaSlim", message)
    except Exception:
        pass


def _start_server(paths, port: int):
    app = create_app(paths)

    def run() -> None:
        app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False, threaded=True)

    thread = threading.Thread(target=run, daemon=True, name="mediaslim-server")
    thread.start()
    return thread


def _wait_for_server(port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"本地界面服务启动超时（端口 {port}）")


class _Api:
    def __init__(self, webview_module) -> None:
        self._webview = webview_module
        self._window = None

    def set_window(self, window) -> None:
        self._window = window

    def pick_folder(self) -> str | None:
        window = self._window
        if window is None or not hasattr(window, "create_file_dialog"):
            return None
        dialog_enum = getattr(self._webview, "FileDialog", None)
        dialog_type = getattr(dialog_enum, "FOLDER", None) if dialog_enum is not None else None
        if dialog_type is None:
            dialog_type = getattr(self._webview, "FOLDER_DIALOG", 20)
        result = window.create_file_dialog(dialog_type, directory=os.path.expanduser("~"))
        if not result:
            return None
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else None
        return str(result)


def _shutdown_and_exit(reason: str = "") -> None:
    """Force the desktop process to exit and release tool/file locks immediately."""
    try:
        get_logger().info("桌面进程退出 reason=%s", reason or "unknown")
        terminate_active_processes()
    finally:
        os._exit(0)


def _bind_close_hook(window, callback) -> None:
    events = getattr(window, "events", None)
    closed = getattr(events, "closed", None)
    if closed is not None:
        try:
            closed += callback
        except Exception:
            pass


def main() -> int:
    import multiprocessing
    multiprocessing.freeze_support()
    if sys.platform not in ("win32", "darwin"):
        _show_error("MediaSlim 仅支持 Windows 和 macOS。")
        return 2
    try:
        import webview
    except Exception:
        _show_error("MediaSlim 需要 pywebview 来打开原生窗口。请运行：python3 -m pip install pywebview")
        return 1
    try:
        paths = resolve_data_paths()
        configure_logging(paths.logs)
        get_logger().info("MediaSlim 桌面客户端启动 version=%s data_dir=%s",
                          display_version(), paths.root)
        port_text = os.environ.get("MEDIASLIM_UI_PORT", "")
        port = int(port_text) if port_text.isdigit() else find_free_port(8765)
        _start_server(paths, port)
        _wait_for_server(port)
        api = _Api(webview)
        window = webview.create_window(
            f"MediaSlim v{display_version()}",
            f"http://127.0.0.1:{port}/",
            width=1280,
            height=860,
            min_size=(1024, 720),
            js_api=api,
        )
        api.set_window(window)
        closed = {"called": False}

        def _on_close(*_args) -> None:
            if closed["called"]:
                return
            closed["called"] = True
            get_logger().info("窗口关闭请求，准备退出桌面进程")
            _shutdown_and_exit()

        _bind_close_hook(window, _on_close)
        import inspect
        if "storage_path" in inspect.signature(webview.start).parameters:
            webview.start(storage_path=paths.cache)
        else:
            webview.start()
        if not closed["called"]:
            _on_close()
        return 0
    except Exception as exc:
        get_logger().exception("MediaSlim 启动失败: %s", exc)
        try:
            terminate_active_processes()
        except Exception:
            pass
        _show_error(f"MediaSlim 无法启动：\n\n{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
