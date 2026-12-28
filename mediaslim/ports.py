"""Platform-facing contracts used by MediaSlim's application layer.

The domain and orchestration code never calls ``os``/``pathlib`` directly for file
operations.  Those details live behind a ``Filesystem`` implementation so Windows,
macOS and Linux semantics can be tested independently of the runner.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class Entry:
    """A directory entry with platform attributes needed by scan/preflight."""

    path: str
    name: str
    is_dir: bool
    is_symlink: bool
    is_reparse: bool
    size: int
    mtime_ns: int
    attributes: int = 0
    mode: int = 0


@dataclass(frozen=True, slots=True)
class RootProbeResult:
    """Structured result of the non-destructive source-root capability probe."""

    succeeded: bool
    stage: str
    path: str
    message: str
    error_type: str | None = None
    error_code: int | None = None
    attempts: int = 1
    leftover: bool = False


@runtime_checkable
class Filesystem(Protocol):
    """Port implemented by the per-OS filesystem adapters."""

    id: str
    case_insensitive: bool

    def normalize(self, path: str) -> str: ...
    def path_key(self, path: str) -> str: ...
    def same_path(self, a: str, b: str) -> bool: ...
    def entry(self, path: str) -> Entry: ...
    def exists(self, path: str) -> bool: ...
    def is_dir(self, path: str) -> bool: ...
    def is_file(self, path: str) -> bool: ...
    def iter_children(self, path: str) -> Iterator[Entry]: ...
    def read_head(self, path: str, n: int = 64) -> bytes: ...
    def write_new_file(self, path: str, data: bytes) -> None: ...
    def ensure_directory(self, path: str) -> None: ...
    def delete_file(self, path: str) -> None: ...
    def rename_no_replace(self, src: str, dst: str) -> None: ...
    def free_bytes(self, path: str) -> int | None: ...
    def is_hidden(self, entry: Entry) -> bool: ...
    def is_link_or_reparse(self, entry: Entry) -> bool: ...
