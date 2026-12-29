"""Filesystem adapter selection (Windows and macOS only)."""
from __future__ import annotations

import sys

from ..ports import Filesystem

SUPPORTED_PLATFORMS = ("win32", "darwin")


def ensure_supported_platform() -> None:
    if sys.platform not in SUPPORTED_PLATFORMS:
        raise RuntimeError("MediaSlim 仅支持 Windows 和 macOS。")


def create_filesystem() -> Filesystem:
    ensure_supported_platform()
    if sys.platform == "win32":
        from .windows import WindowsFilesystem
        return WindowsFilesystem()
    from .macos import MacFilesystem
    return MacFilesystem()


__all__ = ["SUPPORTED_PLATFORMS", "ensure_supported_platform", "create_filesystem"]
