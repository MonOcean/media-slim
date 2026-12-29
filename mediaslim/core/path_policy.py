"""Port of ``src/MediaSlim.Core/PathPolicy.cs`` (naming, path roles, space estimates).

Comparisons use POSIX-forward-slash-normalized, Unicode-case-insensitive keys on
every platform, mirroring the C# rules.  The returned strings keep the caller's
original separators except for generated output paths (which use ``/``).
"""

from __future__ import annotations

import re
import uuid

from .models import (
    CleanupMode,
    MediaMode,
    OutputPaths,
    SpaceEstimate,
    SpaceEstimateItem,
)
from .quality import SpaceEstimator


EXCLUDED_DIRECTORY_NAMES = frozenset(
    name.casefold()
    for name in (
        "@eaDir",
        "#recycle",
        "$RECYCLE.BIN",
        "System Volume Information",
    )
)

FINGERPRINT_DATABASE_NAMES = frozenset(
    name.casefold()
    for name in (
        "file-fp.db",
        "file-fp.db-journal",
        "file-fp.db-wal",
        "file-fp.db-shm",
    )
)

SIDECAR_EXTENSIONS = frozenset({".xmp", ".aae"})

_TEMP_FILE_RE = re.compile(r"^\.mediaslim\..+\.tmp$", re.IGNORECASE)


def is_excluded_directory_name(name: str | None) -> bool:
    if not name:
        return False
    folded = name.casefold()
    return (
        folded in EXCLUDED_DIRECTORY_NAMES
        or folded.startswith(".trash-")
        or folded.endswith("-trash")
    )


def is_temp_file_name(name: str | None) -> bool:
    return bool(name) and _TEMP_FILE_RE.search(name) is not None


def is_fingerprint_database_file_name(name: str | None) -> bool:
    return bool(name) and name.casefold() in FINGERPRINT_DATABASE_NAMES


def _extension_of(name: str) -> str:
    """``Path.GetExtension`` semantics (a leading-dot name has that extension)."""
    last_separator = max(name.rfind("/"), name.rfind("\\"))
    dot = name.rfind(".")
    if dot <= last_separator:
        return ""
    if dot == len(name) - 1:
        return ""
    return name[dot:]


def is_sidecar_file_name(name: str | None) -> bool:
    if not name:
        return False
    return _extension_of(name).casefold() in SIDECAR_EXTENSIONS


def is_application_file_name(name: str | None) -> bool:
    return is_temp_file_name(name) or is_fingerprint_database_file_name(name)


def comparison_key(path: str | None) -> str:
    """Normalizes a path for comparison only; never use the result for file IO."""
    if path is None or path.strip() == "":
        return ""
    p = path.replace("\\", "/")
    # Keep "//" prefix semantics for UNC paths regardless of input separator style.
    unc_prefix = "//" if p.startswith("//") and not p.startswith("///") else ""
    if unc_prefix:
        p = p[2:]
    while "//" in p:
        p = p.replace("//", "/")
    p = unc_prefix + p
    if len(p) > 1:
        is_drive_root = (
            len(p) == 3 and p[0].isalpha() and p[1] == ":" and p[2] == "/"
        )
        if not is_drive_root:
            p = p.rstrip("/")
    return p


def _folded_key(path: str | None) -> str:
    return comparison_key(path).casefold()


def paths_equal(a: str | None, b: str | None) -> bool:
    return _folded_key(a).casefold() == _folded_key(b).casefold()


def is_within_or_equal(root: str, path: str) -> bool:
    """True when path is the root itself or a descendant, respecting separators."""
    r = _folded_key(root)
    p = _folded_key(path)
    if not r or not p:
        return False
    if r == p:
        return True
    prefix = r if r.endswith("/") else r + "/"
    return p.startswith(prefix)


def split_parent(path: str) -> tuple[str, str]:
    normalized = path.replace("\\", "/")
    idx = normalized.rfind("/")
    if idx < 0:
        return "", normalized
    directory = normalized[:idx]
    return ("/" if directory == "" else directory), normalized[idx + 1 :]


