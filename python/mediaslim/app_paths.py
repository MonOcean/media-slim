"""Per-user application state paths with a safe fallback chain.

The default state directory is platform-appropriate. If it cannot be created or
written, a fallback is tried and the eventual location is shown to the user; an
explicit override is never silently replaced.
"""
from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class DataDirectoryError(OSError):
    pass


@dataclass
class AppPaths:
    root: str
    fallback_from: str | None = None
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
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
        for d in (self.reports, self.logs, self.locks):
            Path(d).mkdir(parents=True, exist_ok=True)

    def report_dir(self, job_id: str) -> str:
        safe = "".join(c for c in job_id if c.isalnum() or c in "-_") or "job"
        return os.path.join(self.reports, safe)


def _default_candidates() -> list[str]:
    home = str(Path.home())
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        candidates = [os.path.join(local, "MediaSlim"), os.path.join(roaming, "MediaSlim")]
    elif sys.platform == "darwin":
        candidates = [os.path.join(home, "Library", "Application Support", "MediaSlim")]
    else:
        xdg = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
        candidates = [os.path.join(xdg, "MediaSlim")]

    # A portable/app-local state directory is useful when local app data is blocked.
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0] or __file__)), "MediaSlimData"))
    try:
        candidates.append(os.path.join(tempfile.gettempdir(), "MediaSlim"))
    except Exception:
        pass
    return candidates


def resolve_data_paths(explicit: str | None = None) -> AppPaths:
    explicit = explicit or os.environ.get("MEDIASLIM_DATA_DIR")
    if explicit:
        p = AppPaths(explicit)
        try:
            p.ensure()
        except OSError as exc:
            raise DataDirectoryError(
                f"无法创建或写入指定的数据目录：{p.root}\n{type(exc).__name__}: {exc}\n"
                "请把环境变量 MEDIASLIM_DATA_DIR 设置为一个当前用户可写的目录。"
            ) from exc
        return p

    failures: list[str] = []
    seen: set[str] = set()
    first = True
    for candidate in _default_candidates():
        full = os.path.abspath(candidate)
        key = os.path.normcase(full)
        if key in seen:
            continue
        seen.add(key)
        p = AppPaths(full)
        try:
            p.ensure()
        except OSError as exc:
            failures.append(f"{full}: {type(exc).__name__}: {exc}")
            first = False
            continue
        if failures:
            p.fallback_from = os.path.abspath(_default_candidates()[0])
            p.fallback_reason = failures[0]
        return p
    raise DataDirectoryError(
        "MediaSlim 无法创建或写入本地数据目录。已尝试：\n"
        + "\n".join(failures)
        + "\n\n请检查当前用户对这些目录的写权限，或把环境变量 MEDIASLIM_DATA_DIR 指向一个可写目录。"
    )
