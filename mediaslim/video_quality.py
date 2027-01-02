"""视频源质量自适应：预览抽段、VMAF/SSIM 度量与目标编码参数选择。

本模块由引擎预检（``engine._run_video_quality_selection``）与试样
（``sample._sample_video``）调用；自身不读写任务库、不改源文件。设计要点：

- 抽段：确定性均匀取 2–3 段，按分辨率控制预算，使用帧精确重编码抽取参考片段
  （FFV1 无损，禁止 ``-c copy`` 关键帧不精确）；以视频流时长而非容器时长规划，
  跳过抽不到有效帧的 0 帧段。
- 预览编码：与最终编码器/后端/preset 保持一致，仅编码视频流（``-an -sn -dn``），
  沿用现有 HDR/10-bit/pix_fmt、颜色参数与轨道名元数据语义。
- 指标：优先 VMAF（libvmaf），不可用或运行期计算失败时回退 SSIM；两侧先统一时间基
  ``settb=AVTB`` 再按帧序号 ``setpts=N`` 归一化时间戳（避免不同容器 timebase 下
  ``N/FRAME_RATE/TB`` 浮点取整误差导致 framesync 错帧）；校验源/预览帧数一致。
- 体积估算：预览视频实际字节 / 时长外推视频码率，音频/字幕按源流码率单独估计，
  再加小比例封装开销；结果明确标记为估算值（可能有误差）。
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Sequence

from . import hardware
from .core.models import VideoProbe, VideoStreamInfo
from .core.quality import DEFAULT_MIN_SAVING_RATIO, X265_PRESETS, resolve_x265_preset
from .tools import ToolCancelled, ToolSet, run_tool, run_tool_progress

VERSION = "video-quality-adaptive-v1"

METRIC_VMAF = "vmaf"
METRIC_SSIM = "ssim"
METRIC_NONE = "none"
SUPPORTED_METRICS = (METRIC_VMAF, METRIC_SSIM)

BACKEND_X265 = "x265"
BACKEND_NVENC = "nvenc"
BACKEND_VIDEOTOOLBOX = "videotoolbox"
SUPPORTED_BACKENDS = (BACKEND_X265, BACKEND_NVENC, BACKEND_VIDEOTOOLBOX)

MODE_CRF = "crf"
MODE_CQ = "cq"
MODE_QV = "q:v"

VMAF_FILTER = "libvmaf"
SSIM_FILTER = "ssim"
DEFAULT_WINDOW_SECONDS = 1.0
VMAF_N_THREADS = 8

#: 体积估算的封装开销比例（视频 + 透传流体积之上的小比例余量）。
CONTAINER_OVERHEAD_RATIO = 0.005
#: 预检低收益跳过的估算误差安全余量（比例）。抽段预览码率通常因每段关键帧、
#: 容器开销与短片段码率控制而略高于整片实际码率，且抽段不一定覆盖全部场景；
#: 仅当预估节省率低于 ``min_saving_ratio - PREFLIGHT_LOW_GAIN_MARGIN`` 时才在
#: 预检阶段跳过，避免把仍有收益的视频误跳过。最终整片完成后仍按真实输出体积
#: 与同一门槛判定（未在预检跳过的低收益视频会在终检时跳过并保留源文件）。
PREFLIGHT_LOW_GAIN_MARGIN = 0.05
ESTIMATE_NOTE = (
    "体积与节省率为基于抽段预览码率外推的估算值，"
    "实际输出可能因场景复杂度、码率波动与封装差异存在误差"
)

#: 目标质量档位（Phase 0 实测阈值）：(VMAF 均值, VMAF 1s 窗最低) / (SSIM 均值, SSIM 1s 窗最低)
TARGET_PROFILES: dict[str, dict[str, Any]] = {
    "lossless": {
        "vmaf": (96.0, 94.0),
        "ssim": (0.992, 0.990),
        "crf_range": (16, 24),
    },
    "general": {
        "vmaf": (95.0, 93.0),
        "ssim": (0.988, 0.985),
        "crf_range": (18, 28),
    },
}

#: 抽段预算：分辨率档位 -> (段数, 每段秒数)。
_SEGMENT_PLANS: dict[str, tuple[int, float]] = {
    "720p": (2, 2.0),
    "1080p": (3, 1.0),
    "4k": (2, 1.0),
}
_TWO_SEGMENT_ANCHORS = (0.25, 0.75)
_THREE_SEGMENT_ANCHORS = (0.10, 0.50, 0.90)

#: 单候选超时与总预算（4K 更宽松，与 Phase 0 实测耗时匹配）。
PER_CANDIDATE_TIMEOUT_STANDARD_SECONDS = 45.0
PER_CANDIDATE_TIMEOUT_4K_SECONDS = 120.0
TOTAL_BUDGET_STANDARD_SECONDS = 120.0
TOTAL_BUDGET_4K_SECONDS = 240.0

#: 质量单调性检查容差（测量噪声范围内允许轻微波动）。
MONOTONICITY_TOLERANCE_VMAF = 0.5
MONOTONICITY_TOLERANCE_SSIM = 0.002

_METRICS_SUPPORT_CACHE: dict[str, dict[str, bool]] = {}
_METRICS_SUPPORT_LOCK = threading.Lock()


@dataclass(frozen=True)
class PreviewSegment:
    """预览抽段：从源视频第 start_seconds 秒开始取 duration_seconds 秒。"""

    start_seconds: float
    duration_seconds: float

    @property
    def end_seconds(self) -> float:
        return self.start_seconds + self.duration_seconds


@dataclass(frozen=True)
class PreviewMetrics:
    """预览编码相对参考片段的客观质量指标。"""

    metric: str
    mean: float
    min_window: float
    frames: int
    fps: float = 0.0
    window_seconds: float = DEFAULT_WINDOW_SECONDS
    min_window_start_frame: int = 0
    min_frame: float | None = None
    max_frame: float | None = None
    harmonic_mean: float | None = None
    segment_count: int = 1


@dataclass(frozen=True)
class CandidateSpec:
    """一个待验证的编码质量候选（canonical CRF + 原生参数映射）。"""

    canonical_crf: int
    backend: str
    mode: str
    value: int
    mapping_version: str = ""
    tier: str = ""


@dataclass(frozen=True)
class PreviewEvaluation:
    """候选编码参数的一次预览评估结果（可注入 fake evaluator 做纯搜索测试）。"""

    metrics: PreviewMetrics
    preview_bytes: int
    preview_seconds: float
    secondary_metrics: PreviewMetrics | None = None


@dataclass(frozen=True)
class CandidateEvaluation:
    """候选搜索结果记录（含通过/未通过阈值）。"""

    canonical_crf: int
    backend: str
    mode: str
    value: int
    passed: bool
    metrics: PreviewMetrics | None = None
    preview_bytes: int = 0
    preview_seconds: float = 0.0
    error: str = ""
    secondary_metrics: PreviewMetrics | None = None


@dataclass(frozen=True)
class OutputSizeEstimate:
    """基于预览码率的输出体积与节省率估算。"""

    video_bitrate_bps: int
    predicted_video_bytes: int
    predicted_passthrough_bytes: int
    predicted_container_overhead_bytes: int
    predicted_output_bytes: int
    predicted_saving_ratio: float | None
    source_size_bytes: int
    source_duration_seconds: float
    container_overhead_ratio: float = CONTAINER_OVERHEAD_RATIO
    is_estimate: bool = True
    note: str = ESTIMATE_NOTE


@dataclass
class VideoTargetDecision:
    """视频源质量自适应的目标参数决策。"""

    # 选中参数（fallback 时 mode=""、value/canonical_crf 为 None）
    backend: str = BACKEND_X265
    mode: str = ""
    value: int | None = None
    canonical_crf: int | None = None
    x265_preset: str = ""
    nvenc_tune: str | None = None
    target_mode: str = ""

    # 阈值与指标
    used_metric: str = METRIC_NONE
    mean_threshold: float | None = None
    min_window_threshold: float | None = None
    window_seconds: float = DEFAULT_WINDOW_SECONDS
    metrics: PreviewMetrics | None = None
    secondary_metric: str = ""
    secondary_mean_threshold: float | None = None
    secondary_min_window_threshold: float | None = None
    secondary_metrics: PreviewMetrics | None = None
    segments: list[PreviewSegment] = field(default_factory=list)
    preview_bytes: int = 0
    preview_seconds: float = 0.0
    preview_video_bitrate_bps: int = 0

    # 体积估算
    source_size_bytes: int = 0
    source_duration_seconds: float = 0.0
    predicted_video_bytes: int | None = None
    predicted_passthrough_bytes: int = 0
    predicted_container_overhead_bytes: int = 0
    predicted_output_bytes: int | None = None
    predicted_saving_ratio: float | None = None
    min_saving_ratio: float = 0.0
    estimate_is_estimate: bool = True
    estimate_note: str = ESTIMATE_NOTE

    # 结果标记与说明
    fallback: bool = False
    fallback_reason: str = ""
    failed_reason: str = ""
    cancelled: bool = False
    metric_fallback: bool = False
    metric_fallback_reason: str = ""
    skipped: bool = False
    skip_reason: str = ""
    reason: str = ""
    monotonicity_ok: bool = True
    candidates: list[CandidateEvaluation] = field(default_factory=list)
    elapsed_seconds: float = 0.0

    @property
    def preview_metrics(self) -> PreviewMetrics | None:
        """``metrics`` 的别名，便于调用方按语义读取。"""
        return self.metrics

    @property
    def selected(self) -> bool:
        return (
            not self.fallback
            and self.mode in (MODE_CRF, MODE_CQ, MODE_QV)
            and self.value is not None
            and self.canonical_crf is not None
        )


class VideoQualityError(RuntimeError):
    """视频质量预览/选择错误基类。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "",
        decision: VideoTargetDecision | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.decision = decision


class VideoQualitySelectionError(VideoQualityError):
    """不允许回退时，目标参数选择失败抛出的异常。"""


class VideoQualityCancelled(VideoQualityError):
    """预览流程被取消。"""

    def __init__(self, message: str = "已取消") -> None:
        super().__init__(message, reason="cancelled")


class VideoQualityEvaluationError(VideoQualityError):
    """单个候选/预览步骤失败（超时、滤镜错误、帧数不等、编码失败等）。"""


# ---------------------------------------------------------------------------
# 抽段规划
# ---------------------------------------------------------------------------


