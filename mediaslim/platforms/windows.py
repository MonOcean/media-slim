"""Windows filesystem adapter.

All Win32-specific attribute/reparse/rename details stay in this module.  The rest of
MediaSlim sees the same ``Entry`` / filesystem methods on every platform.
"""
from __future__ import annotations

import errno
import os
import shutil
from typing import Iterator

from .posix import PosixFilesystem, entry_from_stat
from ..ports import Entry

FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _attrs(st: os.stat_result) -> int:
    return int(getattr(st, "st_file_attributes", 0))


class WindowsFilesystem(PosixFilesystem):
    id = "windows"
    case_insensitive = True

    def normalize(self, path: str) -> str:
        p = os.path.abspath(os.path.expanduser(os.fspath(path)))
        # Preserve extended-length paths if the caller supplied one. Normal Win32 paths
        # are left as-is; the adapter does not force \\?\ on users.
        return p

    def path_key(self, path: str) -> str:
        return self.normalize(path).replace("\\", "/").casefold().rstrip("/")

    def entry(self, path: str) -> Entry:
        st = os.stat(path, follow_symlinks=False)
        a = _attrs(st)
        return Entry(
            path=path, name=os.path.basename(path.rstrip("\\")), is_dir=os.path.isdir(path),
            is_symlink=os.path.islink(path), is_reparse=bool(a & FILE_ATTRIBUTE_REPARSE_POINT),
            size=int(st.st_size), mtime_ns=int(st.st_mtime_ns), attributes=a,
            mode=int(getattr(st, "st_mode", 0)),
        )

    def iter_children(self, path: str) -> Iterator[Entry]:
        with os.scandir(path) as it:
            for de in it:
                try:
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                a = _attrs(st)
                yield Entry(
                    path=de.path, name=de.name, is_dir=de.is_dir(follow_symlinks=False),
                    is_symlink=de.is_symlink(), is_reparse=bool(a & FILE_ATTRIBUTE_REPARSE_POINT),
                    size=int(st.st_size), mtime_ns=int(st.st_mtime_ns), attributes=a,
                    mode=int(getattr(st, "st_mode", 0)),
                )

    def is_hidden(self, entry: Entry) -> bool:
        return entry.name.startswith(".") or bool(
            entry.attributes & (FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)
        )

    def is_link_or_reparse(self, entry: Entry) -> bool:
        return entry.is_symlink or entry.is_reparse or bool(entry.attributes & FILE_ATTRIBUTE_REPARSE_POINT)

    def rename_no_replace(self, src: str, dst: str) -> None:
        # On Windows os.rename refuses an existing destination (unlike POSIX rename).
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "target already exists", dst)
        os.rename(src, dst)

    def delete_file(self, path: str) -> None:
        # Read-only files raise PermissionError here (same behaviour as File.Delete).
        os.unlink(path)

    def is_readonly(self, path: str) -> bool:
        try:
            return bool(_attrs(os.stat(path, follow_symlinks=False)) & FILE_ATTRIBUTE_READONLY)
        except OSError:
            return False

    def free_bytes(self, path: str) -> int | None:
        try:
            return int(shutil.disk_usage(path).free)
        except OSError:
            return None