def directory_of(path: str) -> str:
    normalized = path.replace("\\", "/")
    idx = normalized.rfind("/")
    if idx == 0:
        return "/"
    if idx < 0:
        return ""
    return normalized[:idx]


def file_name_of(path: str) -> str:
    normalized = path.replace("\\", "/")
    idx = normalized.rfind("/")
    return normalized if idx < 0 else normalized[idx + 1 :]


def stem_of(path: str) -> str:
    name = file_name_of(path)
    idx = name.rfind(".")
    return name[:idx] if idx > 0 else name


def _coerce_mode(mode: object) -> MediaMode:
    if isinstance(mode, MediaMode):
        return mode
    try:
        return MediaMode(mode)
    except (ValueError, TypeError):
        return MediaMode.VIDEO


def get_final_output_path(original_path: str, mode: MediaMode) -> str:
    extension = ".webp" if _coerce_mode(mode) is MediaMode.IMAGE else ".mp4"
    directory = directory_of(original_path)
    stem = stem_of(original_path)
    if not directory:
        return stem + extension
    return directory.rstrip("/") + "/" + stem + extension


def get_backup_path(original_path: str, mode: MediaMode) -> str | None:
    """Same-name videos (a.MP4 -> a.mp4) need the source renamed to a.orig.mp4 first.

    Different-container videos (a.mov -> a.mp4) do not use a backup.
    """
    if _coerce_mode(mode) is not MediaMode.VIDEO:
        return None
    final_path = get_final_output_path(original_path, mode)
    if not paths_equal(original_path, final_path):
        return None
    directory = directory_of(original_path)
    stem = stem_of(original_path)
    backup_name = stem + ".orig.mp4"
    if not directory:
        return backup_name
    return directory.rstrip("/") + "/" + backup_name


def get_output_paths(original_path: str, mode: MediaMode) -> OutputPaths:
    final_path = get_final_output_path(original_path, mode)
    backup = get_backup_path(original_path, mode)
    same_name = backup is not None
    cleanup_target = backup if same_name else original_path
    return OutputPaths(
        original_path=original_path,
        final_output_path=final_path,
        backup_path=backup,
        cleanup_target_path=cleanup_target,
        is_same_name_video=same_name,
    )


def get_trash_root(root_path: str) -> str | None:
    """Return the sibling ``<root>-trash`` directory, or None for an unsafe root."""
    key = comparison_key(root_path)
    if not key:
        return None
    if key.startswith("//"):
        parts = [part for part in key[2:].split("/") if part]
        if len(parts) <= 2:
            return None  # UNC share root: a sibling would be outside the share
    parent, name = split_parent(key)
    if not name:
        return None
    if parent in ("", "/"):
        base = parent
    else:
        base = parent.rstrip("/")
    return (base + "/" if base not in ("", "/") else base) + name + "-trash"


def _validate_relative_path(relative_path: str) -> str:
    rel = str(relative_path or "").replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel or rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        raise ValueError("相对路径无效")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("相对路径包含无效路径段")
    return rel


def get_trash_destination(root_path: str, relative_path: str) -> str:
    """Map a source-relative path into the sibling trash root."""
    trash_root = get_trash_root(root_path)
    if trash_root is None:
        raise ValueError("磁盘根目录不能作为回收站模式的分析目录")
    rel = _validate_relative_path(relative_path)
    destination = trash_root.rstrip("/") + "/" + rel
    if not is_within_or_equal(trash_root, destination):
        raise ValueError("回收站目标不在回收站目录内")
    return destination


def trash_relative_path(root_path: str, target_path: str) -> str:
    """Compute the cleanup target's path relative to the analyzed root."""
    root_key = comparison_key(root_path)
    target_key = comparison_key(target_path)
    if not root_key or not target_key:
        raise ValueError("路径为空，无法计算回收站相对路径")
    prefix = root_key if root_key.endswith("/") else root_key + "/"
    if not target_key.casefold().startswith(prefix.casefold()):
        raise ValueError("清理目标不在分析目录内，拒绝移入回收站")
    rel = target_key[len(prefix):]
    return _validate_relative_path(rel)


