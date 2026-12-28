"""macOS filesystem adapter.

APFS is normally case-insensitive and normalises Unicode; we keep comparison keys in
NFC + case-fold form and still use ``os.path.samefile`` when both paths exist.
"""
from __future__ import annotations

import os
import unicodedata

from .posix import PosixFilesystem, entry_from_stat
from ..ports import Entry


class MacFilesystem(PosixFilesystem):
    id = "macos"
    case_insensitive = True

    def path_key(self, path: str) -> str:
        key = unicodedata.normalize("NFC", self.normalize(path)).replace(os.sep, "/")
        return key.casefold().rstrip("/") or "/"

    def same_path(self, a: str, b: str) -> bool:
        try:
            return os.path.samefile(a, b)
        except OSError:
            return self.path_key(a) == self.path_key(b)

    def is_hidden(self, entry: Entry) -> bool:
        if entry.name.startswith("."):
            return True
        # UF_HIDDEN is exposed on macOS via st_flags; Entry.mode carries st_mode only,
        # so the hidden flag is picked up in iter_children's stat extension below.
        return bool(entry.attributes & 0x8000)

    def iter_children(self, path: str):
        with os.scandir(path) as it:
            for de in it:
                try:
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                e = entry_from_stat(de.path, st, is_symlink=de.is_symlink())
                flags = int(getattr(st, "st_flags", 0))
                yield Entry(
                    path=e.path, name=e.name, is_dir=e.is_dir, is_symlink=e.is_symlink,
                    is_reparse=e.is_reparse, size=e.size, mtime_ns=e.mtime_ns,
                    attributes=flags, mode=e.mode,
                )
