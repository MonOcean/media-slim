#!/usr/bin/env python3
"""Build a standalone MediaSlim executable with PyInstaller.

Usage:
    python3 scripts/build_python_app.py --console

Output: artifacts/<platform>/MediaSlim[.exe] (one-file).
Requires: pip install pyinstaller
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import importlib.util
import os
import platform
import shutil
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--console", action="store_true", help="keep a console window / terminal logging")
    parser.add_argument("--onedir", action="store_true", help="use a directory bundle instead of one-file")
    parser.add_argument("--name", default="MediaSlim")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    if importlib.util.find_spec("PyInstaller") is None:
        print("PyInstaller 未安装。请先运行：python3 -m pip install pyinstaller", file=sys.stderr)
        return 2
    # Some Python distributions ship an obsolete pathlib backport; PyInstaller rejects it.
    # Filter that one lookup without modifying the environment.
    original_distribution = md.distribution

    def _distribution(name: str):
        if name == "pathlib":
            raise md.PackageNotFoundError(name)
        return original_distribution(name)

    md.distribution = _distribution
    os.environ.setdefault("PYINSTALLER_CONFIG_DIR", str(root / ".work" / "pyinstaller-config"))

    from PyInstaller.__main__ import run

    out_dir = root / "artifacts" / f"{sys.platform}-{platform.machine()}"
    build_dir = root / ".work" / "pybuild"
    dist_dir = root / ".work" / "pydist"
    if dist_dir.exists():
        shutil.rmtree(dist_dir, ignore_errors=True)

    py_args = [
        "--noconfirm",
        "--name", args.name,
        "--onefile" if not args.onedir else "--onedir",
        # PyInstaller's --windowed flag is only meaningful on Windows/macOS. Linux
        # console builds are also easier to debug (they still auto-open the UI).
        "--console" if (args.console or sys.platform.startswith("linux")) else "--windowed",
        "--paths", str(root),
        "--collect-submodules", "mediaslim",
        "--collect-all", "webview",
        "--add-data", f"{root / 'mediaslim' / 'web' / 'templates'}{os.pathsep}mediaslim/web/templates",
        "--add-data", f"{root / 'mediaslim' / 'web' / 'static'}{os.pathsep}mediaslim/web/static",
        "--distpath", str(dist_dir),
        "--workpath", str(build_dir),
        "--specpath", str(root / ".work"),
        str(root / "launcher_gui.py"),
    ]
    run(py_args)
    out_dir.mkdir(parents=True, exist_ok=True)
    built = dist_dir / args.name
    if sys.platform == "darwin" and (dist_dir / (args.name + ".app")).exists():
        built = dist_dir / (args.name + ".app")
    if not built.exists():
        built = dist_dir / (args.name + ".exe")
    if not built.exists():
        print("构建完成但找不到输出文件，请检查 PyInstaller 日志。", file=sys.stderr)
        return 1
    target = out_dir / built.name
    if target.exists():
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    shutil.move(str(built), str(target))
    print(f"\nBuilt: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
