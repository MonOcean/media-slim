"""Cross-platform exclusive job/file lock backed by OS advisory locks.

The lock file persists (deleting a lock file races with another waiter); the OS lock,
not existence of the file, is the source of truth.
"""
from __future__ import annotations

import os
import sys


class JobLockError(RuntimeError):
    pass


class ExclusiveFileLock:
    def __init__(self, path: str):
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> "ExclusiveFileLock":
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError:
                    os.close(fd)
                    raise
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise JobLockError(f"另一个 worker 正在使用该锁：{self.path}") from exc
        self._fd = fd
        try:
            os.ftruncate(fd, 1)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"1")
        except OSError:
            pass
        return self

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            os.close(fd)

    def __enter__(self) -> "ExclusiveFileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def job_lock_path(store_db_path: str, job_id: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(store_db_path)), "locks", f"job-{job_id}.lock")


def acquire_job_lock(store_db_path: str, job_id: str) -> ExclusiveFileLock:
    # Return an unacquired context manager; ``with acquire_job_lock(...)`` acquires and
    # releases it. Calling .acquire() here too would double-lock and leak the first fd.
    return ExclusiveFileLock(job_lock_path(store_db_path, job_id))
