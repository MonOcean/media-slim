#!/usr/bin/env python3
"""Build a standalone MediaSlim executable with PyInstaller.

Usage:
    python3 scripts/build_python_app.py --console

Output: artifacts/<platform>/MediaSlim[.app] (directory bundle by default so
startup never extracts to the system temp directory).
Requires: pip install pyinstaller
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import importlib.util
import os
import platform
import re
import shutil
import sys
from pathlib import Path


def project_version(root: Path) -> str:
    match = re.search(
        r'(?m)^version\s*=\s*"([^"]+)"',
        (root / "pyproject.toml").read_text(encoding="utf-8"),
    )
    return match.group(1) if match else "0.0.0"


def _version_tuple(version: str) -> tuple[int, int, int, int]:
    parts = [int(part) for part in re.findall(r"\d+", version)[:4]]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts)  # type: ignore[return-value]


def windows_version_info(version: str) -> str:
    values = _version_tuple(version)
    dotted = ".".join(str(n) for n in values)
    short = ".".join(str(n) for n in values[:3])
    return f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={values},
    prodvers={values},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        u'040904B0',
        [StringStruct(u'CompanyName', u'MediaSlim'),
         StringStruct(u'FileDescription', u'MediaSlim local media compressor'),
         StringStruct(u'FileVersion', u'{short}'),
         StringStruct(u'InternalName', u'MediaSlim'),
         StringStruct(u'LegalCopyright', u'MediaSlim contributors'),
         StringStruct(u'OriginalFilename', u'MediaSlim.exe'),
         StringStruct(u'ProductName', u'MediaSlim'),
         StringStruct(u'ProductVersion', u'{dotted}')])
    ]),
    VarFileInfo([VarStruct(u'Translation', [1033, 1200])])
  ]
)
"""


def windows_manifest(version: str) -> str:
    dotted = ".".join(str(n) for n in _version_tuple(version))
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity type="win32" name="MediaSlim" version="{dotted}" processorArchitecture="amd64"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}}"/>
    </application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true</dpiAware>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
</assembly>
"""


def build_pyinstaller_args(root: Path, *, name: str, console: bool, onedir: bool,
                           dist_dir: Path, build_dir: Path,
                           version_file: Path | None = None,
                           manifest_file: Path | None = None) -> list[str]:
    py_args = [
        "--noconfirm",
        "--noupx",
        "--name", name,
        "--onedir" if onedir else "--onefile",
        "--console" if console else "--windowed",
        "--paths", str(root),
        "--collect-submodules", "mediaslim",
        "--collect-all", "webview",
        "--add-data", f"{root / 'mediaslim' / 'web' / 'templates'}{os.pathsep}mediaslim/web/templates",
        "--add-data", f"{root / 'mediaslim' / 'web' / 'static'}{os.pathsep}mediaslim/web/static",
        "--distpath", str(dist_dir),
        "--workpath", str(build_dir),
        "--specpath", str(root / ".work"),
    ]
    if version_file is not None:
        py_args += ["--version-file", str(version_file)]
    if manifest_file is not None:
        py_args += ["--manifest", str(manifest_file)]
    py_args.append(str(root / "launcher_gui.py"))
    return py_args


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--console", action="store_true", help="keep a console window / terminal logging")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--onedir", action="store_true",
                      help="use a directory bundle (default; no runtime temp extraction)")
    mode.add_argument("--onefile", action="store_true",
                      help="build a single-file executable (extracts to system temp at startup; not recommended)")
    parser.add_argument("--name", default="MediaSlim")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    if sys.platform not in ("win32", "darwin"):
        print("MediaSlim 仅支持在 Windows 和 macOS 上构建。", file=sys.stderr)
        return 2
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

    version_file = None
    manifest_file = None
    if sys.platform == "win32":
        work_dir = root / ".work"
        work_dir.mkdir(parents=True, exist_ok=True)
        version = project_version(root)
        version_file = work_dir / "windows-version-info.txt"
        manifest_file = work_dir / "MediaSlim.manifest"
        version_file.write_text(windows_version_info(version), encoding="utf-8")
        manifest_file.write_text(windows_manifest(version), encoding="utf-8")

    py_args = build_pyinstaller_args(
        root, name=args.name, console=args.console, onedir=not args.onefile,
        dist_dir=dist_dir, build_dir=build_dir,
        version_file=version_file, manifest_file=manifest_file,
    )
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
