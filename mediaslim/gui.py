"""Frozen-application entry point: launch only the local media UI."""

from __future__ import annotations

import os
import sys


def main() -> int:
    try:
        from .app_paths import resolve_data_paths
        from .web.server import serve
        port_text = os.environ.get("MEDIASLIM_UI_PORT", "")
        port = int(port_text) if port_text.isdigit() else None
        serve(resolve_data_paths(), open_browser=not os.environ.get("MEDIASLIM_NO_BROWSER"),
              port=port)
        return 0
    except Exception as exc:  # no console in windowed builds: show a native message if possible
        message = f"MediaSlim 无法启动：\n\n{type(exc).__name__}: {exc}"
        try:
            import tkinter.messagebox
            tkinter.messagebox.showerror("MediaSlim", message)
        except Exception:
            try:
                print(message, file=sys.stderr)
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
