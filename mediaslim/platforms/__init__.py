"""Filesystem adapter selection for the current OS."""
from __future__ import annotations

import sys

from ..ports import Filesystem


def create_filesystem() -> Filesystem:
    if sys.platform == "win32":
        from .windows import WindowsFilesystem
        return WindowsFilesystem()
    if sys.platform == "darwin":
        from .macos import MacFilesystem
        return MacFilesystem()
    from .posix import PosixFilesystem
    return PosixFilesystem()


__all__ = ["create_filesystem"]
