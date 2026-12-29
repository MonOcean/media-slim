"""ExifTool JSON reader used for image metadata baselines and verification."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time

from .tools import ToolSet, register_process, run_tool, unregister_process


class ExifToolError(RuntimeError):
    pass


class ExifToolTimeout(ExifToolError):
    pass


def read_image_metadata_json(tools: ToolSet, path: str) -> str:
    if not tools.exiftool:
        raise ExifToolError("缺少 ExifTool")
    r = run_tool(tools.exiftool_cmd() + ["-j", "-G1", "-a", "-n", "--", path], 120)
    if r.returncode != 0:
        # Some Windows builds return a non-zero code with useful stderr; surface it.
        raise ExifToolError(f"ExifTool failed: {(r.stderr or r.stdout or '').strip()[:800]}")
    if not (r.stdout or "").strip():
        raise ExifToolError("ExifTool returned no JSON")
    return r.stdout


def read_image_metadata_json_bytes(tools: ToolSet, data: bytes, timeout: float = 120.0) -> str:
    """Read metadata JSON from image bytes supplied on ExifTool's stdin."""
    if not tools.exiftool:
        raise ExifToolError("缺少 ExifTool")
    cmd = tools.exiftool_cmd() + ["-j", "-G1", "-a", "-n", "-"]
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    )
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=creationflags,
    )
    register_process(proc)
    try:
        try:
            stdout, stderr = proc.communicate(input=data, timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            proc.communicate()
            raise
    finally:
        unregister_process(proc)
    out = (stdout or b"").decode("utf-8", "replace")
    err = (stderr or b"").decode("utf-8", "replace")
    if proc.returncode != 0:
        raise ExifToolError(f"ExifTool failed: {(err or out).strip()[:800]}")
    if not out.strip():
        raise ExifToolError("ExifTool returned no JSON")
    return out


class ExifToolSession:
    """One long-lived ExifTool process using the ``-stay_open`` protocol.

    The process is fed one ``-execute`` request per file.  A background thread
    drains stdout/stderr so pipe buffers cannot deadlock on large metadata
    output and the same code path works on Windows (where select() does not
    support pipes).
    """

    # ExifTool on Windows may terminate the -echo4 ready marker with CRLF.
    _READY_MARKERS = (b"{ready}\n", b"{ready}\r\n")

    def __init__(self, tools: ToolSet, timeout: float = 120.0) -> None:
        if not tools.exiftool:
            raise ExifToolError("缺少 ExifTool")
        self.tools = tools
        self.timeout = float(timeout)
        self._proc: subprocess.Popen | None = None
        self._stdout: queue.Queue = queue.Queue()
        self._stderr: queue.Queue = queue.Queue()
        self._io_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = False
        cmd = tools.exiftool_cmd() + [
            "-stay_open", "True", "-@", "-", "-echo4", "{ready}",
        ]
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        )
        try:
            self._proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, creationflags=creationflags,
            )
            register_process(self._proc)
        except OSError as exc:
            raise ExifToolError(f"无法启动 ExifTool：{exc}") from exc
        for stream, target in ((self._proc.stdout, self._stdout),
                               (self._proc.stderr, self._stderr)):
            threading.Thread(
                target=self._pump, args=(stream, target), daemon=True,
                name="mediaslim-exiftool-reader",
            ).start()

    @classmethod
    def _find_ready(cls, buf: bytearray) -> tuple[int, int]:
        best_idx = -1
        best_end = -1
        for marker in cls._READY_MARKERS:
            idx = buf.find(marker)
            if idx >= 0 and (best_idx < 0 or idx < best_idx):
                best_idx = idx
                best_end = idx + len(marker)
        return best_idx, best_end

    @staticmethod
    def _pump(stream, target: queue.Queue) -> None:
        try:
            fd = stream.fileno()
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                target.put(chunk)
        except Exception:
            pass
        finally:
            target.put(None)

    def _drain_stderr(self) -> str:
        parts: list[bytes] = []
        while True:
            try:
                item = self._stderr.get_nowait()
            except queue.Empty:
                break
            if item is None:
                continue
            parts.append(item)
        return b"".join(parts).decode("utf-8", "replace")

    def read_image_metadata_json(self, path: str) -> str:
        with self._io_lock:
            proc = self._proc
            if self._closed or proc is None or proc.poll() is not None:
                raise ExifToolError("ExifTool 会话已退出")
            # Discard any stale stderr (e.g. previous ready marker) before the request.
            self._drain_stderr()
            # No `--` here: in ExifTool's -@ argfile stream it would make the
            # following -execute argument look like a file name and hang.
            payload = f"-j\n-G1\n-a\n-n\n{path}\n-execute\n".encode("utf-8")
            try:
                assert proc.stdin is not None
                proc.stdin.write(payload)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                self.close()
                raise ExifToolError(f"ExifTool 会话写入失败：{exc}") from exc
            deadline = time.monotonic() + self.timeout
            buf = bytearray()
            idx = -1
            eof = False
            while True:
                idx, _end = self._find_ready(buf)
                if idx >= 0:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise ExifToolTimeout("ExifTool 读取超时")
                try:
                    chunk = self._stdout.get(timeout=min(remaining, 0.25))
                except queue.Empty:
                    if proc.poll() is not None:
                        eof = True
                        break
                    continue
                if chunk is None:
                    eof = True
                    break
                buf.extend(chunk)
            if idx < 0:
                err = self._drain_stderr().replace("{ready}", "").strip()
                self.close()
                raise ExifToolError(
                    f"ExifTool 会话退出：{err[:800] or ('exit ' + str(proc.poll()))}"
                    + (" (EOF)" if eof else "")
                )
            raw = bytes(buf[:idx])
            text = raw.decode("utf-8", "replace")
            if not text.strip():
                err = self._drain_stderr().replace("{ready}", "").strip()
                self.close()
                raise ExifToolError(f"ExifTool failed: {err[:800] or 'empty output'}")
            self._drain_stderr()
            return text

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            proc = self._proc
            self._proc = None
            if proc is None:
                return
            try:
                if proc.poll() is None and proc.stdin is not None:
                    try:
                        proc.stdin.write(b"-stay_open\nFalse\n")
                        proc.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        pass
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            pass
            finally:
                unregister_process(proc)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass

    def __enter__(self) -> "ExifToolSession":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class ExifToolPool:
    """Thread-safe lazy pool of long-lived ExifTool sessions.

    Callers check a session out for one read and return it on success.  Any
    session failure closes that process and falls back to the one-shot reader
    so a crashed helper can never turn into missing or wrong metadata.
    """

    def __init__(self, tools: ToolSet, timeout: float = 120.0) -> None:
        self.tools = tools
        self.timeout = float(timeout)
        self._idle: list[ExifToolSession] = []
        self._lock = threading.Lock()
        self._closed = False
        self._sessions_disabled = False

    def read_image_metadata_json(self, path: str) -> str:
        session: ExifToolSession | None = None
        with self._lock:
            if self._closed:
                raise ExifToolError("ExifTool 池已关闭")
            if self._sessions_disabled:
                return read_image_metadata_json(self.tools, path)
            if self._idle:
                session = self._idle.pop()
        if session is None:
            try:
                session = ExifToolSession(self.tools, self.timeout)
            except ExifToolError:
                return read_image_metadata_json(self.tools, path)
        try:
            data = session.read_image_metadata_json(path)
        except ExifToolTimeout:
            try:
                session.close()
            except Exception:
                pass
            with self._lock:
                self._sessions_disabled = True
            return read_image_metadata_json(self.tools, path)
        except Exception:
            try:
                session.close()
            except Exception:
                pass
            return read_image_metadata_json(self.tools, path)
        with self._lock:
            if self._closed:
                session.close()
            else:
                self._idle.append(session)
        return data

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            idle = self._idle
            self._idle = []
        for session in idle:
            try:
                session.close()
            except Exception:
                pass

    def __enter__(self) -> "ExifToolPool":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