def _normalize_dimension(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def _resolution_tier(width: Any, height: Any) -> str:
    w = _normalize_dimension(width)
    h = _normalize_dimension(height)
    if w <= 0 or h <= 0:
        # 尺寸未知时按 1080p 预算处理，避免对未知大视频抽段过长。
        return "1080p"
    pixels = w * h
    long_edge = max(w, h)
    if pixels >= 3840 * 2160 * 0.75 or long_edge >= 3840:
        return "4k"
    if pixels >= 1920 * 1080 * 0.75 or long_edge >= 1920:
        return "1080p"
    return "720p"


def _place_segment(anchor: float, duration: float, length: float) -> PreviewSegment:
    center = duration * anchor
    start = center - length / 2.0
    start = max(0.0, min(duration - length, start))
    return PreviewSegment(start_seconds=start, duration_seconds=length)


def plan_preview_segments(
    duration_seconds: Any,
    width: Any,
    height: Any,
) -> list[PreviewSegment]:
    """按 Phase 0 建议预算生成确定性的预览抽段。

    - ≤720p：2×2s（≤4s）；1080p：3×1s（≤3s）；4K：2×1s（≤2s）。
    - 短视频（时长短于单段长度）整段取 1 段；时长短于总预算但长于单段时取 2 段。
    - 超短视频（任意正时长）取 1 段完整时长；非法时长（<=0/NaN/Inf/非数值）返回 []。
    """
    try:
        duration = float(duration_seconds)
    except (TypeError, ValueError):
        return []
    if not math.isfinite(duration) or duration <= 0:
        return []

    tier = _resolution_tier(width, height)
    count, seg_len = _SEGMENT_PLANS[tier]
    budget = count * seg_len

    if duration <= seg_len:
        return [PreviewSegment(start_seconds=0.0, duration_seconds=duration)]

    if duration <= budget:
        if count < 2:
            return [PreviewSegment(start_seconds=0.0, duration_seconds=min(duration, seg_len))]
        length = min(seg_len, duration / 2.0)
        if length <= 0:
            return [PreviewSegment(start_seconds=0.0, duration_seconds=duration)]
        return [
            _place_segment(anchor, duration, length)
            for anchor in _TWO_SEGMENT_ANCHORS
        ]

    anchors = _THREE_SEGMENT_ANCHORS if count == 3 else _TWO_SEGMENT_ANCHORS
    return [
        _place_segment(anchor, duration, seg_len)
        for anchor in anchors
    ]


# ---------------------------------------------------------------------------
# 指标能力探测
# ---------------------------------------------------------------------------


def clear_metrics_support_cache() -> None:
    with _METRICS_SUPPORT_LOCK:
        _METRICS_SUPPORT_CACHE.clear()


def detect_video_metrics_support(tools: ToolSet) -> dict[str, bool]:
    """探测当前 ffmpeg 是否提供 libvmaf / ssim 滤镜；任何失败都返回 False，不抛异常。"""
    key = tools.ffmpeg or ""
    with _METRICS_SUPPORT_LOCK:
        cached = _METRICS_SUPPORT_CACHE.get(key)
        if cached is not None:
            return dict(cached)

    support = {"vmaf": False, "ssim": False}
    ffmpeg = tools.ffmpeg
    if ffmpeg:
        try:
            result = run_tool([ffmpeg, "-hide_banner", "-filters"], 20)
            if result.returncode == 0:
                found: set[str] = set()
                for line in (result.stdout or "").splitlines():
                    if "->" not in line:
                        continue
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] in (VMAF_FILTER, SSIM_FILTER):
                        found.add(parts[1])
                support = {
                    "vmaf": VMAF_FILTER in found,
                    "ssim": SSIM_FILTER in found,
                }
        except Exception:
            support = {"vmaf": False, "ssim": False}

    with _METRICS_SUPPORT_LOCK:
        _METRICS_SUPPORT_CACHE[key] = dict(support)
    return dict(support)


# ---------------------------------------------------------------------------
# VMAF / SSIM 解析与滑动窗口
# ---------------------------------------------------------------------------


def _window_frame_count(fps: float, window_seconds: float, frame_count: int) -> int:
    if frame_count <= 0:
        return 1
    try:
        fps_value = float(fps)
    except (TypeError, ValueError):
        fps_value = 0.0
    try:
        window = float(window_seconds)
    except (TypeError, ValueError):
        window = DEFAULT_WINDOW_SECONDS
    if not math.isfinite(window) or window <= 0:
        window = DEFAULT_WINDOW_SECONDS
    if not math.isfinite(fps_value) or fps_value <= 0:
        # 帧率未知时无法切 1s 窗口：整段作为一个窗口（min_window == mean）。
        return max(1, frame_count)
    return max(1, min(frame_count, int(round(fps_value * window))))


def min_sliding_window(values: Sequence[float], window_frames: int) -> tuple[float, int]:
    """返回 (最低滑动窗口均值, 窗口起始帧下标)。空序列或非有限值抛 ValueError。"""
    vals: list[float] = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("滑窗分数包含非数值") from exc
        if not math.isfinite(number):
            raise ValueError("滑窗分数包含非有限值")
        vals.append(number)
    if not vals:
        raise ValueError("滑窗分数为空")
    try:
        width = int(window_frames)
    except (TypeError, ValueError):
        width = 1
    width = max(1, min(len(vals), width))
    window_sum = sum(vals[:width])
    best = window_sum / width
    best_start = 0
    for start in range(1, len(vals) - width + 1):
        window_sum += vals[start + width - 1] - vals[start - 1]
        mean = window_sum / width
        if mean < best:
            best = mean
            best_start = start
    return best, best_start


def _metrics_from_values(
    metric: str,
    values: Sequence[float],
    *,
    pooled_mean: float | None,
    harmonic_mean: float | None,
    fps: float,
    window_seconds: float,
) -> PreviewMetrics:
    vals = [float(v) for v in values]
    if not vals:
        raise ValueError(f"{metric.upper()} 缺少有效帧分数")
    for value in vals:
        if not math.isfinite(value):
            raise ValueError(f"{metric.upper()} 包含非有限帧分数")
    try:
        fps_value = float(fps)
    except (TypeError, ValueError):
        fps_value = 0.0
    if not math.isfinite(fps_value) or fps_value < 0:
        fps_value = 0.0
    try:
        window = float(window_seconds)
    except (TypeError, ValueError):
        window = DEFAULT_WINDOW_SECONDS
    if not math.isfinite(window) or window <= 0:
        window = DEFAULT_WINDOW_SECONDS
    frame_min = min(vals)
    frame_max = max(vals)
    # 逐帧分数是权威数据：pooled mean/harmonic 必须落在帧分数范围内。部分
    # libvmaf/ffmpeg 组合会输出与逐帧数据矛盾的 pooled 值（例如帧分 97-100
    # 而 pooled mean ≈ 2），此时忽略异常的 pooled 值并回退到逐帧计算。
    tol = max(1e-3, 1e-6 * max(1.0, abs(frame_min), abs(frame_max)))

    def _pooled_consistent(value: float) -> bool:
        return frame_min - tol <= value <= frame_max + tol

    if (
        pooled_mean is not None
        and math.isfinite(pooled_mean)
        and _pooled_consistent(float(pooled_mean))
    ):
        mean_value = float(pooled_mean)
    else:
        mean_value = sum(vals) / len(vals)
    window_frames = _window_frame_count(fps_value, window, len(vals))
    min_window, min_start = min_sliding_window(vals, window_frames)
    harmonic = None
    if (
        harmonic_mean is not None
        and math.isfinite(harmonic_mean)
        and _pooled_consistent(float(harmonic_mean))
    ):
        harmonic = float(harmonic_mean)
    return PreviewMetrics(
        metric=metric,
        mean=mean_value,
        min_window=min_window,
        frames=len(vals),
        fps=fps_value,
        window_seconds=window,
        min_window_start_frame=min_start,
        min_frame=min(vals),
        max_frame=max(vals),
        harmonic_mean=harmonic,
        segment_count=1,
    )


def _extract_pooled_values(data: dict) -> tuple[float | None, float | None]:
    """从 pooled_metrics / aggregate_metrics 等不同版本字段中读取 VMAF 均值/调和均值。"""
    for container_key in (
        "pooled_metrics", "pooledMetrics", "aggregate_metrics", "aggregateMetrics",
    ):
        container = data.get(container_key)
        if not isinstance(container, dict):
            continue
        for key, entry in container.items():
            name = str(key).lower()
            if not (name == "vmaf" or name.startswith("vmaf_")):
                continue
            if not isinstance(entry, dict):
                continue
            mean_raw = entry.get("mean")
            if mean_raw is None:
                mean_raw = entry.get("average")
            if mean_raw is None:
                mean_raw = entry.get("avg")
            mean = None
            try:
                if mean_raw is not None:
                    candidate = float(mean_raw)
                    if math.isfinite(candidate):
                        mean = candidate
            except (TypeError, ValueError):
                mean = None
            harmonic = None
            harmonic_raw = entry.get("harmonic_mean")
            if harmonic_raw is not None:
                try:
                    candidate = float(harmonic_raw)
                    if math.isfinite(candidate):
                        harmonic = candidate
                except (TypeError, ValueError):
                    harmonic = None
            if mean is not None or harmonic is not None:
                return mean, harmonic
    return None, None


