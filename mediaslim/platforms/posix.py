"""Shared POSIX-like filesystem base inherited by the macOS and Windows adapters."""
from __future__ import annotations

import errno
import os
import shutil
import stat as stat_module
from typing import Iterator

from ..ports import Entry


def entry_from_stat(path: str, st: os.stat_result, *, is_symlink: bool = False,
                    is_reparse: bool = False) -> Entry:
    return Entry(
        path=path,
        name=os.path.basename(path.rstrip("/")) or path,
        is_dir=stat_module.S_ISDIR(st.st_mode),
        is_symlink=is_symlink,
        is_reparse=is_reparse,
        size=int(getattr(st, "st_size", 0)),
        mtime_ns=int(getattr(st, "st_mtime_ns", 0)),
        attributes=0,
        mode=int(getattr(st, "st_mode", 0)),
    )


class PosixFilesystem:
    id = "posix"
    case_insensitive = False

    def normalize(self, path: str) -> str:
        return os.path.abspath(os.path.expanduser(os.fspath(path)))

    def path_key(self, path: str) -> str:
        key = self.normalize(path).replace(os.sep, "/")
        if self.case_insensitive:
            key = key.casefold()
        return key.rstrip("/") or "/"

    def same_path(self, a: str, b: str) -> bool:
        try:
            return os.path.samefile(a, b)
        except OSError:
            return self.path_key(a) == self.path_key(b)

    def entry(self, path: str) -> Entry:
        st = os.stat(path, follow_symlinks=False)
        return entry_from_stat(path, st, is_symlink=os.path.islink(path))

    def exists(self, path: str) -> bool:
        return os.path.lexists(path)

    def is_dir(self, path: str) -> bool:
        try:
            return os.path.isdir(path) and not os.path.islink(path)
        except OSError:
            return False

    def is_file(self, path: str) -> bool:
        try:
            return os.path.isfile(path) and not os.path.islink(path)
        except OSError:
            return False

    def iter_children(self, path: str) -> Iterator[Entry]:
        with os.scandir(path) as it:
            for de in it:
                try:
                    st = de.stat(follow_symlinks=False)
                except OSError:
                    continue
                yield entry_from_stat(
                    de.path, st,
                    is_symlink=de.is_symlink(),
                    is_reparse=False,
                )

    def read_head(self, path: str, n: int = 64) -> bytes:
        with open(path, "rb") as f:
            return f.read(n)

    def write_new_file(self, path: str, data: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = -1
        created = False
        try:
            fd = os.open(path, flags, 0o600)
            created = True
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                    fd = -1
                except OSError:
                    pass
            # Only remove the file if this call created it. If O_EXCL failed because
            # the target already existed, an unconditional unlink would destroy the
            # pre-existing file (e.g. a collision/temp-name probe target).
            if created:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            raise
        finally:
            if fd >= 0:
                os.close(fd)

    def ensure_directory(self, path: str) -> None:
        """Create a directory tree, refusing existing links/reparse points or files."""
        normalized = self.normalize(path)
        if self.exists(normalized):
            entry = self.entry(normalized)
            if entry.is_symlink or entry.is_reparse or self.is_link_or_reparse(entry):
                raise OSError(errno.ELOOP, "directory path is a link or reparse point", normalized)
            if not entry.is_dir:
                raise OSError(errno.ENOTDIR, "directory path exists and is not a directory", normalized)
            return
        parent = os.path.dirname(normalized)
        if parent and parent != normalized:
            self.ensure_directory(parent)
        try:
            os.mkdir(normalized)
        except FileExistsError:
            entry = self.entry(normalized)
            if entry.is_symlink or entry.is_reparse or self.is_link_or_reparse(entry) or not entry.is_dir:
                raise OSError(errno.ENOTDIR, "directory path is not a normal directory", normalized)

    def delete_file(self, path: str) -> None:
        os.unlink(path)

    def rename_no_replace(self, src: str, dst: str) -> None:
        # ``os.rename`` silently overwrites on POSIX, which is not acceptable for
        # F5/F8 safety. A hard link + unlink gives atomic no-replace semantics for
        # regular files. If a filesystem does not support hard links, fall back to a
        # guarded rename (still refusing an existing target).
        try:
            os.link(src, dst, follow_symlinks=False)
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV):
                raise
            if os.path.lexists(dst):
                raise FileExistsError(errno.EEXIST, "target already exists", dst) from exc
            os.rename(src, dst)
            return
        os.unlink(src)

    def free_bytes(self, path: str) -> int | None:
        try:
            return int(shutil.disk_usage(path).free)
        except OSError:
            return None

    def is_hidden(self, entry: Entry) -> bool:
        return entry.name.startswith(".")

    def is_link_or_reparse(self, entry: Entry) -> bool:
        return entry.is_symlink or entry.is_reparse

    def fsync_directory(self, path: str) -> None:
        """Best-effort directory fsync after rename/unlink for crash durability."""
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass
