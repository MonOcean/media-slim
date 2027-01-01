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


_VIDEO_METRICS_CACHE: dict[tuple, dict] = {}


def clear_video_metrics_selftest_cache() -> None:
    _VIDEO_METRICS_CACHE.clear()


def video_metrics_selftest(tools: ToolSet) -> dict:
    """视频质量指标（libvmaf / ssim）最小能力自检，用于 ``mediaslim tools`` 报告。

    自检失败/缺少滤镜只写入报告，不阻断普通转换（不加入 ``validate_tools`` 的失败列表）。
    使用 128x96、0.5s 的两路 lavfi 合成输入，不写任何用户媒体文件，临时目录用完即删。
    """
    from . import video_quality

    key = (tools.ffmpeg or "", tools.ffprobe or "")
    cached = _VIDEO_METRICS_CACHE.get(key)
    if cached is not None:
        return _copy_report(cached)

    report: dict = {
        "supported": {"vmaf": False, "ssim": False},
        "vmaf": {"supported": False, "ok": False, "detail": "", "mean": None},
        "ssim": {"supported": False, "ok": False, "detail": "", "mean": None},
        "ok": False,
        "detail": "",
    }
    if not tools.ffmpeg:
        report["detail"] = "缺少 ffmpeg，无法检测视频质量指标"
        report["vmaf"]["detail"] = "缺少 ffmpeg"
        report["ssim"]["detail"] = "缺少 ffmpeg"
        _VIDEO_METRICS_CACHE[key] = _copy_report(report)
        return report

    support = video_quality.detect_video_metrics_support(tools)
    report["supported"] = {"vmaf": bool(support.get("vmaf")), "ssim": bool(support.get("ssim"))}
    d = _temp_dir()
    try:
        for metric_name, filter_key, key_name in (
            ("vmaf", "vmaf", "vmaf"),
            ("ssim", "ssim", "ssim"),
        ):
            entry = report[key_name]
            if not support.get(filter_key):
                entry["supported"] = False
                entry["ok"] = False
                entry["detail"] = (
                    "当前 ffmpeg 未提供 libvmaf 滤镜" if metric_name == "vmaf"
                    else "当前 ffmpeg 未提供 ssim 滤镜"
                )
                continue
            entry["supported"] = True
            log_name = "selftest-vmaf.json" if metric_name == "vmaf" else "selftest-ssim.log"
            log_file = os.path.join(d, log_name)
            try:
                if os.path.exists(log_file):
                    os.unlink(log_file)
            except OSError:
                pass
            try:
                graph = video_quality.build_metric_filter_graph(
                    metric_name, log_path=log_name, n_threads=4,
                )
                cmd = [
                    tools.ffmpeg, "-hide_banner",
                    "-loglevel", "error" if metric_name == "vmaf" else "info",
                    "-nostdin", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=10:duration=0.5",
                    "-f", "lavfi", "-i", "testsrc=size=128x96:rate=10:duration=0.5",
                    "-filter_complex", graph,
                    "-an", "-sn", "-dn", "-f", "null", "-",
                ]
                result = run_tool(cmd, 60, cwd=d)
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or "").strip()[-400:]
                    entry["ok"] = False
                    entry["detail"] = (
                        f"{metric_name.upper()} 自检运行失败："
                        + (detail or f"ffmpeg 退出码 {result.returncode}")
                    )
                    continue
                if metric_name == "vmaf":
                    if not os.path.isfile(log_file):
                        entry["ok"] = False
                        entry["detail"] = "VMAF 自检未生成 JSON 日志（可能缺少默认 VMAF 模型）"
                        continue
                    with open(log_file, encoding="utf-8", errors="replace") as handle:
                        text = handle.read()
                    metrics = video_quality.parse_vmaf_json(text, fps=10.0, window_seconds=1.0)
                else:
                    stats_text = ""
                    if os.path.isfile(log_file):
                        with open(log_file, encoding="utf-8", errors="replace") as handle:
                            stats_text = handle.read()
                    if not stats_text.strip() or "All:" not in stats_text:
                        stats_text = (stats_text + "\n" + (result.stderr or "")).strip()
                    metrics = video_quality.parse_ssim_stats(
                        stats_text, fps=10.0, window_seconds=1.0,
                    )
                if metrics.frames <= 0 or not (metrics.mean == metrics.mean):
                    entry["ok"] = False
                    entry["detail"] = f"{metric_name.upper()} 自检返回无效帧数或分数"
                    continue
                entry["ok"] = True
                entry["mean"] = float(metrics.mean)
                entry["detail"] = (
                    f"{metric_name.upper()} 自检通过（{metrics.frames} 帧，均值 {metrics.mean:.4f}）"
                )
            except Exception as exc:
                entry["ok"] = False
                entry["detail"] = f"{metric_name.upper()} 自检异常：{type(exc).__name__}: {exc}"
    finally:
        _cleanup(d)

    ok_metrics = [
        name for name in ("vmaf", "ssim")
        if report[name]["supported"] and report[name]["ok"]
    ]
    report["ok"] = bool(ok_metrics)
    if ok_metrics:
        report["detail"] = "视频质量指标自检通过：" + "、".join(n.upper() for n in ok_metrics)
    elif report["supported"]["vmaf"] or report["supported"]["ssim"]:
        report["detail"] = "检测到视频质量滤镜但最小运行自检失败"
    else:
        report["detail"] = "当前 ffmpeg 未提供 libvmaf/ssim 滤镜（仅影响源质量自适应预览）"
    _VIDEO_METRICS_CACHE[key] = _copy_report(report)
    return report


def _copy_report(report: dict) -> dict:
    import copy
    return copy.deepcopy(report)