def create_temp_path(original_path: str, id: object | None = None) -> str:
    """Creates a temporary output path in the same directory as the original file."""
    directory = directory_of(original_path)
    name = f".mediaslim.{uuid.uuid4() if id is None else id}.tmp"
    if not directory:
        return name
    return directory.rstrip("/") + "/" + name


def start_button_text(mode: CleanupMode) -> str:
    if not isinstance(mode, CleanupMode):
        mode = CleanupMode(mode)
    if mode is CleanupMode.KEEP_SOURCE:
        return "开始转换（保留源文件）"
    if mode is CleanupMode.TRASH:
        return "开始转换并移入回收站"
    return "开始转换并清理"


def cleanup_mode_name(mode: CleanupMode) -> str:
    if not isinstance(mode, CleanupMode):
        mode = CleanupMode(mode)
    if mode is CleanupMode.AFTER_CONVERSION:
        return "转换结束后统一清理"
    if mode is CleanupMode.ON_COMMIT:
        return "成功后立即入队清理"
    if mode is CleanupMode.KEEP_SOURCE:
        return "仅转换，保留源文件"
    if mode is CleanupMode.TRASH:
        return "转换结束后移入回收站"
    return mode.csharp_name


def cleanup_mode_description(mode: CleanupMode) -> str:
    if not isinstance(mode, CleanupMode):
        mode = CleanupMode(mode)
    if mode is CleanupMode.AFTER_CONVERSION:
        return (
            "转换队列清空后才开始清理。成功文件会删除源文件（同名视频删除 .orig 备份）；"
            "失败、跳过、低收益和元数据校验不通过的文件保留源文件。已删除的源文件不可恢复。"
        )
    if mode is CleanupMode.ON_COMMIT:
        return (
            "每个文件在转换、校验和提交全部成功后立即进入清理队列；源文件删除不可恢复，"
            "失败或跳过项保留。任务会等待清理队列清空才结束。"
        )
    if mode is CleanupMode.KEEP_SOURCE:
        return "仅生成压缩输出，不删除任何源文件，实际释放空间为 0。"
    if mode is CleanupMode.TRASH:
        return (
            "转换队列清空后，成功文件的原档（同名视频为 .orig 备份）会移入同级目录 "
            "<分析目录>-trash 并保持相对路径；失败、跳过和校验不通过的文件保留原位。"
            "移入回收站不会立即释放磁盘空间，清空回收站后才会释放；工具不会自动清空。"
        )
    return ""


class PathPolicy:
    """PascalCase namespace mirroring the C# static class (plus Python names)."""

    ExcludedDirectoryNames = EXCLUDED_DIRECTORY_NAMES
    FingerprintDatabaseNames = FINGERPRINT_DATABASE_NAMES
    SidecarExtensions = SIDECAR_EXTENSIONS

    IsExcludedDirectoryName = staticmethod(is_excluded_directory_name)
    IsTempFileName = staticmethod(is_temp_file_name)
    IsFingerprintDatabaseFileName = staticmethod(is_fingerprint_database_file_name)
    IsSidecarFileName = staticmethod(is_sidecar_file_name)
    IsApplicationFileName = staticmethod(is_application_file_name)
    ComparisonKey = staticmethod(comparison_key)
    PathsEqual = staticmethod(paths_equal)
    IsWithinOrEqual = staticmethod(is_within_or_equal)
    SplitParent = staticmethod(split_parent)
    DirectoryOf = staticmethod(directory_of)
    FileNameOf = staticmethod(file_name_of)
    StemOf = staticmethod(stem_of)
    GetFinalOutputPath = staticmethod(get_final_output_path)
    GetBackupPath = staticmethod(get_backup_path)
    GetOutputPaths = staticmethod(get_output_paths)
    GetTrashRoot = staticmethod(get_trash_root)
    GetTrashDestination = staticmethod(get_trash_destination)
    TrashRelativePath = staticmethod(trash_relative_path)
    CreateTempPath = staticmethod(create_temp_path)
    StartButtonText = staticmethod(start_button_text)
    CleanupModeName = staticmethod(cleanup_mode_name)
    CleanupModeDescription = staticmethod(cleanup_mode_description)

    # snake_case aliases.
    is_excluded_directory_name = staticmethod(is_excluded_directory_name)
    is_temp_file_name = staticmethod(is_temp_file_name)
    is_fingerprint_database_file_name = staticmethod(is_fingerprint_database_file_name)
    is_sidecar_file_name = staticmethod(is_sidecar_file_name)
    is_application_file_name = staticmethod(is_application_file_name)
    comparison_key = staticmethod(comparison_key)
    paths_equal = staticmethod(paths_equal)
    is_within_or_equal = staticmethod(is_within_or_equal)
    split_parent = staticmethod(split_parent)
    directory_of = staticmethod(directory_of)
    file_name_of = staticmethod(file_name_of)
    stem_of = staticmethod(stem_of)
    get_final_output_path = staticmethod(get_final_output_path)
    get_backup_path = staticmethod(get_backup_path)
    get_output_paths = staticmethod(get_output_paths)
    get_trash_root = staticmethod(get_trash_root)
    get_trash_destination = staticmethod(get_trash_destination)
    trash_relative_path = staticmethod(trash_relative_path)
    create_temp_path = staticmethod(create_temp_path)
    start_button_text = staticmethod(start_button_text)
    cleanup_mode_name = staticmethod(cleanup_mode_name)
    cleanup_mode_description = staticmethod(cleanup_mode_description)


