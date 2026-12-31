"""Cross-platform exclusive job/file lock backed by OS advisory locks.

The lock file persists (deleting a lock file races with another waiter); the OS lock,
not existence of the file, is the source of truth.
"""
from __future__ import annotations

import hashlib
import os
import sys
import time


class JobLockError(RuntimeError):
    pass


class RootLockError(JobLockError):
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
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            try:
                os.close(fd)
            except OSError:
                pass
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



def _canonical_root(root: str) -> str:
    return os.path.realpath(os.path.abspath(root)).rstrip("/\\").casefold() or os.sep


def root_lock_path(store_db_path: str, root: str) -> str:
    digest = hashlib.sha256(_canonical_root(root).encode("utf-8")).hexdigest()[:32]
    return os.path.join(os.path.dirname(os.path.abspath(store_db_path)), "locks", f"root-{digest}.lock")


def _roots_overlap(left: str, right: str) -> bool:
    if left == right:
        return True
    try:
        common = os.path.commonpath([left, right])
    except ValueError:
        return False
    return common == left or common == right


def _try_acquire_fd(fd: int) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_fd(fd: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _acquire_registry_lock(path: str, timeout: float = 10.0) -> ExclusiveFileLock:
    deadline = time.monotonic() + timeout
    while True:
        lock = ExclusiveFileLock(path)
        try:
            return lock.acquire()
        except JobLockError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


class RootLock:
    """Exclusive operation lock covering a directory and all its descendants.

    Entry files live in the app locks directory under a short registry lock. Stale
    entries (unlocked by a dead process) are cleaned up during acquisition.
    """

    def __init__(self, lock: ExclusiveFileLock, path: str, registry_path: str, root: str):
        self._lock = lock
        self._path = path
        self._registry_path = registry_path
        self.root = root

    def release(self) -> None:
        if self._lock is None:
            return
        lock, self._lock = self._lock, None
        lock.release()
        registry_path = self._registry_path
        try:
            registry = _acquire_registry_lock(registry_path, timeout=5.0)
        except JobLockError:
            registry = None
        try:
            try:
                os.remove(self._path)
            except OSError:
                pass
        finally:
            if registry is not None:
                registry.release()

    def __enter__(self) -> "RootLock":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def acquire_root_lock(store_db_path: str, root: str) -> RootLock:
    """Acquire a root lock; conflicts with any active ancestor/descendant root."""
    locks_dir = os.path.join(os.path.dirname(os.path.abspath(store_db_path)), "locks")
    os.makedirs(locks_dir, exist_ok=True)
    registry_path = os.path.join(locks_dir, "root-registry.lock")
    canonical = _canonical_root(root)
    entry_path = root_lock_path(store_db_path, root)
    try:
        registry = _acquire_registry_lock(registry_path)
    except JobLockError as exc:
        raise RootLockError(f"无法获取目录锁注册表：{registry_path}") from exc
    own_lock: ExclusiveFileLock | None = None
    try:
        for name in sorted(os.listdir(locks_dir)):
            if not (name.startswith("root-") and name.endswith(".lock")
                    and name != "root-registry.lock"):
                continue
            path = os.path.join(locks_dir, name)
            try:
                fd = os.open(path, os.O_RDWR)
            except OSError:
                continue
            try:
                if _try_acquire_fd(fd):
                    _release_fd(fd)
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    continue
                try:
                    content = os.pread(fd, 4096, 0) if hasattr(os, "pread") else b""
                    if not content:
                        os.lseek(fd, 0, os.SEEK_SET)
                        content = os.read(fd, 4096)
                except OSError:
                    content = b""
                active_root = content.decode("utf-8", "replace").strip().casefold()
                if active_root and _roots_overlap(canonical, active_root):
                    raise RootLockError(
                        f"目录与正在运行的任务冲突（{root} ↔ {active_root}）："
                        "压缩 / 特征提取 / 重复分析不能同时操作重叠目录"
                    )
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        try:
            own_lock = ExclusiveFileLock(entry_path)
            own_lock.acquire()
        except JobLockError as exc:
            raise RootLockError(
                f"目录正在被其他任务（压缩 / 特征提取 / 重复分析）使用：{root}"
            ) from exc
        try:
            with open(entry_path, "wb") as handle:
                handle.write(canonical.encode("utf-8"))
        except OSError:
            pass
        return RootLock(own_lock, entry_path, registry_path, canonical)
    except BaseException:
        if own_lock is not None:
            own_lock.release()
            try:
                os.remove(entry_path)
            except OSError:
                pass
        raise
    finally:
        registry.release()
