"""Real capability checks for the external tools, not just version strings.

The Windows cwebp WIC build silently drops EXIF/XMP and some ffmpeg builds have a
broken 10-bit HEVC decoder. These tests catch both before a job is allowed to run.
"""
from __future__ import annotations

import os
import tempfile

from . import exiftool
from .core.metadata_compare import compare_images
from .tools import ToolSet, run_tool

_CACHE: dict[tuple, list[str]] = {}


def _cache_key(tools: ToolSet, mode: str) -> tuple:
    return (mode, tools.ffmpeg, tools.ffprobe, tools.cwebp, tools.exiftool, os.environ.get("MEDIASLIM_PERL"))


def validate_tools(tools: ToolSet, mode: str) -> list[str]:
    """Return a list of capability failures (empty list = verified)."""
    if not tools.is_complete:
        return []
    key = _cache_key(tools, mode)
    if key in _CACHE:
        return list(_CACHE[key])
    if mode == "image":
        failures = _check_cwebp_metadata(tools)
    else:
        failures = _check_ffmpeg_hdr(tools)
    if not failures:
        _CACHE[key] = []
    return failures


def _temp_dir() -> str:
    return tempfile.mkdtemp(prefix="mediaslim-toolcheck-")


def _cleanup(path: str) -> None:
    try:
        import shutil
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def _check_cwebp_metadata(tools: ToolSet) -> list[str]:
    if not (tools.ffmpeg and tools.cwebp and tools.exiftool):
        return []
    d = _temp_dir()
    try:
        source = os.path.join(d, "source.jpg")
        output = os.path.join(d, "output.webp")
        generated = run_tool([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "testsrc2=size=64x64:rate=1", "-frames:v", "1", "-q:v", "2", source,
        ], 120)
        if generated.returncode != 0 or not os.path.isfile(source):
            return ["cwebp 元数据自检失败：无法生成测试 JPEG（ffmpeg: " +
                    (generated.stderr or generated.stdout or "").strip()[-300:] + "）"]
        tagged = run_tool([
            *tools.exiftool_cmd(), "-overwrite_original", "-Make=MediaSlimSelfTest",
            "-Model=Probe", "-XMP:Creator=MediaSlimSelfTest", "-Description=selftest", "-Comment=", source,
        ], 120)
        if tagged.returncode != 0:
            return ["cwebp 元数据自检失败：ExifTool 无法写入测试元数据（" +
                    (tagged.stderr or tagged.stdout or "").strip()[-300:] + "）"]
        encoded = run_tool([
            tools.cwebp, "-quiet", "-q", "80", "-m", "4", "-metadata", "all", source, "-o", output,
        ], 240)
        if encoded.returncode != 0 or not os.path.isfile(output):
            return ["cwebp 自检编码失败（" + (encoded.stderr or encoded.stdout or "").strip()[-300:] + "）"]
        try:
            source_json = exiftool.read_image_metadata_json(tools, source)
            output_json = exiftool.read_image_metadata_json(tools, output)
        except exiftool.ExifToolError as exc:
            return ["cwebp 元数据自检失败：无法读取 ExifTool JSON：" + str(exc)]
        comparison = compare_images(source_json, output_json)
        if (not comparison.passed) or ("only ICC profile extraction" in (encoded.stderr or "").lower()):
            return ["cwebp 不能保留 EXIF/XMP（可能是 Windows WIC 构建或元数据被丢弃）。"
                    "请改用官方 libwebp-1.6.0-windows-x64-no-wic 构建；缺失字段：" +
                    ", ".join(comparison.missing_fields[:8]) + "；被改写：" +
                    ", ".join(comparison.changed_fields[:5])]
        return []
    except Exception as exc:
        return [f"cwebp 元数据自检异常（临时目录 {d}）：{type(exc).__name__}: {exc}"]
    finally:
        _cleanup(d)


def _check_ffmpeg_hdr(tools: ToolSet) -> list[str]:
    if not tools.ffmpeg:
        return []
    d = _temp_dir()
    try:
        sample = os.path.join(d, "hdr10_10bit.mp4")
        generated = run_tool([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "testsrc2=size=64x64:rate=10", "-t", "0.4", "-c:v", "libx265",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-x265-params", "hdr10=1:repeat-headers=1:log-level=error", sample,
        ], 240)
        if generated.returncode != 0 or not os.path.isfile(sample):
            return ["ffmpeg HDR10 10-bit HEVC 编码自检失败（请使用已验证的发行版，例如 Gyan 9.1 essentials_build）：" +
                    (generated.stderr or generated.stdout or "").strip()[-400:]]
        decoded = run_tool([
            tools.ffmpeg, "-v", "error", "-xerror", "-nostdin", "-i", sample,
            "-map", "0:v:0", "-f", "null", "-",
        ], 240)
        if decoded.returncode != 0 or (decoded.stderr or "").strip():
            return ["ffmpeg 10-bit HEVC 解码自检失败：该构建虽有 libx265，但解码器异常；"
                    "请更换已验证的 ffmpeg 发行版（Gyan 9.1 essentials_build）：" +
                    (decoded.stderr or decoded.stdout or "").strip()[-400:]]
        return []
    except Exception as exc:
        return [f"ffmpeg HDR10 解码自检异常（临时目录 {d}）：{type(exc).__name__}: {exc}"]
    finally:
        _cleanup(d)