# PascalCase module-level aliases (C# method names).
IsExcludedDirectoryName = is_excluded_directory_name
IsTempFileName = is_temp_file_name
IsFingerprintDatabaseFileName = is_fingerprint_database_file_name
IsSidecarFileName = is_sidecar_file_name
IsApplicationFileName = is_application_file_name
ComparisonKey = comparison_key
PathsEqual = paths_equal
IsWithinOrEqual = is_within_or_equal
SplitParent = split_parent
DirectoryOf = directory_of
FileNameOf = file_name_of
StemOf = stem_of
GetFinalOutputPath = get_final_output_path
GetBackupPath = get_backup_path
GetOutputPaths = get_output_paths
GetTrashRoot = get_trash_root
GetTrashDestination = get_trash_destination
TrashRelativePath = trash_relative_path
CreateTempPath = create_temp_path
StartButtonText = start_button_text
CleanupModeName = cleanup_mode_name
CleanupModeDescription = cleanup_mode_description


__all__ = [
    "EXCLUDED_DIRECTORY_NAMES",
    "FINGERPRINT_DATABASE_NAMES",
    "SIDECAR_EXTENSIONS",
    "is_excluded_directory_name",
    "is_temp_file_name",
    "is_fingerprint_database_file_name",
    "is_sidecar_file_name",
    "is_application_file_name",
    "comparison_key",
    "paths_equal",
    "is_within_or_equal",
    "split_parent",
    "directory_of",
    "file_name_of",
    "stem_of",
    "get_final_output_path",
    "get_backup_path",
    "get_output_paths",
    "get_trash_root",
    "get_trash_destination",
    "trash_relative_path",
    "create_temp_path",
    "start_button_text",
    "cleanup_mode_name",
    "cleanup_mode_description",
    "PathPolicy",
    "SpaceEstimator",
    "SpaceEstimate",
    "SpaceEstimateItem",
    "IsExcludedDirectoryName",
    "IsTempFileName",
    "IsFingerprintDatabaseFileName",
    "IsSidecarFileName",
    "IsApplicationFileName",
    "ComparisonKey",
    "PathsEqual",
    "IsWithinOrEqual",
    "SplitParent",
    "DirectoryOf",
    "FileNameOf",
    "StemOf",
    "GetFinalOutputPath",
    "GetBackupPath",
    "GetOutputPaths",
    "GetTrashRoot",
    "GetTrashDestination",
    "TrashRelativePath",
    "CreateTempPath",
    "StartButtonText",
    "CleanupModeName",
    "CleanupModeDescription",
]
