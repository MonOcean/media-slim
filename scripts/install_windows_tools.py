#!/usr/bin/env python3
"""Download the verified Windows external-tool bundle for CI/release packaging.

The tools are intentionally not committed to the repository. Run this on Windows
(or any machine with internet access) to populate a ``tools/`` directory.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

COMPONENTS = {
    "ffmpeg": {
        "url": "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip",
        "sha256": "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
        "files": ["ffmpeg.exe", "ffprobe.exe"],
    },
    "cwebp": {
        "url": "https://storage.googleapis.com/downloads.webmproject.org/releases/webp/libwebp-1.6.0-windows-x64-no-wic.zip",
        "sha256": "00356ae0ad7c466ff2e0e7db2233233c2165563ff08d03827c1a05b4f47606af",
    },
    "exiftool": {
        "url": "https://sourceforge.net/projects/exiftool/files/exiftool-13.71_64.zip/download",
        "sha256": "5f3fbd6803f8e5850aa7c998e3d482b7c3cd6bd2729d642cfa3d7fd85953bd09",
    },
}


def _download(url: str, target: Path, expected: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "MediaSlim-CI/1.0"})
    with urllib.request.urlopen(req, timeout=120) as response, open(target, "wb") as out:
        h = hashlib.sha256()
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            out.write(block)
            h.update(block)
    actual = h.hexdigest()
    if actual.lower() != expected.lower():
        target.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 mismatch for {url}: got {actual}, expected {expected}")


def _find(root: Path, name: str) -> Path:
    matches = [p for p in root.rglob("*") if p.is_file() and p.name.lower() == name.lower()]
    if not matches:
        raise RuntimeError(f"{name} not found in downloaded archive")
    return matches[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dest", default="tools")
    args = parser.parse_args()
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mediaslim-tools-") as td:
        td_path = Path(td)
        archives: dict[str, Path] = {}
        for name, spec in COMPONENTS.items():
            archive = td_path / f"{name}.zip"
            print(f"Downloading {name} ...", flush=True)
            _download(spec["url"], archive, spec["sha256"])
            print(f"  sha256 ok: {spec['sha256']}", flush=True)
            archives[name] = archive

        # ffmpeg: only the two executables are needed.
        ff_dir = td_path / "ffmpeg"
        with zipfile.ZipFile(archives["ffmpeg"]) as z:
            z.extractall(ff_dir)
        for fname in COMPONENTS["ffmpeg"]["files"]:
            shutil.copy2(_find(ff_dir, fname), dest / fname)

        # libwebp no-WIC: only cwebp.exe is needed.
        webp_dir = td_path / "webp"
        with zipfile.ZipFile(archives["cwebp"]) as z:
            z.extractall(webp_dir)
        shutil.copy2(_find(webp_dir, "cwebp.exe"), dest / "cwebp.exe")

        # ExifTool's Windows bundle: copy exiftool(-k).exe + exiftool_files and rename
        # the launcher to exiftool.exe (official portable instructions).
        et_dir = td_path / "exiftool"
        with zipfile.ZipFile(archives["exiftool"]) as z:
            z.extractall(et_dir)
        exe_matches = [p for p in et_dir.rglob("*") if p.is_file() and re.match(r"^exiftool.*\.exe$", p.name, re.I)]
        if not exe_matches:
            raise RuntimeError("exiftool exe not found in downloaded archive")
        exe = exe_matches[0]
        for child in exe.parent.iterdir():
            target = dest / child.name
            if child.is_dir():
                shutil.copytree(child, target, dirs_exist_ok=True)
            else:
                shutil.copy2(child, target)
        shutil.copy2(exe, dest / "exiftool.exe")
        if exe.name.lower() != "exiftool.exe":
            (dest / exe.name).unlink(missing_ok=True)

    print(f"Windows tools ready in {dest.resolve()}")
    for n in ["ffmpeg.exe", "ffprobe.exe", "cwebp.exe", "exiftool.exe"]:
        if not (dest / n).is_file():
            print(f"missing: {n}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