def parse_vmaf_json(
    payload: str | bytes | dict,
    fps: float = 0.0,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
) -> PreviewMetrics:
    """解析 libvmaf JSON。

    兼容 ``pooled_metrics`` / ``aggregate_metrics`` 字段差异、帧分数键为 ``vmaf`` 或
    ``vmaf_v0.6.1``、帧顺序未排序等情况。缺少 pooled 均值时按逐帧算术平均回退。
    注意：JSON 顶层的 ``fps`` 是 VMAF 处理速度，不是视频帧率，因此窗口按调用方传入的
    源视频帧率计算。
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            text = payload.decode("utf-8", "replace")
        except Exception as exc:  # pragma: no cover - decode with replace rarely fails
            raise ValueError(f"VMAF JSON 无法解码：{exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"VMAF JSON 无法解析：{exc}") from exc
    elif isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ValueError(f"VMAF JSON 无法解析：{exc}") from exc
    elif isinstance(payload, dict):
        data = payload
    else:
        raise ValueError("VMAF JSON 必须是字符串、字节或 dict")

    if not isinstance(data, dict):
        raise ValueError("VMAF JSON 顶层不是对象")
    if "frames" not in data and isinstance(data.get("result"), dict):
        data = data["result"]
    frames = data.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("VMAF JSON 缺少帧数据")

    indexed: list[tuple[float, int, dict]] = []
    for index, entry in enumerate(frames):
        if not isinstance(entry, dict):
            mismatch = True
            break
        frame_num = entry.get("frameNum")
        try:
            order = float(frame_num) if frame_num is not None else float(index)
        except (TypeError, ValueError):
            order = float(index)
        indexed.append((order, index, entry))
    else:
        mismatch = False
    if mismatch:
        raise ValueError("VMAF JSON frames 项必须是对象")
    indexed.sort(key=lambda item: (item[0], item[1]))

    scores: list[float] = []
    for _order, _index, entry in indexed:
        metrics = entry.get("metrics")
        raw_value: Any = None
        if isinstance(metrics, dict):
            if "vmaf" in metrics:
                raw_value = metrics["vmaf"]
            else:
                for key, value in metrics.items():
                    if str(key).lower().startswith("vmaf"):
                        raw_value = value
                        break
        if raw_value is None:
            raw_value = entry.get("vmaf")
        if raw_value is None:
            raise ValueError("VMAF JSON 帧缺少 vmaf 分数")
        try:
            score = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError("VMAF JSON 帧分数不是数值") from exc
        if not math.isfinite(score):
            raise ValueError("VMAF JSON 包含非有限帧分数")
        scores.append(score)

    pooled_mean, harmonic_mean = _extract_pooled_values(data)
    return _metrics_from_values(
        METRIC_VMAF,
        scores,
        pooled_mean=pooled_mean,
        harmonic_mean=harmonic_mean,
        fps=fps,
        window_seconds=window_seconds,
    )


_SSIM_FRAME_RE = re.compile(r"\bn:\s*(\d+)\b.*?\bAll:\s*([0-9]+(?:\.[0-9]+)?)")
_SSIM_SUMMARY_RE = re.compile(r"SSIM\b[^\n]*?\bAll:\s*([0-9]+(?:\.[0-9]+)?)")


def parse_ssim_stats(
    text: str | bytes,
    fps: float = 0.0,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
) -> PreviewMetrics:
    """解析 ffmpeg ssim 逐帧统计（``n:1 Y:... All:0.99``）或摘要行。

    逐帧统计用于计算 1s 滑动窗口最低均值；仅当缺少逐帧统计时回退到摘要行
    （此时 frames=0，窗口无法细分，min_window 等于均值）。
    """
    if isinstance(text, (bytes, bytearray)):
        content = text.decode("utf-8", "replace")
    elif isinstance(text, str):
        content = text
    else:
        raise ValueError("SSIM 统计必须是字符串或字节")
    if not content.strip():
        raise ValueError("SSIM 统计为空")

    by_frame: dict[int, float] = {}
    for line in content.splitlines():
        match = _SSIM_FRAME_RE.search(line)
        if not match:
            continue
        frame_no = int(match.group(1))
        value = float(match.group(2))
        by_frame.setdefault(frame_no, value)

    if by_frame:
        values = [by_frame[key] for key in sorted(by_frame)]
        return _metrics_from_values(
            METRIC_SSIM,
            values,
            pooled_mean=None,
            harmonic_mean=None,
            fps=fps,
            window_seconds=window_seconds,
        )

    summary = _SSIM_SUMMARY_RE.search(content)
    if summary:
        value = float(summary.group(1))
        if not math.isfinite(value):
            raise ValueError("SSIM 摘要包含非有限值")
        try:
            fps_value = float(fps)
        except (TypeError, ValueError):
            fps_value = 0.0
        if not math.isfinite(fps_value) or fps_value < 0:
            fps_value = 0.0
        try:
            window = float(window_seconds)
        except (TypeError, ValueError):
            window = DEFAULT_WINDOW_SECONDS
        if not math.isfinite(window) or window <= 0:
            window = DEFAULT_WINDOW_SECONDS
        return PreviewMetrics(
            metric=METRIC_SSIM,
            mean=value,
            min_window=value,
            frames=0,
            fps=fps_value,
            window_seconds=window,
            min_frame=value,
            max_frame=value,
            segment_count=1,
        )
    raise ValueError("无法解析 SSIM 统计（缺少逐帧 All 字段或摘要行）")


def aggregate_metrics(
    parts: Sequence[PreviewMetrics],
    *,
    metric: str | None = None,
    fps: float = 0.0,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
) -> PreviewMetrics:
    """把多个抽段的指标合并为整段预览指标（按帧数加权均值，窗口最低取各段最小）。"""
    if not parts:
        raise ValueError("没有可合并的预览指标")
    total_frames = sum(int(part.frames) for part in parts)
    if total_frames <= 0:
        raise ValueError("预览指标帧数为 0")
    metric_name = metric or parts[0].metric
    weighted_mean = sum(part.mean * part.frames for part in parts) / total_frames
    min_window = min(part.min_window for part in parts)
    min_frames = [part.min_frame for part in parts if part.min_frame is not None]
    max_frames = [part.max_frame for part in parts if part.max_frame is not None]
    fps_value = float(fps) if fps and math.isfinite(float(fps)) and fps > 0 else parts[0].fps
    window_value = (
        float(window_seconds)
        if window_seconds and math.isfinite(float(window_seconds)) and window_seconds > 0
        else parts[0].window_seconds
    )
    return PreviewMetrics(
        metric=metric_name,
        mean=weighted_mean,
        min_window=min_window,
        frames=total_frames,
        fps=fps_value,
        window_seconds=window_value,
        min_window_start_frame=0,
        min_frame=min(min_frames) if min_frames else None,
        max_frame=max(max_frames) if max_frames else None,
        harmonic_mean=None,
        segment_count=len(parts),
    )


# ---------------------------------------------------------------------------
# ffmpeg 参数构造（与 engine 视频编码语义对齐，但不 import engine 避免循环）
# ---------------------------------------------------------------------------


def _normalize_backend(backend: str | None) -> str:
    raw = str(backend or BACKEND_X265).strip().lower()
    aliases = {
        "": BACKEND_X265,
        "software": BACKEND_X265,
        "libx265": BACKEND_X265,
    }
    raw = aliases.get(raw, raw)
    if raw not in SUPPORTED_BACKENDS:
        raise ValueError(f"不支持的视频编码后端：{backend!r}（可用：x265 / nvenc / videotoolbox）")
    return raw


def _default_native_mode(backend: str) -> str:
    if backend == BACKEND_X265:
        return MODE_CRF
    if backend == BACKEND_NVENC:
        return MODE_CQ
    if backend == BACKEND_VIDEOTOOLBOX:
        return MODE_QV
    raise ValueError(f"不支持的视频编码后端：{backend}")


def _resolve_native_mode(backend: str, mode: str | None) -> str:
    expected = _default_native_mode(backend)
    raw = str(mode or "").strip().lower()
    if raw in ("", "auto"):
        return expected
    if raw != expected:
        raise ValueError(f"后端 {backend} 需要原生模式 {expected!r}，收到 {mode!r}")
    return raw


def _validate_native_value(backend: str, value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("编码质量参数必须是整数")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError("编码质量参数必须是整数")
        number = int(value)
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        number = int(value.strip())
    else:
        raise ValueError("编码质量参数必须是整数")
    if backend == BACKEND_X265 and not (0 <= number <= 51):
        raise ValueError("x265 CRF 必须在 0–51 之间")
    if backend == BACKEND_NVENC and not (1 <= number <= 51):
        raise ValueError("NVENC cq 必须在 1–51 之间")
    if backend == BACKEND_VIDEOTOOLBOX and not (1 <= number <= 100):
        raise ValueError("VideoToolbox q:v 必须在 1–100 之间")
    return number


def _resolve_preset_for_args(value: str | None, default: str = "medium") -> str:
    raw = str(value or "").strip().lower()
    if raw in ("", "auto"):
        return default
    if raw not in X265_PRESETS:
        raise ValueError(
            "视频编码速度必须是 veryslow 到 ultrafast 之间的 x265 preset（或 auto 使用预设默认）"
        )
    return raw


def _video_stream(probe_or_video: VideoProbe | VideoStreamInfo) -> VideoStreamInfo:
    if isinstance(probe_or_video, VideoProbe):
        video = probe_or_video.primary_video
        if video is None:
            raise ValueError("视频没有视频流")
        return video
    if isinstance(probe_or_video, VideoStreamInfo):
        return probe_or_video
    primary = getattr(probe_or_video, "primary_video", None)
    if isinstance(primary, VideoStreamInfo):
        return primary
    if hasattr(probe_or_video, "width") and hasattr(probe_or_video, "height"):
        return probe_or_video  # type: ignore[return-value]
    raise TypeError("需要 VideoProbe 或 VideoStreamInfo")


def _is_full_range_video(video: VideoStreamInfo) -> bool:
    """源视频是否为 full range（显式 pc，或 yuvj* 像素格式但缺少 range 标记）。

    yuvj420p / yuvj422p 等 JPEG range 像素格式本身即 full range；部分容器会省略
    color_range 元数据，此时仍需按 full range 处理，否则 FFmpeg 会把它压到
    limited range 后仍标为 full，播放时出现整体色阶/对比度偏移。
    """
    color_range = str(getattr(video, "color_range", "") or "").strip().lower()
    if color_range == "pc":
        return True
    pixel_format = str(getattr(video, "pixel_format", "") or "").strip().lower()
    return color_range in ("", "unknown") and pixel_format.startswith("yuvj")


def _range_filter_args(video: VideoStreamInfo) -> list[str]:
    """full-range 源在编码/抽段时显式保持 full range，避免隐式转 limited。

    FFmpeg 对 yuvj420p 输入自动选择 yuv420p 输出编码器时会做 full→limited
    转换，随后 -color_range pc 仍把结果标成 full range，导致解码色阶偏移。
    显式 scale=in_range=full:out_range=full 保持像素范围与元数据一致。
    """
    if not _is_full_range_video(video):
        return []
    return ["-vf", "scale=in_range=full:out_range=full"]


def _color_args(video: VideoStreamInfo) -> list[str]:
    args: list[str] = []
    for flag, value in (
        ("-color_primaries", video.color_primaries),
        ("-color_trc", video.color_transfer),
        ("-colorspace", video.color_space),
        ("-color_range", video.color_range),
    ):
        text = str(value or "").strip()
        if text and text.lower() != "unknown":
            args += [flag, text]
    if _is_full_range_video(video) and not any(
        arg == "-color_range" for arg in args
    ):
        args += ["-color_range", "pc"]
    return args


def _stream_name_metadata_args(probe_or_video: VideoProbe | VideoStreamInfo) -> list[str]:
    """与 engine 一致的轨道 name -> title 映射（MP4 muxer 写 track name atom）。"""
    streams: list[Any] = []
    for attr in ("video_streams", "audio_streams", "subtitle_streams"):
        values = getattr(probe_or_video, attr, None)
        if isinstance(values, list):
            streams.extend(values)
    args: list[str] = []
    for stream in streams:
        tags = {
            str(key).casefold(): str(value)
            for key, value in (getattr(stream, "tags", None) or {}).items()
            if str(value).strip()
        }
        if "title" in tags or any(key.startswith(("name-", "title-")) for key in tags):
            continue
        name = tags.get("name")
        if name:
            args += [f"-metadata:s:{stream.index}", f"title={name}"]
    return args


def build_reference_extract_args(
    tools: ToolSet,
    source: str,
    output: str,
    segment: PreviewSegment,
    probe: VideoProbe | VideoStreamInfo,
    *,
    hwaccel: str | None = None,
) -> list[str]:
    """构造帧精确抽段命令（解码后无损 FFV1 重编码，禁止 ``-c copy``）。"""
    video = _video_stream(probe)
    hdr = video.is_hdr
    pixel_format = str(video.pixel_format or "").strip()
    if not pixel_format or pixel_format.lower() == "unknown":
        pixel_format = "yuv420p10le" if (hdr or (video.bit_depth or 0) > 8) else "yuv420p"
    args = [
        tools.ffmpeg or "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-nostdin", "-y",
    ]
    if hwaccel:
        args += ["-hwaccel", str(hwaccel)]
    # 输入侧 -ss 在转码时默认 accurate_seek：从关键帧解码并丢弃到精确时间点。
    args += [
        "-ss", f"{segment.start_seconds:.6f}",
        "-noautorotate",
        "-i", source,
        "-t", f"{segment.duration_seconds:.6f}",
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-map_metadata", "-1", "-map_chapters", "-1",
    ]
    args += _range_filter_args(video)
    args += [
        "-c:v", "ffv1", "-level", "3", "-g", "1",
        "-pix_fmt", pixel_format,
        "-fps_mode", "passthrough",
    ]
    args += _color_args(video)
    args += ["-f", "matroska", output]
    return args


def build_preview_encode_args(
    tools: ToolSet,
    source: str,
    output: str,
    probe: VideoProbe | VideoStreamInfo,
    *,
    backend: str = BACKEND_X265,
    mode: str | None = None,
    value: int = 24,
    x265_preset: str | None = None,
    nvenc_tune: str | None = None,
    hwaccel: str | None = None,
) -> list[str]:
    """构造仅编码视频流的预览编码命令（与 engine 最终编码语义一致）。"""
    normalized_backend = _normalize_backend(backend)
    native_mode = _resolve_native_mode(normalized_backend, mode)
    native_value = _validate_native_value(normalized_backend, value)
    video = _video_stream(probe)
    hdr = video.is_hdr
    pix_fmt = "yuv420p10le" if (hdr or (video.bit_depth or 0) > 8) else "yuv420p"

    args = [
        tools.ffmpeg or "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-nostdin", "-y",
    ]
    if hwaccel:
        args += ["-hwaccel", str(hwaccel)]
    args += [
        "-noautorotate",
        "-i", source,
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
        "-map_metadata", "0", "-map_chapters", "0",
    ]
    args += _stream_name_metadata_args(probe)
    args += _range_filter_args(video)

    if normalized_backend == BACKEND_X265:
        preset = _resolve_preset_for_args(x265_preset, default="medium")
        args += [
            "-c:v", "libx265", "-preset", preset,
            "-crf", str(native_value), "-pix_fmt", pix_fmt,
        ]
    elif normalized_backend == BACKEND_NVENC:
        if native_mode != MODE_CQ:
            raise ValueError("NVENC 预览编码必须使用 cq 模式")
        args += [
            "-c:v", "hevc_nvenc", "-profile:v", "main", "-preset", "p7",
            "-tune", str(nvenc_tune or "uhq"), "-rc", "vbr",
            "-cq", str(native_value), "-b:v", "0", "-pix_fmt", "yuv420p",
        ]
    else:
        if native_mode != MODE_QV:
            raise ValueError("VideoToolbox 预览编码必须使用 q:v 模式")
        args += [
            "-c:v", "hevc_videotoolbox", "-profile:v", "main",
            "-q:v", str(native_value), "-b:v", "0",
            "-allow_sw", "0", "-realtime", "0", "-prio_speed", "0",
            "-pix_fmt", "yuv420p",
        ]

    args += [
        "-tag:v", "hvc1", "-movflags", "+faststart",
        "-fps_mode", "passthrough",
    ]
    args += _color_args(video)
    if normalized_backend == BACKEND_X265:
        args += [
            "-x265-params",
            "hdr10=1:repeat-headers=1:log-level=error" if hdr else "log-level=error",
        ]
    args += ["-f", "mp4", output]
    return args


def build_metric_filter_graph(
    metric: str,
    *,
    log_path: str = "metrics.log",
    n_threads: int = VMAF_N_THREADS,
) -> str:
    """构造带时间戳归一化的 VMAF/SSIM filter_complex 图。

    参考片段（Matroska，常见 timebase 1/1000）与预览文件（MP4，常见 timebase
    1/12800 等）时间基不同：直接用 ``setpts=N/FRAME_RATE/TB`` 时浮点除法取整会
    让个别帧的 PTS 相差 1ms 左右（如 35/25/0.001 => 1399），导致 framesync 错帧、
    VMAF/SSIM 出现虚假低分。这里先把两侧时间基统一为 ``AVTB`` 再以帧序号
    ``setpts=N`` 设置 PTS，两个输入的第 n 帧 PTS 完全一致，与容器/帧率无关。
    """
    name = str(metric or "").strip().lower()
    if name not in SUPPORTED_METRICS:
        raise ValueError(f"不支持的视频质量指标：{metric!r}")
    log_text = str(log_path or "").strip()
    if not log_text:
        raise ValueError("指标日志路径不能为空")
    normalized = (
        "[0:v]settb=AVTB,setpts=N[a];[1:v]settb=AVTB,setpts=N[b];"
    )
    if name == METRIC_VMAF:
        options = ["log_fmt=json", f"log_path={log_text}"]
        threads = int(n_threads) if n_threads is not None else 0
        if threads > 0:
            options.append(f"n_threads={threads}")
        return normalized + "[a][b]libvmaf=" + ":".join(options)
    return normalized + "[a][b]ssim=stats_file=" + log_text


def build_metric_command(
    tools: ToolSet,
    reference_path: str,
    candidate_path: str,
    metric: str,
    *,
    log_path: str = "metrics.log",
    n_threads: int = VMAF_N_THREADS,
) -> list[str]:
    """构造 VMAF/SSIM 比较命令；``log_path`` 相对路径由调用方 cwd 解析。"""
    name = str(metric or "").strip().lower()
    if name not in SUPPORTED_METRICS:
        raise ValueError(f"不支持的视频质量指标：{metric!r}")
    graph = build_metric_filter_graph(name, log_path=log_path, n_threads=n_threads)
    loglevel = "error" if name == METRIC_VMAF else "info"
    # libvmaf / ssim 滤镜约定：第一个输入是待评估的失真视频，第二个输入是参考视频。
    # 反过来会把参考视频当作失真侧，VMAF 的运动/失真特征不对称，分数被抬高。
    return [
        tools.ffmpeg or "ffmpeg", "-hide_banner", "-loglevel", loglevel,
        "-nostdin", "-y",
        "-i", candidate_path,
        "-i", reference_path,
        "-filter_complex", graph,
        "-an", "-sn", "-dn",
        "-f", "null", "-",
    ]


# ---------------------------------------------------------------------------
# 工具执行与指标测量
# ---------------------------------------------------------------------------


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is None:
        return
    if cancel_check():
        raise VideoQualityCancelled("已取消")


def _run_tool_progress(
    cmd: list[str],
    timeout: float,
    *,
    cwd: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout_reason: str = "timeout",
) -> subprocess.CompletedProcess:
    if timeout <= 0:
        raise VideoQualityEvaluationError("视频预览工具超出时间预算", reason=timeout_reason)
    try:
        return run_tool_progress(cmd, timeout, cancel_check=cancel_check, cwd=cwd)
    except ToolCancelled as exc:
        raise VideoQualityCancelled("已取消") from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoQualityEvaluationError(
            f"视频预览工具执行超时（超过 {timeout:g} 秒）",
            reason=timeout_reason,
        ) from exc
    except OSError as exc:
        raise VideoQualityEvaluationError(
            f"无法运行外部工具：{exc}", reason="tool_failed"
        ) from exc


def count_video_frames(
    tools: ToolSet,
    path: str,
    *,
    timeout: float = 30.0,
    cancel_check: Callable[[], bool] | None = None,
) -> int:
    """统计视频流实际解码帧数（ffprobe -count_frames），用于源/预览帧数一致性校验。"""
    if not tools.ffprobe:
        raise VideoQualityEvaluationError("缺少 ffprobe，无法统计视频帧数", reason="missing_tools")
    cmd = [
        tools.ffprobe, "-v", "error", "-select_streams", "v:0",
        "-count_frames", "-show_entries", "stream=nb_read_frames",
        "-of", "csv=p=0", path,
    ]
    result = _run_tool_progress(
        cmd, timeout, cancel_check=cancel_check, timeout_reason="timeout"
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-400:]
        raise VideoQualityEvaluationError(
            f"无法统计视频帧数：{detail or f'ffprobe 退出码 {result.returncode}'}",
            reason="frame_count_failed",
        )
    text = (result.stdout or "").strip()
    raw = text.splitlines()[0].strip().split(",")[0].strip() if text else ""
    if not raw.isdigit():
        raise VideoQualityEvaluationError(
            f"无法解析视频帧数：{text[:120]!r}", reason="frame_count_failed"
        )
    return int(raw)


def measure_preview_metrics(
    tools: ToolSet,
    reference_path: str,
    candidate_path: str,
    metric: str,
    *,
    work_dir: str,
    fps: float = 0.0,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    timeout: float = 120.0,
    cancel_check: Callable[[], bool] | None = None,
    log_name: str | None = None,
    n_threads: int = VMAF_N_THREADS,
) -> PreviewMetrics:
    """运行 VMAF/SSIM 比较并解析指标；临时日志在 ``work_dir`` 内创建并清理。"""
    name = str(metric or "").strip().lower()
    if name not in SUPPORTED_METRICS:
        raise ValueError(f"不支持的视频质量指标：{metric!r}")
    if not tools.ffmpeg:
        raise VideoQualityEvaluationError("缺少 ffmpeg，无法计算视频质量指标", reason="missing_tools")

    # ffmpeg runs with ``cwd=work_dir``; callers may pass relative paths, so
    # resolve all paths against the caller's cwd before changing directory.
    reference_path = os.path.abspath(reference_path)
    candidate_path = os.path.abspath(candidate_path)
    work_dir = os.path.abspath(work_dir)

    token = uuid.uuid4().hex
    if log_name is None:
        log_name = f"{name}-{token}.json" if name == METRIC_VMAF else f"{name}-{token}.log"
    log_file = os.path.join(work_dir, log_name)
    try:
        if os.path.exists(log_file):
            os.unlink(log_file)
    except OSError:
        pass

    cmd = build_metric_command(
        tools, reference_path, candidate_path, name,
        log_path=log_name, n_threads=n_threads,
    )
    try:
        result = _run_tool_progress(
            cmd, timeout, cwd=work_dir, cancel_check=cancel_check,
            timeout_reason="timeout",
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-500:]
            raise VideoQualityEvaluationError(
                f"{name.upper()} 指标计算失败：{detail or f'ffmpeg 退出码 {result.returncode}'}",
                reason="metrics_failed",
            )
        if name == METRIC_VMAF:
            if not os.path.isfile(log_file):
                raise VideoQualityEvaluationError(
                    "VMAF 指标计算未生成 JSON 日志", reason="metrics_failed"
                )
            try:
                with open(log_file, encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError as exc:
                raise VideoQualityEvaluationError(
                    f"无法读取 VMAF JSON 日志：{exc}", reason="metrics_failed"
                ) from exc
            try:
                return parse_vmaf_json(text, fps=fps, window_seconds=window_seconds)
            except ValueError as exc:
                raise VideoQualityEvaluationError(
                    f"VMAF JSON 解析失败：{exc}", reason="metrics_failed"
                ) from exc

        stats_text = ""
        if os.path.isfile(log_file):
            try:
                with open(log_file, encoding="utf-8", errors="replace") as handle:
                    stats_text = handle.read()
            except OSError as exc:
                raise VideoQualityEvaluationError(
                    f"无法读取 SSIM 统计日志：{exc}", reason="metrics_failed"
                ) from exc
        if not stats_text.strip() or "All:" not in stats_text:
            stats_text = (stats_text + "\n" + (result.stderr or "")).strip()
        try:
            return parse_ssim_stats(stats_text, fps=fps, window_seconds=window_seconds)
        except ValueError as exc:
            raise VideoQualityEvaluationError(
                f"SSIM 统计解析失败：{exc}", reason="metrics_failed"
            ) from exc
    finally:
        try:
            if os.path.exists(log_file):
                os.unlink(log_file)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 体积估算
# ---------------------------------------------------------------------------


def estimate_output(
    probe: VideoProbe,
    source_size_bytes: int,
    video_bitrate_bps: int,
    *,
    container_overhead_ratio: float = CONTAINER_OVERHEAD_RATIO,
) -> OutputSizeEstimate:
    """按预览视频码率估算最终输出体积与节省率。

    视频码率仅来自预览视频流实际字节/时长；音频/字幕透传按源流码率单独估计；
    容器开销按 ``container_overhead_ratio`` 加在视频+透传之上。
    """
    video = probe.primary_video
    if video is None:
        raise ValueError("视频没有视频流")
    try:
        bitrate = float(video_bitrate_bps)
    except (TypeError, ValueError) as exc:
        raise ValueError("预估视频码率必须为正数") from exc
    if not math.isfinite(bitrate) or bitrate <= 0:
        raise ValueError("预估视频码率必须为正数")

    duration = 0.0
    for candidate in (video.duration_seconds, probe.duration_seconds):
        try:
            value = float(candidate) if candidate is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0:
            duration = value
            break
    if duration <= 0:
        raise ValueError("无法确定视频时长，无法估算输出体积")

    video_bytes = int(round(bitrate * duration / 8.0))

    passthrough_bps = 0
    unknown_stream_bitrate = False
    has_passthrough_streams = False
    for stream in (*probe.audio_streams, *probe.subtitle_streams):
        has_passthrough_streams = True
        raw_rate = getattr(stream, "bit_rate", None)
        try:
            rate = float(raw_rate) if raw_rate is not None else 0.0
        except (TypeError, ValueError):
            rate = 0.0
        if math.isfinite(rate) and rate > 0:
            passthrough_bps += int(rate)
        else:
            unknown_stream_bitrate = True

    source_video_bps = video.bit_rate or video.packet_bit_rate or 0
    if (
        has_passthrough_streams
        and unknown_stream_bitrate
        and source_video_bps > 0
        and probe.total_bit_rate
        and probe.total_bit_rate > source_video_bps
    ):
        residual = int(probe.total_bit_rate - source_video_bps)
        if residual > passthrough_bps:
            passthrough_bps = residual

    passthrough_bytes = int(round(passthrough_bps * duration / 8.0))
    try:
        overhead_ratio = float(container_overhead_ratio)
    except (TypeError, ValueError):
        overhead_ratio = CONTAINER_OVERHEAD_RATIO
    if not math.isfinite(overhead_ratio) or overhead_ratio < 0:
        overhead_ratio = CONTAINER_OVERHEAD_RATIO
    overhead_bytes = int(round((video_bytes + passthrough_bytes) * overhead_ratio))
    predicted_output = video_bytes + passthrough_bytes + overhead_bytes
    source_size = int(source_size_bytes or 0)
    saving_ratio = (
        (source_size - predicted_output) / float(source_size)
        if source_size > 0 else None
    )
    return OutputSizeEstimate(
        video_bitrate_bps=int(round(bitrate)),
        predicted_video_bytes=video_bytes,
        predicted_passthrough_bytes=passthrough_bytes,
        predicted_container_overhead_bytes=overhead_bytes,
        predicted_output_bytes=predicted_output,
        predicted_saving_ratio=saving_ratio,
        source_size_bytes=source_size,
        source_duration_seconds=duration,
        container_overhead_ratio=overhead_ratio,
        is_estimate=True,
        note=ESTIMATE_NOTE,
    )


# ---------------------------------------------------------------------------
# 目标参数选择
# ---------------------------------------------------------------------------


def _source_duration(probe: VideoProbe) -> float:
    """返回用于抽段/体积外推的源时长，优先视频流时长而非容器时长。

    容器时长可能被尾部更长的音频/字幕流拉长（例如 1 秒视频 + 10 秒音频），
    以容器时长规划抽段会落到视频结束之后，抽不出有效帧。
    """
    video = probe.primary_video
    candidates = [
        getattr(video, "duration_seconds", None) if video is not None else None,
        probe.duration_seconds,
    ]
    for candidate in candidates:
        try:
            value = float(candidate) if candidate is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0:
            return value
    return 0.0


def _source_fps(probe: VideoProbe) -> float:
    video = probe.primary_video
    if video is None:
        return 0.0
    for candidate in (video.average_frame_rate, video.real_frame_rate):
        try:
            value = float(candidate) if candidate is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if math.isfinite(value) and value > 0:
            return value
    return 0.0


def _resolve_crf_range(target_mode: str, crf_range: tuple[int, int] | None) -> tuple[int, int]:
    if crf_range is not None:
        if not isinstance(crf_range, (tuple, list)) or len(crf_range) != 2:
            raise ValueError("crf_range 必须是 (最低 CRF, 最高 CRF) 二元组")
        lo, hi = crf_range
        if isinstance(lo, bool) or isinstance(hi, bool):
            raise ValueError("crf_range 必须是整数")
        try:
            low = int(lo)
            high = int(hi)
        except (TypeError, ValueError) as exc:
            raise ValueError("crf_range 必须是整数") from exc
        if low != lo or high != hi:
            raise ValueError("crf_range 必须是整数")
        if not (0 <= low <= high <= 51):
            raise ValueError("crf_range 必须满足 0 <= 最低 CRF <= 最高 CRF <= 51")
        return low, high
    profile = TARGET_PROFILES.get(str(target_mode or "").strip().lower())
    if profile is None:
        raise ValueError(f"未知目标模式 {target_mode!r}，需要显式提供 crf_range")
    low, high = profile["crf_range"]
    return int(low), int(high)


def _resolve_thresholds(
    target_mode: str,
    metric: str,
    mean_threshold: float | None,
    min_window_threshold: float | None,
) -> tuple[float, float]:
    if metric not in SUPPORTED_METRICS:
        raise ValueError(f"不支持的视频质量指标：{metric!r}")
    profile = TARGET_PROFILES.get(str(target_mode or "").strip().lower())
    base_mean: float | None = None
    base_min: float | None = None
    if profile is not None:
        base_mean, base_min = profile[metric]

    def pick(value: float | None, fallback: float | None, label: str) -> float:
        raw = value if value is not None else fallback
        if raw is None:
            raise ValueError(f"未知目标模式 {target_mode!r}，需要显式提供 {label}")
        if isinstance(raw, bool):
            raise ValueError(f"{label} 必须是数值")
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} 必须是数值") from exc
        if not math.isfinite(number):
            raise ValueError(f"{label} 必须是有限数值")
        return number

    mean_value = pick(mean_threshold, base_mean, "mean_threshold")
    min_value = pick(min_window_threshold, base_min, "min_window_threshold")
    return mean_value, min_value


def _validate_ratio(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必须是数值")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数值") from exc
    if not math.isfinite(number) or number < 0 or number > 1:
        raise ValueError(f"{label} 必须在 0–1 之间")
    return number


def _build_candidate_spec(canonical_crf: int, backend: str) -> CandidateSpec:
    if backend == BACKEND_X265:
        return CandidateSpec(
            canonical_crf=canonical_crf, backend=backend,
            mode=MODE_CRF, value=canonical_crf,
        )
    params = hardware.hardware_quality_params(backend, canonical_crf)
    return CandidateSpec(
        canonical_crf=canonical_crf,
        backend=backend,
        mode=str(params["mode"]),
        value=int(params["value"]),
        mapping_version=str(params.get("mapping_version") or ""),
        tier=str(params.get("tier") or ""),
    )


def _normalize_metric_name(value: Any) -> str:
    name = str(value or "").strip().lower()
    if name in ("", "auto"):
        return ""
    if name not in SUPPORTED_METRICS:
        raise ValueError(f"metric 只能是 auto / vmaf / ssim，收到 {value!r}")
    return name


def _metrics_monotonic(
    candidates: Sequence[CandidateEvaluation],
    metric: str,
    *,
    secondary: bool = False,
) -> bool:
    tolerance = (
        MONOTONICITY_TOLERANCE_VMAF
        if metric == METRIC_VMAF else MONOTONICITY_TOLERANCE_SSIM
    )
    attribute = "secondary_metrics" if secondary else "metrics"
    measured = [
        candidate for candidate in candidates
        if getattr(candidate, attribute) is not None
    ]
    measured.sort(key=lambda item: item.canonical_crf)
    previous: CandidateEvaluation | None = None
    for candidate in measured:
        current = getattr(candidate, attribute)
        assert current is not None
        if previous is not None:
            before = getattr(previous, attribute)
            if (
                current.mean > before.mean + tolerance
                or current.min_window > before.min_window + tolerance
            ):
                return False
        previous = candidate
    return True


def _set_fallback(
    decision: VideoTargetDecision,
    reason_code: str,
    message: str,
    *,
    cancelled: bool = False,
) -> None:
    decision.fallback = True
    decision.fallback_reason = reason_code
    decision.failed_reason = message
    decision.cancelled = cancelled
    decision.mode = ""
    decision.value = None
    decision.canonical_crf = None
    decision.metrics = None
    decision.secondary_metrics = None
    decision.reason = message


def _validate_budget(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} 必须是正数")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是正数") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} 必须是正数")
    return number


def _normalize_measured_metrics(
    metrics: PreviewMetrics,
    metric: str,
    reference_frames: int,
) -> PreviewMetrics:
    """校验实测指标帧数并兼容 SSIM 摘要行路径。

    ``parse_ssim_stats`` 在只有摘要行（无逐帧 ``n:`` 行）时返回 ``frames=0``，
    此时无法细分滑动窗口（``min_window == mean``），但比较确实覆盖了参考片段
    的全部帧；用参考帧数补齐后继续参与阈值判断与多段加权合并。
    """
    if not isinstance(metrics, PreviewMetrics):
        raise VideoQualityEvaluationError(
            "指标测量返回了无效结果", reason="invalid_preview_result",
        )
    if metrics.frames == 0 and metric == METRIC_SSIM and int(reference_frames) > 0:
        return replace(metrics, frames=int(reference_frames))
    if metrics.frames <= 0:
        raise VideoQualityEvaluationError(
            f"{metric.upper()} 指标帧数为 0", reason="metrics_failed",
        )
    if metrics.frames != reference_frames:
        raise VideoQualityEvaluationError(
            f"{metric.upper()} 比较帧数不一致（参考 {reference_frames}，"
            f"指标 {metrics.frames}）",
            reason="metrics_failed",
        )
    return metrics


def select_video_target(
    tools: ToolSet,
    source_path: str,
    probe: VideoProbe,
    *,
    target_mode: str = "lossless",
    backend: str = BACKEND_X265,
    x265_preset: str | None = None,
    nvenc_tune: str | None = None,
    hwaccel: str | None = None,
    metric: str | None = None,
    crf_range: tuple[int, int] | None = None,
    mean_threshold: float | None = None,
    min_window_threshold: float | None = None,
    min_saving_ratio: float = DEFAULT_MIN_SAVING_RATIO,
    cancel_check: Callable[[], bool] | None = None,
    allow_fallback: bool = True,
    evaluator: Callable[[CandidateSpec], PreviewEvaluation] | None = None,
    per_candidate_timeout: float | None = None,
    total_budget: float | None = None,
    source_size_bytes: int | None = None,
) -> VideoTargetDecision:
    """选择满足源质量阈值的最高 CRF/最低质量参数，并估算输出体积与节省率。

    参数：
    - ``target_mode``：``lossless`` / ``general`` 内置阈值与候选范围；其它模式需显式
      提供 ``mean_threshold``、``min_window_threshold`` 与 ``crf_range``。
    - ``backend``：``x265``（crf）或 ``nvenc``（cq）/``videotoolbox``（q:v）；硬件后端
      通过 ``hardware.hardware_quality_params`` 映射候选并用对应后端真实预览编码。
    - ``metric``：``None``/``"auto"`` 自动优先 VMAF 再回退 SSIM；也可显式指定。
    - ``evaluator``：可注入 fake 评估器（只接收 :class:`CandidateSpec`，返回
      :class:`PreviewEvaluation`），绕过真实 ffmpeg 预览用于纯搜索测试。
    - ``allow_fallback``：预览失败/超时/取消/工具不支持/无候选通过阈值时，True 返回
      带 ``fallback=True`` 与 ``fallback_reason``/``failed_reason`` 的决策；False 抛出
      :class:`VideoQualitySelectionError`。

    不修改任何文件（除私有临时目录内文件并最终清理）、不写数据库、不改策略。
    """
    started = time.monotonic()
    normalized_backend = _normalize_backend(backend)
    try:
        source_path = os.path.abspath(os.fspath(source_path))
    except TypeError as exc:
        raise ValueError("source_path 必须是文件路径") from exc
    target_key = str(target_mode or "").strip().lower()
    if target_key not in TARGET_PROFILES and (
        crf_range is None or mean_threshold is None or min_window_threshold is None
    ):
        raise ValueError(
            f"未知目标模式 {target_mode!r}：需要显式提供 crf_range、mean_threshold 与 min_window_threshold"
        )
    resolved_range = _resolve_crf_range(target_mode, crf_range)
    min_saving = _validate_ratio(min_saving_ratio, "min_saving_ratio")
    requested_metric = _normalize_metric_name(metric)
    if mean_threshold is not None:
        try:
            mean_check = float(mean_threshold)
        except (TypeError, ValueError) as exc:
            raise ValueError("mean_threshold 必须是有限数值") from exc
        if not math.isfinite(mean_check):
            raise ValueError("mean_threshold 必须是有限数值")
    if min_window_threshold is not None:
        try:
            window_check = float(min_window_threshold)
        except (TypeError, ValueError) as exc:
            raise ValueError("min_window_threshold 必须是有限数值") from exc
        if not math.isfinite(window_check):
            raise ValueError("min_window_threshold 必须是有限数值")

    video = probe.primary_video
    duration = _source_duration(probe) if video is not None else 0.0
    segments = (
        plan_preview_segments(duration, video.width, video.height)
        if video is not None else []
    )
    tier = (
        _resolution_tier(video.width, video.height)
        if video is not None else "1080p"
    )
    if per_candidate_timeout is None:
        per_candidate_timeout = (
            PER_CANDIDATE_TIMEOUT_4K_SECONDS
            if tier == "4k" else PER_CANDIDATE_TIMEOUT_STANDARD_SECONDS
        )
    else:
        per_candidate_timeout = _validate_budget(per_candidate_timeout, "per_candidate_timeout")
    if total_budget is None:
        total_budget = (
            TOTAL_BUDGET_4K_SECONDS
            if tier == "4k" else TOTAL_BUDGET_STANDARD_SECONDS
        )
    else:
        total_budget = _validate_budget(total_budget, "total_budget")

    if target_key in TARGET_PROFILES:
        # 与 engine 一致：auto/空按预设取默认（lossless=medium，general=fast），显式值校验。
        resolved_preset = resolve_x265_preset(target_key, x265_preset)
    else:
        resolved_preset = _resolve_preset_for_args(x265_preset, default="medium")
    preset_for_args = resolved_preset if normalized_backend == BACKEND_X265 else None

    resolved_nvenc_tune: str | None = None
    if normalized_backend == BACKEND_NVENC:
        if nvenc_tune is not None:
            resolved_nvenc_tune = str(nvenc_tune)
        elif tools.ffmpeg:
            try:
                resolved_nvenc_tune = hardware.nvenc_tune(tools)
            except Exception:
                resolved_nvenc_tune = "uhq"
        else:
            resolved_nvenc_tune = "uhq"

    if source_size_bytes is not None:
        try:
            source_size = int(source_size_bytes)
        except (TypeError, ValueError) as exc:
            raise ValueError("source_size_bytes 必须是整数") from exc
        if source_size < 0:
            raise ValueError("source_size_bytes 不能为负数")
    else:
        source_size = int(probe.size_bytes or 0)
        if source_size <= 0:
            try:
                source_size = int(os.path.getsize(source_path))
            except OSError:
                source_size = 0

    decision = VideoTargetDecision(
        backend=normalized_backend,
        x265_preset=resolved_preset if normalized_backend == BACKEND_X265 else "",
        nvenc_tune=resolved_nvenc_tune,
        target_mode=target_key,
        segments=list(segments),
        source_size_bytes=source_size,
        source_duration_seconds=duration,
        min_saving_ratio=min_saving,
        estimate_note=ESTIMATE_NOTE,
    )

    used_metric: str | None = None
    thresholds: tuple[float, float] | None = None
    secondary_metric_name: str | None = None
    secondary_thresholds: tuple[float, float] | None = None

    def clear_secondary_metric() -> None:
        nonlocal secondary_metric_name, secondary_thresholds
        secondary_metric_name = None
        secondary_thresholds = None
        decision.secondary_metric = ""
        decision.secondary_mean_threshold = None
        decision.secondary_min_window_threshold = None
        decision.secondary_metrics = None

    def set_secondary_metric(metric_name: str, primary: str) -> None:
        """自动指标模式下追加第二指标门槛（VMAF 对高运动/细纹理/色带不敏感）。"""
        nonlocal secondary_metric_name, secondary_thresholds
        normalized = str(metric_name or "").strip().lower()
        clear_secondary_metric()
        if (
            normalized not in SUPPORTED_METRICS
            or normalized == primary
            or target_key not in TARGET_PROFILES
        ):
            return
        mean_t, min_t = _resolve_thresholds(target_key, normalized, None, None)
        secondary_metric_name = normalized
        secondary_thresholds = (mean_t, min_t)
        decision.secondary_metric = normalized
        decision.secondary_mean_threshold = mean_t
        decision.secondary_min_window_threshold = min_t

    def apply_metric(metric_name: str) -> None:
        nonlocal used_metric, thresholds
        normalized = str(metric_name or "").strip().lower()
        if normalized not in SUPPORTED_METRICS:
            raise VideoQualityEvaluationError(
                f"不支持的视频质量指标：{metric_name!r}", reason="invalid_metric"
            )
        if used_metric is not None:
            if used_metric != normalized:
                raise VideoQualityEvaluationError(
                    f"评估指标不一致：期望 {used_metric}，收到 {normalized}",
                    reason="invalid_metric",
                )
            return
        mean_t, min_t = _resolve_thresholds(
            target_key, normalized, mean_threshold, min_window_threshold,
        )
        used_metric = normalized
        thresholds = (mean_t, min_t)
        decision.used_metric = normalized
        decision.mean_threshold = mean_t
        decision.min_window_threshold = min_t

    def switch_metric(metric_name: str, reason_text: str) -> None:
        """在自动指标选择下切换指标并重置阈值（VMAF 运行期失败 -> SSIM）。"""
        nonlocal used_metric, thresholds
        normalized = str(metric_name or "").strip().lower()
        if normalized not in SUPPORTED_METRICS:
            raise VideoQualityEvaluationError(
                f"不支持的视频质量指标：{metric_name!r}", reason="invalid_metric"
            )
        mean_t, min_t = _resolve_thresholds(
            target_key, normalized, mean_threshold, min_window_threshold,
        )
        clear_secondary_metric()
        used_metric = normalized
        thresholds = (mean_t, min_t)
        decision.used_metric = normalized
        decision.mean_threshold = mean_t
        decision.min_window_threshold = min_t
        decision.metric_fallback = True
        decision.metric_fallback_reason = reason_text

    def fail(reason_code: str, message: str, *, cancelled: bool = False) -> VideoTargetDecision:
        _set_fallback(decision, reason_code, message, cancelled=cancelled)
        decision.elapsed_seconds = time.monotonic() - started
        if not allow_fallback:
            raise VideoQualitySelectionError(
                message, reason=reason_code, decision=decision,
            )
        return decision

    # 参数/输入合法性（不是可回退的预览失败）。
    if video is None:
        return fail("no_video_stream", "视频没有视频流，跳过源质量自适应预览")
    if duration <= 0 or not segments:
        return fail("invalid_duration", "无法确定有效的视频时长，跳过源质量自适应预览")

    injected = evaluator is not None
    selected_metric: str | None = None
    auto_metric = requested_metric == ""
    ssim_available = False
    work_dir: str | None = None
    ref_clips: list[tuple[PreviewSegment, str, int]] = []
    fps = _source_fps(probe)
    total_deadline = started + total_budget
    cache: dict[int, CandidateEvaluation] = {}
    best: CandidateEvaluation | None = None

    def timeout_for(candidate_deadline: float, total_limit: float, what: str) -> float:
        now = time.monotonic()
        if total_limit <= now:
            raise VideoQualityEvaluationError(
                f"{what}超出总时间预算（{total_budget:.0f} 秒）",
                reason="budget_exhausted",
            )
        if candidate_deadline <= now:
            raise VideoQualityEvaluationError(
                f"{what}超出单候选时间预算（{per_candidate_timeout:.0f} 秒）",
                reason="timeout",
            )
        return max(0.001, min(candidate_deadline, total_limit) - now)

    try:
        _check_cancel(cancel_check)
        if injected:
            if requested_metric:
                apply_metric(requested_metric)
        else:
            if not tools.ffmpeg or not tools.ffprobe:
                return fail(
                    "missing_tools",
                    "缺少 ffmpeg/ffprobe，无法进行视频质量预览与指标测量",
                )
            support = detect_video_metrics_support(tools)
            ssim_available = bool(support.get("ssim"))
            if requested_metric == METRIC_VMAF:
                if not support["vmaf"]:
                    return fail(
                        "metric_unavailable",
                        "请求使用 VMAF，但当前 ffmpeg 不支持 libvmaf 滤镜",
                    )
                selected_metric = METRIC_VMAF
            elif requested_metric == METRIC_SSIM:
                if not support["ssim"]:
                    return fail(
                        "metric_unavailable",
                        "请求使用 SSIM，但当前 ffmpeg 不支持 ssim 滤镜",
                    )
                selected_metric = METRIC_SSIM
            elif support["vmaf"]:
                selected_metric = METRIC_VMAF
            elif support["ssim"]:
                selected_metric = METRIC_SSIM
                decision.metric_fallback = True
                decision.metric_fallback_reason = "当前 ffmpeg 不支持 libvmaf，回退使用 SSIM 阈值"
            else:
                return fail(
                    "no_metric_support",
                    "当前 ffmpeg 同时不支持 libvmaf 与 ssim 滤镜，无法验证源视频质量；回退到默认策略",
                )
            assert selected_metric is not None
            apply_metric(selected_metric)
            if auto_metric and selected_metric == METRIC_VMAF and ssim_available:
                set_secondary_metric(METRIC_SSIM, selected_metric)

            work_dir = tempfile.mkdtemp(prefix="mediaslim-vq-")
            for index, segment in enumerate(segments):
                _check_cancel(cancel_check)
                remaining = timeout_for(total_deadline, total_deadline, "抽取参考片段")
                ref_path = os.path.join(work_dir, f"ref-{index}.mkv")
                extract_cmd = build_reference_extract_args(
                    tools, source_path, ref_path, segment, probe, hwaccel=hwaccel,
                )
                result = _run_tool_progress(
                    extract_cmd, remaining, cwd=work_dir,
                    cancel_check=cancel_check, timeout_reason="timeout",
                )
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or "").strip()[-500:]
                    raise VideoQualityEvaluationError(
                        "无法抽取预览参考片段：" + (detail or f"ffmpeg 退出码 {result.returncode}"),
                        reason="extract_failed",
                    )
                if not os.path.isfile(ref_path) or os.path.getsize(ref_path) <= 0:
                    # 段落在视频流实际结束之后时 ffmpeg 可能成功退出但无有效帧。
                    continue
                remaining = timeout_for(total_deadline, total_deadline, "统计参考片段帧数")
                try:
                    ref_frames = count_video_frames(
                        tools, ref_path, timeout=min(30.0, remaining),
                        cancel_check=cancel_check,
                    )
                except VideoQualityEvaluationError as exc:
                    if exc.reason == "frame_count_failed":
                        # 损坏/空 MKV（0 帧段）按无有效帧跳过该段，而非整段回退。
                        ref_frames = 0
                    else:
                        raise
                if ref_frames <= 0:
                    try:
                        os.unlink(ref_path)
                    except OSError:
                        pass
                    continue
                ref_clips.append((segment, ref_path, ref_frames))

            if not ref_clips:
                raise VideoQualityEvaluationError(
                    "抽取的参考片段没有有效视频帧", reason="zero_frames",
                )
            decision.segments = [segment for segment, _path, _frames in ref_clips]
            if fps <= 0:
                total_ref_frames = sum(frames for _seg, _path, frames in ref_clips)
                planned_seconds = sum(
                    segment.duration_seconds
                    for segment, _path, _frames in ref_clips
                )
                fps = total_ref_frames / planned_seconds if planned_seconds > 0 else 30.0
                if not math.isfinite(fps) or fps <= 0:
                    fps = 30.0

        def real_evaluate(
            spec: CandidateSpec,
            candidate_deadline: float,
            total_limit: float,
        ) -> PreviewEvaluation:
            assert work_dir is not None
            assert used_metric is not None
            metric_name = used_metric
            secondary_name = secondary_metric_name
            parts: list[PreviewMetrics] = []
            parts_secondary: list[PreviewMetrics] = []
            total_bytes = 0
            total_seconds = 0.0
            preview_paths: list[str] = []
            try:
                for index, (_segment, ref_path, ref_frames) in enumerate(ref_clips):
                    _check_cancel(cancel_check)
                    preview_path = os.path.join(
                        work_dir, f"preview-{spec.canonical_crf}-{index}.mp4"
                    )
                    preview_paths.append(preview_path)
                    encode_cmd = build_preview_encode_args(
                        tools, ref_path, preview_path, probe,
                        backend=spec.backend, mode=spec.mode, value=spec.value,
                        x265_preset=preset_for_args,
                        nvenc_tune=resolved_nvenc_tune,
                        hwaccel=hwaccel,
                    )
                    remaining = timeout_for(candidate_deadline, total_limit, "预览编码")
                    if spec.backend == BACKEND_X265:
                        result = _run_tool_progress(
                            encode_cmd, remaining, cwd=work_dir,
                            cancel_check=cancel_check, timeout_reason="timeout",
                        )
                    else:
                        with hardware.hardware_encode_lock():
                            result = _run_tool_progress(
                                encode_cmd, remaining, cwd=work_dir,
                                cancel_check=cancel_check, timeout_reason="timeout",
                            )
                    if (
                        result.returncode != 0
                        or not os.path.isfile(preview_path)
                        or os.path.getsize(preview_path) <= 0
                    ):
                        detail = (result.stderr or result.stdout or "").strip()[-500:]
                        raise VideoQualityEvaluationError(
                            "预览编码失败：" + (detail or f"ffmpeg 退出码 {result.returncode}"),
                            reason="preview_encode_failed",
                        )
                    preview_bytes = os.path.getsize(preview_path)
                    remaining = timeout_for(candidate_deadline, total_limit, "统计预览帧数")
                    preview_frames = count_video_frames(
                        tools, preview_path, timeout=min(30.0, remaining),
                        cancel_check=cancel_check,
                    )
                    if preview_frames <= 0:
                        raise VideoQualityEvaluationError(
                            "预览编码输出没有有效视频帧", reason="zero_frames",
                        )
                    if preview_frames != ref_frames:
                        raise VideoQualityEvaluationError(
                            f"源/预览视频帧数不一致（参考 {ref_frames}，预览 {preview_frames}）",
                            reason="frame_count_mismatch",
                        )
                    remaining = timeout_for(candidate_deadline, total_limit, "计算视频质量指标")
                    metrics = measure_preview_metrics(
                        tools, ref_path, preview_path, metric_name,
                        work_dir=work_dir, fps=fps,
                        window_seconds=DEFAULT_WINDOW_SECONDS,
                        timeout=remaining, cancel_check=cancel_check,
                    )
                    metrics = _normalize_measured_metrics(
                        metrics, metric_name, ref_frames,
                    )
                    parts.append(metrics)
                    if secondary_name:
                        try:
                            remaining = timeout_for(
                                candidate_deadline, total_limit, "计算第二视频质量指标",
                            )
                            secondary_raw = measure_preview_metrics(
                                tools, ref_path, preview_path, secondary_name,
                                work_dir=work_dir, fps=fps,
                                window_seconds=DEFAULT_WINDOW_SECONDS,
                                timeout=remaining, cancel_check=cancel_check,
                            )
                            secondary_metrics = _normalize_measured_metrics(
                                secondary_raw, secondary_name, ref_frames,
                            )
                        except VideoQualityCancelled:
                            raise
                        except VideoQualityEvaluationError as exc:
                            if exc.reason in ("timeout", "budget_exhausted"):
                                raise
                            raise VideoQualityEvaluationError(
                                f"{secondary_name.upper()} 指标计算失败：{exc}",
                                reason="secondary_metrics_failed",
                            ) from exc
                        parts_secondary.append(secondary_metrics)
                    total_bytes += preview_bytes
                    clip_seconds = (
                        preview_frames / fps if fps > 0
                        else _segment.duration_seconds
                    )
                    total_seconds += float(clip_seconds)
                aggregated = aggregate_metrics(
                    parts, metric=metric_name, fps=fps,
                    window_seconds=DEFAULT_WINDOW_SECONDS,
                )
                aggregated_secondary = (
                    aggregate_metrics(
                        parts_secondary, metric=secondary_name, fps=fps,
                        window_seconds=DEFAULT_WINDOW_SECONDS,
                    )
                    if secondary_name and parts_secondary
                    else None
                )
                return PreviewEvaluation(
                    metrics=aggregated,
                    preview_bytes=total_bytes,
                    preview_seconds=total_seconds,
                    secondary_metrics=aggregated_secondary,
                )
            finally:
                for preview_path in preview_paths:
                    try:
                        if os.path.exists(preview_path):
                            os.unlink(preview_path)
                    except OSError:
                        pass

        def evaluate_crf(canonical_crf: int) -> CandidateEvaluation:
            cached = cache.get(canonical_crf)
            if cached is not None:
                return cached
            _check_cancel(cancel_check)
            spec = _build_candidate_spec(canonical_crf, normalized_backend)
            # 硬件映射可能出现多个 CRF 映射到同一原生参数值；复用已验证结果避免重复编码。
            if normalized_backend != BACKEND_X265:
                for existing in cache.values():
                    if existing.mode == spec.mode and existing.value == spec.value and existing.metrics:
                        evaluation = PreviewEvaluation(
                            metrics=existing.metrics,
                            preview_bytes=existing.preview_bytes,
                            preview_seconds=existing.preview_seconds,
                            secondary_metrics=existing.secondary_metrics,
                        )
                        break
                else:
                    evaluation = None
                if evaluation is None:
                    evaluation = _evaluate_once(spec)
            else:
                evaluation = _evaluate_once(spec)

            if not isinstance(evaluation, PreviewEvaluation):
                raise VideoQualityEvaluationError(
                    "预览评估器返回了无效结果", reason="invalid_preview_result",
                )
            metrics = evaluation.metrics
            if not isinstance(metrics, PreviewMetrics):
                raise VideoQualityEvaluationError(
                    "预览评估结果缺少 PreviewMetrics", reason="invalid_preview_result",
                )
            metric_name = str(metrics.metric or "").strip().lower()
            if metric_name not in SUPPORTED_METRICS:
                raise VideoQualityEvaluationError(
                    f"预览评估指标无效：{metrics.metric!r}", reason="invalid_metric",
                )
            if used_metric is not None and metric_name != used_metric:
                raise VideoQualityEvaluationError(
                    f"评估指标不一致：期望 {used_metric}，收到 {metric_name}",
                    reason="invalid_metric",
                )
            apply_metric(metric_name)
            if (
                not isinstance(metrics.frames, int)
                or isinstance(metrics.frames, bool)
                or metrics.frames <= 0
                or not math.isfinite(float(metrics.mean))
                or not math.isfinite(float(metrics.min_window))
            ):
                raise VideoQualityEvaluationError(
                    "预览评估指标包含无效帧数或非有限值", reason="invalid_preview_result",
                )
            try:
                preview_bytes = int(evaluation.preview_bytes)
                preview_seconds = float(evaluation.preview_seconds)
            except (TypeError, ValueError) as exc:
                raise VideoQualityEvaluationError(
                    "预览评估缺少有效的预览体积/时长", reason="invalid_preview_result",
                ) from exc
            if (
                preview_bytes <= 0
                or not math.isfinite(preview_seconds)
                or preview_seconds <= 0
            ):
                raise VideoQualityEvaluationError(
                    "预览评估的预览体积/时长必须为正", reason="invalid_preview_result",
                )
            assert thresholds is not None
            mean_t, min_t = thresholds
            passed = metrics.mean >= mean_t and metrics.min_window >= min_t
            secondary_metrics = evaluation.secondary_metrics
            if secondary_metric_name:
                if not isinstance(secondary_metrics, PreviewMetrics):
                    raise VideoQualityEvaluationError(
                        "预览评估缺少第二质量指标", reason="invalid_preview_result",
                    )
                secondary_name = str(secondary_metrics.metric or "").strip().lower()
                if secondary_name != secondary_metric_name:
                    raise VideoQualityEvaluationError(
                        f"第二评估指标不一致：期望 {secondary_metric_name}，收到 {secondary_name}",
                        reason="invalid_metric",
                    )
                if (
                    not isinstance(secondary_metrics.frames, int)
                    or isinstance(secondary_metrics.frames, bool)
                    or secondary_metrics.frames <= 0
                    or not math.isfinite(float(secondary_metrics.mean))
                    or not math.isfinite(float(secondary_metrics.min_window))
                ):
                    raise VideoQualityEvaluationError(
                        "第二质量指标包含无效帧数或非有限值",
                        reason="invalid_preview_result",
                    )
                assert secondary_thresholds is not None
                sec_mean_t, sec_min_t = secondary_thresholds
                passed = (
                    passed
                    and secondary_metrics.mean >= sec_mean_t
                    and secondary_metrics.min_window >= sec_min_t
                )
            else:
                secondary_metrics = None
            record = CandidateEvaluation(
                canonical_crf=spec.canonical_crf,
                backend=spec.backend,
                mode=spec.mode,
                value=spec.value,
                passed=passed,
                metrics=metrics,
                preview_bytes=preview_bytes,
                preview_seconds=preview_seconds,
                secondary_metrics=secondary_metrics,
            )
            cache[canonical_crf] = record
            decision.candidates.append(record)
            return record

        def _evaluate_once(spec: CandidateSpec) -> PreviewEvaluation:
            if injected:
                assert evaluator is not None
                try:
                    return evaluator(spec)
                except (VideoQualityCancelled, VideoQualityEvaluationError):
                    raise
                except ToolCancelled as exc:
                    raise VideoQualityCancelled("已取消") from exc
                except subprocess.TimeoutExpired as exc:
                    raise VideoQualityEvaluationError(
                        "预览评估超时", reason="timeout",
                    ) from exc
                except TimeoutError as exc:
                    raise VideoQualityEvaluationError(
                        "预览评估超时", reason="timeout",
                    ) from exc
                except Exception as exc:
                    raise VideoQualityEvaluationError(
                        f"预览评估失败：{type(exc).__name__}: {exc}",
                        reason="preview_failed",
                    ) from exc
            candidate_deadline = min(
                total_deadline, time.monotonic() + per_candidate_timeout,
            )
            return real_evaluate(spec, candidate_deadline, total_deadline)

        # 二分搜索：CRF 越大 = 质量越低、体积越小；寻找满足阈值的最高 CRF。
        metric_switched = False
        search_error: VideoQualityEvaluationError | None = None
        restart_with_ssim = False
        low, high = resolved_range
        while True:
            while low <= high:
                _check_cancel(cancel_check)
                if time.monotonic() >= total_deadline:
                    # 预算耗尽：若已有通过候选则仍可返回已验证结果，否则回退。
                    if best is None:
                        return fail(
                            "budget_exhausted",
                            f"预览总预算耗尽（{total_budget:.0f} 秒），未找到已验证候选，回退默认策略",
                        )
                    break
                middle = (low + high) // 2
                try:
                    record = evaluate_crf(middle)
                except VideoQualityCancelled:
                    raise
                except VideoQualityEvaluationError as exc:
                    # 自动指标模式下，VMAF 运行期计算失败（如缺少默认模型）且尚无已验证
                    # 候选时，切换到 SSIM 从头重评；超时/预算耗尽不切换（避免重复耗时），
                    # 两者共享同一总预算。已实测通过的候选绝不因后续候选失败而丢弃。
                    if (
                        not injected
                        and auto_metric
                        and not metric_switched
                        and ssim_available
                        and used_metric == METRIC_VMAF
                        and best is None
                        and (exc.reason or "") == "metrics_failed"
                    ):
                        switch_metric(
                            METRIC_SSIM,
                            f"VMAF 运行期计算失败（{exc}），自动回退使用 SSIM 阈值",
                        )
                        decision.candidates.clear()
                        cache.clear()
                        best = None
                        metric_switched = True
                        restart_with_ssim = True
                        low, high = resolved_range
                        break
                    if best is not None:
                        search_error = exc
                        break
                    raise
                if record.passed:
                    best = record
                    low = middle + 1
                else:
                    high = middle - 1
            if restart_with_ssim:
                restart_with_ssim = False
                continue
            break

        # 边界确认：确保 best+1 已实测失败；若单调性异常（更高 CRF 反而通过）则继续向上确认。
        # 主循环因超时/失败中止但已有通过候选时，直接保留该候选，不再追加边界评估。
        if best is not None and search_error is None:
            while best.canonical_crf < resolved_range[1]:
                next_crf = best.canonical_crf + 1
                if time.monotonic() >= total_deadline:
                    break
                try:
                    next_record = evaluate_crf(next_crf)
                except VideoQualityCancelled:
                    raise
                except VideoQualityEvaluationError:
                    # 已有实测通过的候选时，边界确认超时/失败不应丢弃它。
                    break
                if not next_record.passed:
                    break
                best = next_record

        decision.monotonicity_ok = (
            _metrics_monotonic(decision.candidates, used_metric or METRIC_VMAF)
            and (
                not secondary_metric_name
                or _metrics_monotonic(
                    decision.candidates, secondary_metric_name, secondary=True,
                )
            )
            if decision.candidates else True
        )

        if best is None:
            return fail(
                "quality_threshold_unmet",
                "在候选范围内没有满足质量阈值的编码参数，回退默认策略",
            )

        assert best.metrics is not None
        assert used_metric is not None
        assert thresholds is not None
        decision.fallback = False
        decision.mode = best.mode
        decision.value = best.value
        decision.canonical_crf = best.canonical_crf
        decision.metrics = best.metrics
        decision.secondary_metrics = (
            best.secondary_metrics if secondary_metric_name else None
        )
        decision.preview_bytes = best.preview_bytes
        decision.preview_seconds = best.preview_seconds
        video_bitrate = int(round(best.preview_bytes * 8.0 / best.preview_seconds))
        decision.preview_video_bitrate_bps = video_bitrate
        estimate = estimate_output(probe, source_size, video_bitrate)
        decision.predicted_video_bytes = estimate.predicted_video_bytes
        decision.predicted_passthrough_bytes = estimate.predicted_passthrough_bytes
        decision.predicted_container_overhead_bytes = (
            estimate.predicted_container_overhead_bytes
        )
        decision.predicted_output_bytes = estimate.predicted_output_bytes
        decision.predicted_saving_ratio = estimate.predicted_saving_ratio

        mean_t, min_t = thresholds
        saving_text = (
            f"{decision.predicted_saving_ratio * 100:.1f}%"
            if decision.predicted_saving_ratio is not None else "未知"
        )
        def _fmt_metric_value(metric_key: str, value: float) -> str:
            return f"{value:.4f}" if metric_key == METRIC_SSIM else f"{value:.3f}"

        metric_text = (
            f"{used_metric.upper()} 均值 "
            f"{_fmt_metric_value(used_metric, decision.metrics.mean)} ≥ {mean_t:g}，"
            f"1s 窗最低 {_fmt_metric_value(used_metric, decision.metrics.min_window)} ≥ "
            f"{min_t:g}"
        )
        if decision.secondary_metric and decision.secondary_metrics is not None:
            assert secondary_thresholds is not None
            sec_mean_t, sec_min_t = secondary_thresholds
            metric_text += (
                f"；{decision.secondary_metric.upper()} 均值 "
                f"{_fmt_metric_value(decision.secondary_metric, decision.secondary_metrics.mean)}"
                f" ≥ {sec_mean_t:g}，1s 窗最低 "
                f"{_fmt_metric_value(decision.secondary_metric, decision.secondary_metrics.min_window)}"
                f" ≥ {sec_min_t:g}"
            )
        notes: list[str] = [
            f"选中 {decision.backend} {decision.mode}={decision.value}"
            f"（canonical_crf={decision.canonical_crf}）：{metric_text}",
        ]
        if decision.metric_fallback and decision.metric_fallback_reason:
            notes.append(decision.metric_fallback_reason)
        if search_error is not None:
            notes.append(
                f"后续候选评估中止（{search_error.reason or 'preview_failed'}）："
                f"{search_error}；保留已实测通过候选（canonical_crf={best.canonical_crf}）"
            )
        if not decision.monotonicity_ok:
            notes.append("质量单调性检查发现波动；已选候选均通过实测阈值")
        skip_cutoff = max(0.0, min_saving - PREFLIGHT_LOW_GAIN_MARGIN)
        if (
            decision.predicted_saving_ratio is not None
            and decision.predicted_saving_ratio < skip_cutoff
        ):
            decision.skipped = True
            decision.skip_reason = "LOW_GAIN"
            notes.append(
                f"预估节省 {saving_text} 低于阈值 {min_saving * 100:g}%"
                f"（预留 {PREFLIGHT_LOW_GAIN_MARGIN * 100:g}% 估算误差余量后"
                f"预检跳过线为 {skip_cutoff * 100:g}%），"
                "标记为低收益跳过（估算值，可能有误差）"
            )
        elif (
            decision.predicted_saving_ratio is not None
            and decision.predicted_saving_ratio < min_saving
        ):
            notes.append(
                f"预估节省 {saving_text} 低于阈值 {min_saving * 100:g}%，"
                f"但未低于预检保守跳过线 {skip_cutoff * 100:g}%"
                f"（预留 {PREFLIGHT_LOW_GAIN_MARGIN * 100:g}% 估算误差余量），"
                "继续整片编码后按真实体积判定（估算值，可能有误差）"
            )
        else:
            notes.append(f"预估节省 {saving_text}（估算值，可能有误差）")
        decision.reason = "；".join(notes)
        return decision

    except VideoQualitySelectionError:
        raise
    except VideoQualityCancelled as exc:
        return fail("cancelled", str(exc), cancelled=True)
    except VideoQualityEvaluationError as exc:
        return fail(exc.reason or "preview_failed", str(exc))
    except ValueError:
        raise
    except Exception as exc:  # 预览过程中的未知异常也按可回退处理，不让任务直接失败
        return fail("preview_failed", f"视频质量预览异常：{type(exc).__name__}: {exc}")
    finally:
        decision.elapsed_seconds = time.monotonic() - started
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)
