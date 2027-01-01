"""Hardware codec capability detection and quality parameter mapping.

Supported hardware list:
- Windows x64: NVIDIA GeForce RTX 30 / 40 / 50 series (NVENC + NVDEC)
- macOS arm64: Apple Silicon M1 and later (VideoToolbox)

Hardware decode/encode backends are enabled when capability detection and the
encoder self-test pass; otherwise preflight blocks hardware jobs with a clear
reason instead of silently falling back to software.  The quality mapping below
(``community-hardware-v1``) remains provisional until a real-device matrix is
calibrated.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import sys
import tempfile
import threading
from dataclasses import dataclass

from .core.models import ErrorCodes
from .tools import ToolSet, run_tool

#: Hardware decode + hardware encode backends are enabled for supported hardware.
HARDWARE_CONVERSION_ENABLED = True
HARDWARE_ENCODE_ENABLED = True
#: Conservative source codec allow-list for the hardware path.
SUPPORTED_SOURCE_CODECS = frozenset({"h264", "hevc"})
#: Community-experience quality mapping (provisional standard; see docs/QUALITY_POLICY_V5.md).
HARDWARE_QUALITY_MAPPING_VERSION = "community-hardware-v1"
NVENC_LOSSLESS_CRF_THRESHOLD = 18
NVENC_STANDARD_OFFSET = 3
NVENC_LOSSLESS_OFFSET = 2
NVENC_CQ_MIN = 19
NVENC_CQ_MAX = 51
VIDEOTOOLBOX_BASE_Q = 82
VIDEOTOOLBOX_LOSSLESS_BOOST = 4
VIDEOTOOLBOX_Q_MIN = 45
VIDEOTOOLBOX_Q_MAX = 75

VIDEO_ENCODER_SOFTWARE = "software"
VIDEO_ENCODER_HARDWARE = "hardware"
VIDEO_ENCODERS = (VIDEO_ENCODER_SOFTWARE, VIDEO_ENCODER_HARDWARE)

_NVIDIA_SUPPORTED = re.compile(r"\bRTX\s*(?:30|40|50)\d{2}\b", re.IGNORECASE)
_APPLE_SUPPORTED = re.compile(r"^Apple\s+M([1-9]\d*)\b", re.IGNORECASE)

_HW_ENCODE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, str], "HardwareCapability"] = {}
_TUNE_CACHE: dict[str, str] = {}

_BACKEND_LABELS = {
    "nvenc": "NVIDIA NVENC",
    "videotoolbox": "Apple VideoToolbox",
}


@dataclass(frozen=True)
class HardwareCapability:
    platform: str
    available: bool
    backend: str | None = None
    encoder_name: str | None = None
    decoder_name: str | None = None
    hwaccel: str | None = None
    gpu_name: str = ""
    reason: str = ""
    conversion_ready: bool = False
    encode_ready: bool = False

    @property
    def backend_label(self) -> str:
        return _BACKEND_LABELS.get(self.backend or "", "")

    def to_dict(self) -> dict:
        return {
            "platform": self.platform,
            "available": bool(self.available),
            "backend": self.backend,
            "backend_label": self.backend_label,
            "encoder_name": self.encoder_name,
            "decoder_name": self.decoder_name,
            "hwaccel": self.hwaccel,
            "gpu_name": self.gpu_name,
            "reason": self.reason,
            "conversion_ready": bool(self.conversion_ready),
            "encode_ready": bool(self.encode_ready),
        }


def normalize_video_encoder(value: str | None) -> str:
    normalized = str(value or VIDEO_ENCODER_SOFTWARE).strip().lower()
    if normalized not in VIDEO_ENCODERS:
        raise ValueError("video_encoder 只能是 software / hardware")
    return normalized


def hardware_quality_params(backend: str, effective_crf: int) -> dict:
    """Map the x265 effective CRF target to hardware encoder quality parameters.

    Standard mapping follows community experience; CRF <= 18 ("lossless" target) is
    slightly raised in quality for safety at modest size cost.  Provisional values
    (community-hardware-v1) until real-device calibration is available.
    """
    crf = int(effective_crf)
    lossless = crf <= NVENC_LOSSLESS_CRF_THRESHOLD
    if backend == "nvenc":
        standard = max(NVENC_CQ_MIN, min(NVENC_CQ_MAX, crf + NVENC_STANDARD_OFFSET))
        raw = crf + (NVENC_LOSSLESS_OFFSET if lossless else NVENC_STANDARD_OFFSET)
        value = max(NVENC_CQ_MIN, min(NVENC_CQ_MAX, raw))
        return {
            "backend": backend,
            "mapping_version": HARDWARE_QUALITY_MAPPING_VERSION,
            "tier": "lossless" if lossless else "standard",
            "mode": "cq",
            "value": value,
            "standard_value": standard,
        }
    if backend == "videotoolbox":
        standard = max(VIDEOTOOLBOX_Q_MIN, min(VIDEOTOOLBOX_Q_MAX, VIDEOTOOLBOX_BASE_Q - crf))
        raw = VIDEOTOOLBOX_BASE_Q - crf + (VIDEOTOOLBOX_LOSSLESS_BOOST if lossless else 0)
        value = max(VIDEOTOOLBOX_Q_MIN, min(VIDEOTOOLBOX_Q_MAX, raw))
        return {
            "backend": backend,
            "mapping_version": HARDWARE_QUALITY_MAPPING_VERSION,
            "tier": "lossless" if lossless else "standard",
            "mode": "q:v",
            "value": value,
            "standard_value": standard,
        }
    raise ValueError(f"不支持的硬件编码后端：{backend}")


def _nvenc_tune_for_ffmpeg(ffmpeg: str | None) -> str:
    if not ffmpeg:
        return "hq"
    cached = _TUNE_CACHE.get(ffmpeg)
    if cached is not None:
        return cached
    tune = "hq"
    try:
        r = run_tool([ffmpeg, "-hide_banner", "-h", "encoder=hevc_nvenc"], 15)
        if r.returncode == 0 and "uhq" in (r.stdout or "") + (r.stderr or ""):
            tune = "uhq"
    except Exception:
        pass
    _TUNE_CACHE[ffmpeg] = tune
    return tune


def nvenc_tune(tools: ToolSet) -> str:
    return _nvenc_tune_for_ffmpeg(tools.ffmpeg)


def is_supported_nvidia_gpu(name: str | None) -> bool:
    return bool(_NVIDIA_SUPPORTED.search(name or ""))


def video_source_skip_reason(probe) -> tuple[str, str] | None:
    """Return (error_code, message) when a source cannot use the hardware path."""
    video = probe.primary_video
    if video is None:
        return None
    if probe.is_hdr or video.is_hdr:
        return (
            ErrorCodes.HARDWARE_HDR_UNSUPPORTED,
            "硬件加速跳过 HDR 视频（保留源文件；可用软件编码单独建立任务处理）",
        )
    pixel_format = (video.pixel_format or "").strip().lower()
    if (video.bit_depth or 0) > 8 or pixel_format not in ("yuv420p", "yuvj420p"):
        return (
            ErrorCodes.HARDWARE_UNSUPPORTED_FORMAT,
            f"硬件加速仅支持 8-bit 4:2:0 SDR 视频（当前 "
            f"{video.pixel_format or '未知'}/{video.bit_depth}-bit），跳过并保留源文件",
        )
    codec = (video.codec_name or "").strip().lower()
    if codec not in SUPPORTED_SOURCE_CODECS:
        return (
            ErrorCodes.HARDWARE_UNSUPPORTED_FORMAT,
            f"硬件加速暂不支持源视频编码 {video.codec_name or '未知'}"
            "（当前仅支持 H.264 / HEVC），跳过并保留源文件",
        )
    return None


def is_supported_apple_chip(name: str | None) -> bool:
    return bool(_APPLE_SUPPORTED.match((name or "").strip()))


def clear_hardware_cache() -> None:
    _CACHE.clear()
    _TUNE_CACHE.clear()


def hardware_encode_lock() -> threading.Lock:
    """Process-wide lock so only one hardware encode session runs at a time."""
    return _HW_ENCODE_LOCK


def _list_nvidia_gpu_names() -> list[str]:
    try:
        r = run_tool(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], 10)
        if r.returncode == 0 and (r.stdout or "").strip():
            return [line.strip() for line in r.stdout.splitlines() if line.strip()]
    except Exception:
        pass
    if sys.platform == "win32":
        script = "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"
        try:
            r = run_tool(["powershell.exe", "-NoProfile", "-Command", script], 15)
            if r.returncode == 0 and r.stdout:
                return [line.strip() for line in r.stdout.splitlines() if line.strip()]
        except Exception:
            pass
    return []


def _macos_chip_name() -> str:
    for exe in ("sysctl", "/usr/sbin/sysctl"):
        try:
            r = run_tool([exe, "-n", "machdep.cpu.brand_string"], 5)
        except Exception:
            continue
        if r.returncode == 0 and (r.stdout or "").strip():
            return r.stdout.strip()
    return ""


def _ffmpeg_encoders(ffmpeg: str | None) -> set[str]:
    if not ffmpeg:
        return set()
    try:
        r = run_tool([ffmpeg, "-hide_banner", "-encoders"], 20)
    except Exception:
        return set()
    if r.returncode != 0:
        return set()
    names: set[str] = set()
    for raw in (r.stdout or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("-") or ":" in line.split()[0]:
            continue
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) >= 3 and all(c in "VASDTF." for c in parts[0]):
            names.add(parts[1])
        else:
            names.add(parts[0])
    return names


def _ffmpeg_hwaccels(ffmpeg: str | None) -> set[str]:
    if not ffmpeg:
        return set()
    try:
        r = run_tool([ffmpeg, "-hide_banner", "-hwaccels"], 20)
    except Exception:
        return set()
    if r.returncode != 0:
        return set()
    accels: set[str] = set()
    for raw in (r.stdout or "").splitlines():
        value = raw.strip().lower()
        if value and value != "hardware acceleration methods:":
            accels.add(value)
    return accels


def _selftest_encode(tools: ToolSet, backend: str) -> tuple[bool, str]:
    if not tools.ffmpeg:
        return False, "缺少 ffmpeg"
    workdir = tempfile.mkdtemp(prefix="mediaslim-hwcheck-")
    out = os.path.join(workdir, "probe.mp4")
    encoder = "hevc_nvenc" if backend == "nvenc" else "hevc_videotoolbox"

    def build_command(tune: str | None) -> list[str]:
        # Turing+ NVENC requires width >= 129 for HEVC; 128-wide clips fail with EINVAL.
        cmd = [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=256x144:rate=10", "-t", "0.3",
            "-frames:v", "3", "-c:v", encoder,
        ]
        if backend == "nvenc":
            cmd += ["-profile:v", "main", "-preset", "p7", "-tune", tune or "hq",
                    "-rc", "vbr", "-cq", "30", "-b:v", "0"]
        else:
            cmd += ["-profile:v", "main", "-q:v", "60", "-b:v", "0",
                    "-allow_sw", "0", "-realtime", "0", "-prio_speed", "0"]
        cmd += ["-pix_fmt", "yuv420p", "-an", "-f", "mp4", out]
        return cmd

    def attempt(tune: str | None) -> tuple[bool, str]:
        try:
            r = run_tool(build_command(tune), 30)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) <= 0:
            err = (r.stderr or r.stdout or f"ffmpeg 退出码 {r.returncode}").strip()
            return False, err[-600:]
        return True, ""

    try:
        tune = _nvenc_tune_for_ffmpeg(tools.ffmpeg) if backend == "nvenc" else None
        ok, detail = attempt(tune)
        if not ok and backend == "nvenc" and tune == "uhq":
            try:
                if os.path.exists(out):
                    os.unlink(out)
            except OSError:
                pass
            ok, detail = attempt("hq")
            if ok:
                _TUNE_CACHE[tools.ffmpeg] = "hq"
        return ok, detail
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _unavailable(platform_name: str, reason: str, *, gpu_name: str = "") -> HardwareCapability:
    return HardwareCapability(
        platform=platform_name, available=False, backend=None, encoder_name=None,
        decoder_name=None, hwaccel=None, gpu_name=gpu_name, reason=reason,
        conversion_ready=False,
    )


def _detect_uncached(tools: ToolSet) -> HardwareCapability:
    if sys.platform == "win32":
        platform_name = "windows"
        names = _list_nvidia_gpu_names()
        matched = next((n for n in names if is_supported_nvidia_gpu(n)), None)
        if not matched:
            detail = ("；当前显卡：" + "、".join(names)) if names else ""
            return _unavailable(
                platform_name,
                "未检测到受支持的 NVIDIA 显卡（需要 RTX 30 系及以上）" + detail,
                gpu_name="、".join(names),
            )
        backend, encoder, decoder, hwaccel, gpu_name = (
            "nvenc", "hevc_nvenc", "nvdec", "cuda", matched,
        )
        required_accels = {"cuda", "nvdec"}
    elif sys.platform == "darwin":
        platform_name = "macos"
        if platform.machine() != "arm64":
            return _unavailable(
                platform_name, "仅支持 Apple Silicon（M1 及以上）硬件加速"
            )
        chip = _macos_chip_name()
        if not is_supported_apple_chip(chip):
            detail = f"（当前芯片：{chip}）" if chip else ""
            return _unavailable(
                platform_name,
                "未检测到受支持的 Apple Silicon（需要 M1 及以上）" + detail,
                gpu_name=chip,
            )
        backend, encoder, decoder, hwaccel, gpu_name = (
            "videotoolbox", "hevc_videotoolbox", "videotoolbox", "videotoolbox", chip,
        )
        required_accels = {"videotoolbox"}
    else:
        return _unavailable(sys.platform, "硬件加速仅支持 Windows 和 macOS")

    if not tools.ffmpeg:
        return _unavailable(platform_name, "缺少 ffmpeg，无法使用硬件加速", gpu_name=gpu_name)
    encoders = _ffmpeg_encoders(tools.ffmpeg)
    if encoder not in encoders:
        return _unavailable(
            platform_name,
            f"当前 ffmpeg 缺少 {encoder} 编码器",
            gpu_name=gpu_name,
        )
    hwaccels = _ffmpeg_hwaccels(tools.ffmpeg)
    if not (hwaccels & required_accels):
        return _unavailable(
            platform_name,
            f"当前 ffmpeg 缺少 {decoder} 硬件解码支持",
            gpu_name=gpu_name,
        )
    ok, detail = _selftest_encode(tools, backend)
    if not ok:
        return _unavailable(
            platform_name,
            f"{_BACKEND_LABELS.get(backend, backend)} 硬件编码自检失败：{detail}",
            gpu_name=gpu_name,
        )
    return HardwareCapability(
        platform=platform_name,
        available=True,
        backend=backend,
        encoder_name=encoder,
        decoder_name=decoder,
        hwaccel=hwaccel,
        gpu_name=gpu_name,
        reason="",
        conversion_ready=HARDWARE_CONVERSION_ENABLED,
        encode_ready=HARDWARE_ENCODE_ENABLED,
    )


def detect_hardware(tools: ToolSet) -> HardwareCapability:
    key = (sys.platform, tools.ffmpeg or "", tools.ffprobe or "")
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    capability = _detect_uncached(tools)
    _CACHE[key] = capability
    return capability
