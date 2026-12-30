"""Application state and temporary paths beside the executable.

All runtime data (job DB, reports, logs, locks, samples, caches and temporary
files) stays in a ``MediaSlimData`` directory next to the executable (or next to
the ``.app`` bundle on macOS), so the program never writes to the system data or
temp directories on another drive. Explicit ``--data-dir`` / ``MEDIASLIM_DATA_DIR``
overrides are still respected.
"""
from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class DataDirectoryError(OSError):
    pass


def application_dir() -> str:
    """Return the directory beside the packaged executable (or project root in dev)."""
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        if sys.platform == "darwin":
            current = exe
            while True:
                parent = os.path.dirname(current)
                if parent == current:
                    break
                if parent.lower().endswith(".app"):
                    return os.path.dirname(parent)
                current = parent
        return os.path.dirname(exe)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class AppPaths:
    root: str
    fallback_from: str | None = None
    fallback_reason: str | None = None

    def __post_init__(self):
        self.root = os.path.abspath(self.root)

    @property
    def jobs_db(self) -> str:
        # The Python implementation uses its own schema generation; do not open the
        # legacy .NET jobs.db (same tables, different columns) as if it were ours.
        return os.path.join(self.root, "jobs-python.db")

    @property
    def reports(self) -> str:
        return os.path.join(self.root, "reports")

    @property
    def logs(self) -> str:
        return os.path.join(self.root, "logs")

    @property
    def locks(self) -> str:
        return os.path.join(self.root, "locks")

    @property
    def temp(self) -> str:
        return os.path.join(self.root, "tmp")

    @property
    def cache(self) -> str:
        return os.path.join(self.root, "cache")

    @property
    def is_fallback(self) -> bool:
        return self.fallback_from is not None

    @property
    def notice(self) -> str | None:
        if not self.is_fallback:
            return None
        return (
            "无法写入默认数据目录：\n"
            + str(self.fallback_from)
            + "\n\n原因："
            + str(self.fallback_reason)
            + "\n\n已改用备用数据目录：\n"
            + self.root
        )

    def ensure(self) -> None:
        Path(self.root).mkdir(parents=True, exist_ok=True)
        for d in (self.reports, self.logs, self.locks, self.temp, self.cache):
            Path(d).mkdir(parents=True, exist_ok=True)

    def report_dir(self, job_id: str) -> str:
        safe = "".join(c for c in job_id if c.isalnum() or c in "-_") or "job"
        return os.path.join(self.reports, safe)


def configure_process_temp(paths: AppPaths) -> None:
    """Point Python and child processes at the app-local temp directory."""
    tmp = paths.temp
    Path(tmp).mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = tmp
    for key in ("TMP", "TEMP", "TMPDIR"):
        os.environ[key] = tmp


def _default_candidates() -> list[str]:
    if sys.platform not in ("win32", "darwin"):
        raise RuntimeError("MediaSlim 仅支持 Windows 和 macOS。")
    return [os.path.join(application_dir(), "MediaSlimData")]


def resolve_data_paths(explicit: str | None = None) -> AppPaths:
    explicit = explicit or os.environ.get("MEDIASLIM_DATA_DIR")
    if explicit:
        p = AppPaths(explicit)
        try:
            p.ensure()
            configure_process_temp(p)
        except OSError as exc:
            raise DataDirectoryError(
                f"无法创建或写入指定的数据目录：{p.root}\n{type(exc).__name__}: {exc}\n"
                "请把环境变量 MEDIASLIM_DATA_DIR 设置为一个当前用户可写的目录。"
            ) from exc
        return p

    candidates = _default_candidates()
    failures: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        full = os.path.abspath(candidate)
        key = os.path.normcase(full)
        if key in seen:
            continue
        seen.add(key)
        p = AppPaths(full)
        try:
            p.ensure()
            configure_process_temp(p)
        except OSError as exc:
            failures.append(f"{full}: {type(exc).__name__}: {exc}")
            continue
        if failures:
            p.fallback_from = os.path.abspath(candidates[0])
            p.fallback_reason = failures[0]
        return p
    raise DataDirectoryError(
        "MediaSlim 无法创建或写入本地数据目录。已尝试：\n"
        + "\n".join(failures)
        + "\n\n请检查可执行文件所在目录的写权限，或把环境变量 MEDIASLIM_DATA_DIR 指向一个可写目录。"
    )
