"""External tool discovery and process helpers.

Commands are always passed as argument lists (never through a shell), matching the
Windows-safe process boundary of the original worker.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path


_ACTIVE_LOCK = threading.Lock()
_ACTIVE_PROCESSES: set[subprocess.Popen] = set()


def register_process(proc: subprocess.Popen) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE_PROCESSES.add(proc)


def unregister_process(proc: subprocess.Popen) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE_PROCESSES.discard(proc)


def terminate_active_processes(timeout: float = 2.0) -> None:
    """Best-effort termination of child tools so a closed window can release files."""
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE_PROCESSES)
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
    deadline = time.monotonic() + max(0.0, timeout)
    for proc in procs:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            pass
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass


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


def run_tool(cmd: list[str], timeout: float = 120.0, *, env: dict | None = None,
             cwd: str | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", env=env, cwd=cwd,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
    )
    register_process(proc)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            proc.communicate()
            raise
    finally:
        unregister_process(proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


class ToolCancelled(RuntimeError):
    """Raised when a running tool is stopped because the job was cancelled."""

    def __init__(self, cmd: list[str], stderr: str = ""):
        super().__init__("tool cancelled")
        self.cmd = cmd
        self.stderr = stderr


class ToolStopped(RuntimeError):
    """Raised when a running tool is stopped early for a non-cancel reason."""

    def __init__(self, cmd: list[str], stderr: str = "", reason: str = ""):
        super().__init__(f"tool stopped: {reason}" if reason else "tool stopped")
        self.cmd = cmd
        self.stderr = stderr
        self.reason = reason


def run_tool_progress(cmd: list[str], timeout: float | None = 120.0, *,
                      on_progress=None, cancel_check=None, stop_check=None,
                      env: dict | None = None,
                      cwd: str | None = None) -> subprocess.CompletedProcess:
    """Run a tool while reading ``key=value`` progress blocks from stdout.

    ffmpeg's ``-progress pipe:1`` writes a block ending in ``progress=continue|end``.
    Each completed block is passed to ``on_progress`` as a dict. Stdout is still
    collected and returned in the CompletedProcess result.

    ``cwd`` lets callers run a tool in a private temporary directory so relative
    filter log paths (VMAF/SSIM stats) stay free of platform path-escaping issues.
    """
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", env=env, cwd=cwd,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
    )
    register_process(proc)
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    block: dict[str, str] = {}

    def read_stdout() -> None:
        try:
            for line in proc.stdout or []:
                stdout_lines.append(line)
                key, sep, value = line.strip().partition("=")
                if not sep:
                    continue
                key = key.strip().lower()
                block[key] = value.strip()
                if key != "progress":
                    continue
                snapshot = dict(block)
                block.clear()
                if on_progress is not None:
                    try:
                        on_progress(snapshot)
                    except Exception:
                        pass
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass

    def read_stderr() -> None:
        try:
            for line in proc.stderr or []:
                stderr_lines.append(line)
                if len(stderr_lines) > 4000:
                    del stderr_lines[:2000]
        finally:
            try:
                proc.stderr.close()
            except Exception:
                pass

    out_thread = threading.Thread(target=read_stdout, daemon=True)
    err_thread = threading.Thread(target=read_stderr, daemon=True)
    out_thread.start()
    err_thread.start()
    deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
    timed_out = False
    cancelled = False
    stopped = False
    stop_reason = ""
    try:
        while True:
            if proc.poll() is not None:
                out_thread.join(timeout=5.0)
                err_thread.join(timeout=5.0)
                break
            if cancel_check is not None and cancel_check():
                cancelled = True
                stop_reason = "cancel"
            elif stop_check is not None and stop_check():
                stopped = True
                stop_reason = "stopped"
            elif deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                stop_reason = "timeout"
            else:
                time.sleep(0.05)
                continue
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5.0)
            except Exception:
                pass
            out_thread.join(timeout=2.0)
            err_thread.join(timeout=2.0)
            break
    finally:
        unregister_process(proc)
    stdout = "".join(stdout_lines)
    stderr = "".join(stderr_lines)
    if timed_out:
        raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr)
    if cancelled:
        raise ToolCancelled(cmd, stderr)
    if stopped:
        raise ToolStopped(cmd, stderr, stop_reason)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def run_tool_bytes(cmd: list[str], timeout: float = 120.0, *, env: dict | None = None,
                   input: bytes | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE if input is not None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
    )
    register_process(proc)
    try:
        try:
            stdout, stderr = proc.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            proc.communicate()
            raise
    finally:
        unregister_process(proc)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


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
