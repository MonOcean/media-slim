"""External tool discovery and process helpers.

Commands are always passed as argument lists (never through a shell), matching the
Windows-safe process boundary of the original worker.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


TOOL_NAMES = {
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffprobe",
    "cwebp": "cwebp",
    "exiftool": "exiftool",
}


def _exe(name: str) -> str:
    return name + (".exe" if sys.platform == "win32" else "")


@dataclass
class ToolSet:
    ffmpeg: str | None = None
    ffprobe: str | None = None
    cwebp: str | None = None
    exiftool: str | None = None

    @property
    def is_complete(self) -> bool:
        return all((self.ffmpeg, self.ffprobe, self.cwebp, self.exiftool))

    def missing(self) -> list[str]:
        return [name for name in ("ffmpeg", "ffprobe", "cwebp", "exiftool")
                if getattr(self, name) is None]

    def exiftool_cmd(self) -> list[str]:
        if not self.exiftool:
            return []
        perl = os.environ.get("MEDIASLIM_PERL")
        if self.exiftool.lower().endswith((".pl", ".pm")) and perl:
            return [perl, self.exiftool]
        return [self.exiftool]

    def to_dict(self) -> dict:
        return {
            "ffmpeg": self.ffmpeg, "ffprobe": self.ffprobe,
            "cwebp": self.cwebp, "exiftool": self.exiftool,
            "complete": self.is_complete, "missing": self.missing(),
        }


def _candidate_dirs() -> list[str]:
    dirs: list[str] = []
    env = os.environ.get("MEDIASLIM_TOOL_DIR")
    if env:
        dirs.append(env)
    # bundled tools beside the executable / module
    here = Path(__file__).resolve()
    repo_or_bundle = here.parents[1]
    for base in (Path(sys.executable).resolve().parent, Path(sys.argv[0]).resolve().parent, repo_or_bundle):
        dirs.append(str(base / "tools"))
    # local development layout
    dirs.append(str(repo_or_bundle / ".tools" / "bin"))
    return dirs


def discover_tools() -> ToolSet:
    found: dict[str, str | None] = {}
    for key in TOOL_NAMES:
        env = os.environ.get("MEDIASLIM_" + key.upper())
        candidate = env if env and os.path.isfile(env) else None
        if candidate is None:
            for d in _candidate_dirs():
                p = os.path.join(d, _exe(key))
                if os.path.isfile(p):
                    candidate = p
                    break
        if candidate is None:
            candidate = shutil.which(key)
        found[key] = candidate
    return ToolSet(**found)


def run_tool(cmd: list[str], timeout: float = 120.0, *, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
    )


def tool_versions(tools: ToolSet) -> dict[str, str]:
    versions: dict[str, str] = {}
    cmds = {
        "ffmpeg": [tools.ffmpeg, "-version"] if tools.ffmpeg else None,
        "ffprobe": [tools.ffprobe, "-version"] if tools.ffprobe else None,
        "cwebp": [tools.cwebp, "-version"] if tools.cwebp else None,
        "exiftool": tools.exiftool_cmd() + ["-ver"] if tools.exiftool else None,
    }
    for name, cmd in cmds.items():
        if not cmd:
            continue
        try:
            r = run_tool(cmd, 30)
            text = (r.stdout or r.stderr or "").strip().splitlines()
            versions[name] = text[0][:300] if text else f"exit {r.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            versions[name] = f"无法运行：{exc}"
    return versions
