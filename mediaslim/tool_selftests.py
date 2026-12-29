"""Real capability checks for the external tools, not just version strings.

The Windows cwebp WIC build silently drops EXIF/XMP and some ffmpeg builds have a
broken 10-bit HEVC decoder. These tests catch both before a job is allowed to run.
"""
from __future__ import annotations

import os
import struct
import sys
import tempfile

from . import exiftool
from .core.metadata_compare import compare_images
from .tools import ToolSet, run_tool, run_tool_bytes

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
    path = tempfile.mkdtemp(prefix="mediaslim-toolcheck-")
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
            if n and buf.value:
                return buf.value
        except Exception:
            pass
    return path


def _cleanup(path: str) -> None:
    try:
        import shutil
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def _app1(payload: bytes) -> bytes:
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def _tagged_test_jpeg(jpeg: bytes) -> bytes:
    from PIL import Image
    if not jpeg.startswith(b"\xff\xd8"):
        raise ValueError("ffmpeg 返回的 JPEG 缺少 SOI")
    exif = Image.Exif()
    exif[0x010F] = "MediaSlimSelfTest"
    exif[0x0110] = "Probe"
    xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" '
        b'dc:creator="MediaSlimSelfTest"/></rdf:RDF></x:xmpmeta>'
    )
    return (
        jpeg[:2]
        + _app1(exif.tobytes())
        + _app1(b"http://ns.adobe.com/xap/1.0/\x00" + xmp)
        + jpeg[2:]
    )


def _check_cwebp_metadata(tools: ToolSet) -> list[str]:
    if not (tools.ffmpeg and tools.cwebp and tools.exiftool):
        return []
    d = _temp_dir()
    source = os.path.join(d, "source.jpg")
    try:
        # Generate and tag the JPEG in memory; ffmpeg writes to stdout so no
        # image2 file-output path issues on Windows.
        generated = run_tool_bytes([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "testsrc2=size=64x64:rate=1", "-frames:v", "1", "-q:v", "2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-",
        ], 120)
        if generated.returncode != 0 or not generated.stdout:
            err = (generated.stderr or b"").decode("utf-8", "replace").strip()[-300:]
            return [f"cwebp 元数据自检失败：无法生成测试 JPEG（ffmpeg: {err}）"]
        try:
            tagged = _tagged_test_jpeg(generated.stdout)
        except Exception as exc:
            return [f"cwebp 元数据自检失败：无法生成测试元数据（{type(exc).__name__}: {exc}）"]
        # cwebp CLI requires a file path for input (no stdin support); this is
        # the only temporary file written by the self-test.
        try:
            with open(source, "wb") as f:
                f.write(tagged)
        except OSError as exc:
            return [f"cwebp 元数据自检失败：无法写入测试 JPEG（{source}: {exc}）"]
        encoded = run_tool_bytes([
            tools.cwebp, "-quiet", "-q", "80", "-m", "4", "-metadata", "all",
            source, "-o", "-",
        ], 240)
        try:
            os.unlink(source)
        except OSError:
            pass
        encoded_err = (encoded.stderr or b"").decode("utf-8", "replace")
        if encoded.returncode != 0 or not encoded.stdout:
            return ["cwebp 自检编码失败（" + encoded_err.strip()[-300:] + "）"]
        try:
            source_json = exiftool.read_image_metadata_json_bytes(tools, tagged)
            output_json = exiftool.read_image_metadata_json_bytes(tools, encoded.stdout)
        except exiftool.ExifToolError as exc:
            return ["cwebp 元数据自检失败：无法读取 ExifTool JSON：" + str(exc)]
        comparison = compare_images(source_json, output_json)
        if (not comparison.passed) or ("only ICC profile extraction" in encoded_err.lower()):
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
    try:
        # Fully in memory: fragmented MP4 through stdout/stdin; no temp files.
        generated = run_tool_bytes([
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "testsrc2=size=64x64:rate=10", "-t", "0.4", "-c:v", "libx265",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-x265-params", "hdr10=1:repeat-headers=1:log-level=error",
            "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-",
        ], 240)
        if generated.returncode != 0 or not generated.stdout:
            err = (generated.stderr or b"").decode("utf-8", "replace").strip()[-400:]
            return ["ffmpeg HDR10 10-bit HEVC 编码自检失败（请使用已验证的发行版，例如 Gyan 9.1 essentials_build）：" + err]
        decoded = run_tool_bytes([
            tools.ffmpeg, "-v", "error", "-xerror", "-nostdin", "-i", "-",
            "-map", "0:v:0", "-f", "null", "-",
        ], 240, input=generated.stdout)
        dec_err = (decoded.stderr or b"").decode("utf-8", "replace")
        if decoded.returncode != 0 or dec_err.strip():
            return ["ffmpeg 10-bit HEVC 解码自检失败：该构建虽有 libx265，但解码器异常；"
                    "请更换已验证的 ffmpeg 发行版（Gyan 9.1 essentials_build）：" + dec_err.strip()[-400:]]
        return []
    except Exception as exc:
        return [f"ffmpeg HDR10 解码自检异常：{type(exc).__name__}: {exc}"]
