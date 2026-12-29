"""Filesystem scan + media sniffing for the Python implementation."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .core import path_policy
from .core.models import CleanupMode, MediaKind, MediaMode
from .ports import Entry, Filesystem


@dataclass
class ScanResult:
    items: list[dict] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    scanned_entries: int = 0


IMAGE_KINDS = {MediaKind.JPEG, MediaKind.PNG, MediaKind.TIFF, MediaKind.BMP}
FEATURE_IMAGE_EXTS = {".webp"}
VIDEO_KINDS = {
    MediaKind.MP4, MediaKind.MOV, MediaKind.MKV, MediaKind.AVI, MediaKind.WEBM,
    MediaKind.FLV, MediaKind.MPEG_TS, MediaKind.WMV,
}
IMAGE_EXTS = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".dib", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm", ".flv", ".ts", ".mts", ".m2ts", ".wmv", ".asf"}


def _skip(res: ScanResult, reason: str) -> None:
    res.skipped[reason] = res.skipped.get(reason, 0) + 1


def sniff_media(fs: Filesystem, path: str, name: str) -> tuple[MediaKind, MediaMode] | None:
    """Identify media by magic bytes. Extension mismatches are rejected safely."""
    ext = os.path.splitext(name)[1].lower()
    try:
        head = fs.read_head(path, 200)
    except OSError:
        return None
    kind: MediaKind | None = None
    if head.startswith(b"\xff\xd8\xff"):
        kind = MediaKind.JPEG
    elif head.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = MediaKind.PNG
    elif head[:4] in (b"II*\x00", b"MM\x00*"):
        kind = MediaKind.TIFF
    elif head[:2] == b"BM":
        kind = MediaKind.BMP
    elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        kind = MediaKind.WEBP
    elif head[:6] in (b"GIF87a", b"GIF89a"):
        kind = MediaKind.GIF
    elif len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12].lower()
        if brand in (b"avif", b"avis"):
            kind = MediaKind.AVIF
        elif brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"):
            kind = MediaKind.HEIC
        elif ext == ".mov" or brand == b"qt  ":
            kind = MediaKind.MOV
        else:
            kind = MediaKind.MP4
    elif head.startswith(b"\x1aE\xdf\xa3"):
        # EBML: WebM has a "webm" DocType string in the header, Matroska uses "matroska".
        kind = MediaKind.WEBM if b"webm" in head.lower() else MediaKind.MKV
    elif head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        kind = MediaKind.AVI
    elif head.startswith(b"FLV"):
        kind = MediaKind.FLV
    elif head[:4] == b"\x30\x26\xb2\x75":
        kind = MediaKind.WMV
    elif len(head) > 0 and head[0] == 0x47 and (len(head) < 188 or head[188] == 0x47):
        kind = MediaKind.MPEG_TS

    if kind is None:
        return None
    if kind in IMAGE_KINDS:
        if ext and ext not in IMAGE_EXTS:
            return None
        if ext not in IMAGE_EXTS:
            return None
        return kind, MediaMode.IMAGE
    if kind in VIDEO_KINDS:
        if ext not in VIDEO_EXTS:
            return None
        return kind, MediaMode.VIDEO
    # known but not convertible (webp/heic/avif/gif/raw...)
    return kind, MediaMode.VIDEO if kind in VIDEO_KINDS else MediaMode.IMAGE


def scan_tree(fs: Filesystem, root: str, mode: str | MediaMode, *,
              include_webp: bool = False) -> ScanResult:
    """Walk a source root and return candidate file item dicts.

    Hidden/system files, symlinks/reparse points, application temp files, fingerprint
    databases and excluded directories are skipped. ``include_webp`` is used by the
    feature catalog so duplicate analysis can index existing WebP images; conversion
    tasks keep skipping them as already-efficient outputs.
    """
    wanted = MediaMode(mode)
    res = ScanResult()
    root = fs.normalize(root)
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            children = list(fs.iter_children(directory))
        except OSError as exc:
            res.issues.append(f"无法枚举目录 {directory}: {exc}")
            continue
        for entry in children:
            res.scanned_entries += 1
            try:
                if fs.is_link_or_reparse(entry):
                    _skip(res, "SYMLINK_OR_REPARSE")
                    continue
                if entry.is_dir:
                    if path_policy.is_excluded_directory_name(entry.name) or fs.is_hidden(entry):
                        _skip(res, "EXCLUDED_DIRECTORY")
                    else:
                        stack.append(entry.path)
                    continue
                if path_policy.is_temp_file_name(entry.name):
                    _skip(res, "APPLICATION_TEMP")
                    continue
                if path_policy.is_fingerprint_database_file_name(entry.name):
                    _skip(res, "FINGERPRINT_DATABASE")
                    continue
                if not entry.is_dir and (fs.is_hidden(entry) or entry.name.startswith(".")):
                    _skip(res, "HIDDEN_OR_SYSTEM")
                    continue
                if path_policy.is_sidecar_file_name(entry.name):
                    _skip(res, "SIDECAR")
                    continue
                ext = os.path.splitext(entry.name)[1].lower()
                allowed_image_exts = IMAGE_EXTS | (FEATURE_IMAGE_EXTS if include_webp else set())
                if wanted is MediaMode.IMAGE and ext not in allowed_image_exts:
                    _skip(res, "UNSUPPORTED_EXTENSION")
                    continue
                if wanted is MediaMode.VIDEO and ext not in VIDEO_EXTS:
                    _skip(res, "UNSUPPORTED_EXTENSION")
                    continue
                detected = sniff_media(fs, entry.path, entry.name)
                if detected is None:
                    _skip(res, "UNSUPPORTED_OR_SUSPICIOUS")
                    continue
                kind, mode_of_file = detected
                if mode_of_file is not wanted:
                    _skip(res, "OTHER_MODE")
                    continue
                if wanted is MediaMode.IMAGE and kind not in IMAGE_KINDS:
                    if not (include_webp and kind is MediaKind.WEBP):
                        _skip(res, "ALREADY_EFFICIENT_OR_UNSUPPORTED")
                        continue
                if wanted is MediaMode.VIDEO and kind not in VIDEO_KINDS:
                    _skip(res, "UNSUPPORTED_VIDEO")
                    continue
                if entry.size <= 0:
                    _skip(res, "ZERO_LENGTH")
                    continue
                out = path_policy.get_output_paths(entry.path, wanted)
                res.items.append({
                    "relative_path": os.path.relpath(entry.path, root).replace(os.sep, "/"),
                    "original_path": entry.path,
                    "final_output_path": out.final_output_path,
                    "backup_path": out.backup_path,
                    "cleanup_target_path": out.cleanup_target_path,
                    "kind": kind.value,
                    "source_size": entry.size,
                    "source_mtime_ns": entry.mtime_ns,
                })
            except OSError as exc:
                res.issues.append(f"{entry.path}: {exc}")
    return res
