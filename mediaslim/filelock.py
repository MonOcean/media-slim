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


#: Root lock entry layout: canonical root path is stored in the content region
#: ``[0, ROOT_LOCK_CONTENT_BYTES)`` (UTF-8, zero padded) while the byte lock is
#: taken at ``ROOT_LOCK_OFFSET``. Windows ``msvcrt.locking`` locks a byte range
#: mandatorily, so the write/read region must never overlap the locked byte.
ROOT_LOCK_CONTENT_BYTES = 8192
ROOT_LOCK_OFFSET = ROOT_LOCK_CONTENT_BYTES
ROOT_LOCK_SIZE = ROOT_LOCK_OFFSET + 1


def _try_acquire_fd(fd: int, offset: int = 0) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, offset, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_fd(fd: int, offset: int = 0) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, offset, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _write_root_content(fd: int, canonical: str) -> None:
    payload = canonical.encode("utf-8")
    if len(payload) > ROOT_LOCK_CONTENT_BYTES:
        raise RootLockError(f"目录路径过长，无法写入目录锁：{canonical}")
    data = payload + b"\x00" * (ROOT_LOCK_CONTENT_BYTES - len(payload))
    os.lseek(fd, 0, os.SEEK_SET)
    written = 0
    while written < len(data):
        count = os.write(fd, data[written:])
        if count <= 0:
            raise OSError("目录锁内容写入不完整")
        written += count


def _read_root_content(fd: int) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = ROOT_LOCK_CONTENT_BYTES
    while remaining > 0:
        chunk = os.read(fd, remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _decode_root_content(content: bytes) -> str:
    raw = content.split(b"\x00", 1)[0]
    return raw.decode("utf-8", "replace").strip().casefold()


class _RootEntryLock:
    """Dedicated root entry lock using the content/lock-offset layout."""

    def __init__(self, path: str, canonical: str):
        self.path = path
        self._canonical = canonical
        self._fd: int | None = None

    def acquire(self) -> "_RootEntryLock":
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        locked = False
        try:
            # Extend to the fixed layout before locking: Windows byte-range locks
            # require the locked byte to exist, and content writes must not overlap.
            os.ftruncate(fd, ROOT_LOCK_SIZE)
            if not _try_acquire_fd(fd, ROOT_LOCK_OFFSET):
                raise OSError("目录锁已被占用")
            locked = True
            _write_root_content(fd, self._canonical)
        except BaseException:
            if locked:
                _release_fd(fd, ROOT_LOCK_OFFSET)
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        self._fd = fd
        return self

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _release_fd(fd, ROOT_LOCK_OFFSET)
        finally:
            os.close(fd)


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

    def __init__(self, lock: _RootEntryLock, path: str, registry_path: str, root: str):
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
    own_lock: _RootEntryLock | None = None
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
                try:
                    size = os.fstat(fd).st_size
                except OSError:
                    size = 0
                # Legacy entries (single-byte layout) locked byte 0; new entries
                # lock ROOT_LOCK_OFFSET. Detect liveness at the matching offset.
                lock_offset = ROOT_LOCK_OFFSET if size >= ROOT_LOCK_SIZE else 0
                if _try_acquire_fd(fd, lock_offset):
                    _release_fd(fd, lock_offset)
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
                    content = _read_root_content(fd)
                except OSError as exc:
                    raise RootLockError(
                        f"无法读取活跃目录锁内容（{path}），拒绝并发操作：{root}"
                    ) from exc
                active_root = _decode_root_content(content)
                if not active_root:
                    raise RootLockError(
                        f"活跃目录锁内容为空或无法读取（{path}），拒绝并发操作：{root}"
                    )
                if _roots_overlap(canonical, active_root):
                    raise RootLockError(
                        f"目录与正在运行的任务冲突（{root} ↔ {active_root}）："
                        "压缩 / 特征提取 / 重复分析不能同时操作重叠目录"
                    )
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        own_lock = _RootEntryLock(entry_path, canonical)
        try:
            own_lock.acquire()
        except (OSError, RootLockError) as exc:
            raise RootLockError(
                f"目录正在被其他任务（压缩 / 特征提取 / 重复分析）使用：{root}"
            ) from exc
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
