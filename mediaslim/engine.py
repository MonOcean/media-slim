"""Application engine: scan → preflight → verified conversion → cleanup.

All filesystem work goes through the ``Filesystem`` port (platforms/), and every
conversion goes through explicit verify-before-commit / verify-before-delete steps.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from typing import Any, Callable, Sequence

from . import exiftool, hardware, mediaprobe, video_quality
from .core import path_policy
from .core.metadata_compare import (
    compare_images, compare_videos, find_fields_unsupported_by_webp,
)
from .core.models import (
    AudioStreamInfo, BitrateSource, CleanupMode, ErrorCodes, FileState,
    ImageQualitySignals, MediaMode, MetadataComparisonResult, SpaceEstimateItem, VideoProbe,
)
from .core.quality import (
    DEFAULT_PRESET, LOSSLESS_IMAGE_MODES, PRESET_BASELINES, SpaceEstimator,
    VIDEO_ADAPTIVE_PRESETS, compute_effective_image, compute_effective_video,
    evaluate_image, evaluate_video, is_lossless_preset, low_gain_threshold,
    meets_low_gain_threshold, preset_baseline, resolve_x265_preset, video_lossless_skip_reason,
)
from .core.state_machine import determine_terminal
from .filelock import JobLockError, acquire_job_lock, acquire_root_lock
from .oplog import get_logger
from .probe import probe_root, result_to_dict
from .scanner import ScanCancelled, scan_tree
from .store import JobStore, utcnow
from .tools import (
    ToolCancelled, ToolSet, ToolStopped, run_tool, run_tool_bytes, run_tool_progress,
)


LOGGER = get_logger()


class PreflightCancelled(RuntimeError):
    """预检期间用户取消：中止扫描/分析/试编码并标记任务取消，不产生输出或清理。"""


ALLOWED_AUDIO = {"aac", "mp3", "alac", "ac3", "eac3"}
#: Generous ceiling for long videos on slow CPUs; old 1h cap aborted legitimate encodes.
VIDEO_ENCODE_TIMEOUT_SECONDS = 24 * 60 * 60
#: Early low-gain abort thresholds: only stop once enough of the file has been encoded
#: and the projected result is clearly below the job threshold.
LOW_GAIN_EARLY_STOP_MIN_PROGRESS = 0.10
LOW_GAIN_EARLY_STOP_MIN_SECONDS = 30.0
LOW_GAIN_EARLY_STOP_MARGIN = 0.05
ALLOWED_SUBTITLE = {"mov_text"}
SKIPPED_GROUP_ITEM_LIMIT = 100
#: 预检 JSON/API 中视频源质量自适应逐文件明细上限（完整逐文件记录仍在
#: effective_params_json 与任务报告 manifest 中）；总计数保持完整。
VIDEO_QUALITY_SELECTION_ITEM_LIMIT = 20
#: 预检阶段视频源质量自适应试编码的进程内并发上限（避免多文件预检同时跑过多
#: x265/VMAF 预览；硬件编码另有硬件编码锁串行，默认视频并发为 1）。
VIDEO_PREVIEW_CONCURRENCY = 2
_VIDEO_PREVIEW_SEMAPHORE = threading.Semaphore(VIDEO_PREVIEW_CONCURRENCY)

SKIP_REASON_LABELS = {
    # Scanner-level skips
    "SYMLINK_OR_REPARSE": "符号链接 / reparse 点",
    "EXCLUDED_DIRECTORY": "排除目录或隐藏目录",
    "APPLICATION_TEMP": "应用临时文件",
    "FINGERPRINT_DATABASE": "特征库文件",
    "HIDDEN_OR_SYSTEM": "隐藏或系统文件",
    "SIDECAR": "附属 sidecar 文件",
    "UNSUPPORTED_EXTENSION": "不支持的扩展名",
    "UNSUPPORTED_OR_SUSPICIOUS": "不支持或可疑的文件内容",
    "OTHER_MODE": "其他媒体类型（图片/视频不匹配）",
    "ALREADY_EFFICIENT_OR_UNSUPPORTED": "已高效格式或不支持转换",
    "UNSUPPORTED_VIDEO": "不支持的视频格式",
    "ZERO_LENGTH": "空文件",
    # Item-level skips
    ErrorCodes.TARGET_EXISTS: "目标输出已存在（不覆盖）",
    ErrorCodes.ORIG_EXISTS: "同名视频的 .orig 备份已存在",
    ErrorCodes.SOURCE_ALREADY_GOOD: "原档已合理压缩/收益较小",
    ErrorCodes.ALREADY_EFFICIENT: "已是高效编码",
    ErrorCodes.LOSSLESS_UNSUPPORTED: "无损预设不支持源色彩格式",
    ErrorCodes.HARDWARE_HDR_UNSUPPORTED: "硬件加速不支持 HDR 视频",
    ErrorCodes.HARDWARE_UNSUPPORTED_FORMAT: "硬件加速不支持该像素格式/位深",
    ErrorCodes.DOLBY_VISION: "Dolby Vision 视频",
    ErrorCodes.VFR_UNSUPPORTED: "可变帧率视频",
    ErrorCodes.AUDIO_UNSUPPORTED: "不支持的音频编码",
    ErrorCodes.SUBTITLE_UNSUPPORTED: "不支持的字幕编码",
    ErrorCodes.ATTACHMENT_UNSUPPORTED: "含附件流",
    ErrorCodes.DATA_STREAM_UNSUPPORTED: "含数据流",
    ErrorCodes.VIDEO_STREAM_UNSUPPORTED: "视频流数量不受支持",
    ErrorCodes.ANIMATED_UNSUPPORTED: "动态图片",
    ErrorCodes.METADATA_UNSUPPORTED: "WebP 无法保留元数据",
    ErrorCodes.VIDEO_METADATA_UNSUPPORTED: "视频流元数据无法安全保留",
    ErrorCodes.SOURCE_UNREADABLE: "无法读取源文件",
    ErrorCodes.HDR_IMAGE_UNSUPPORTED: "HDR 图片不支持",
    ErrorCodes.RAW_UNSUPPORTED: "RAW 图片不支持",
    ErrorCodes.LOW_GAIN: "节省不足门槛",
}


def skip_reason_label(code: str) -> str:
    return SKIP_REASON_LABELS.get(code, code)


def normalize_mode(value: str) -> str:
    v = str(value or "").strip().lower()
    if v in ("image", "img", "图片"):
        return "image"
    if v in ("video", "视频"):
        return "video"
    raise ValueError("mode 必须是 image 或 video")


DEFAULT_IMAGE_CONCURRENCY = 8
DEFAULT_VIDEO_CONCURRENCY = 1


def default_concurrency(mode: str) -> int:
    return DEFAULT_IMAGE_CONCURRENCY if normalize_mode(mode) == "image" else DEFAULT_VIDEO_CONCURRENCY


def normalize_cleanup(value: str) -> str:
    v = str(value or "").strip().lower()
    if v in ("after", "afterconversion", "after_conversion", "转换结束后统一清理"):
        return "after"
    if v in ("oncommit", "on_commit", "成功后立即入队清理"):
        return "oncommit"
    if v in ("keep", "keep_source", "保留源文件", "仅转换，保留源文件"):
        return "keep"
    if v in ("trash", "回收站", "移入回收站", "转换结束后移入回收站"):
        return "trash"
    raise ValueError("cleanup 必须是 after/oncommit/keep/trash")


def cleanup_enum(value: str) -> CleanupMode:
    return {
        "after": CleanupMode.AFTER_CONVERSION,
        "oncommit": CleanupMode.ON_COMMIT,
        "keep": CleanupMode.KEEP_SOURCE,
        "trash": CleanupMode.TRASH,
    }[normalize_cleanup(value)]


def mode_enum(value: str) -> MediaMode:
    return MediaMode.IMAGE if normalize_mode(value) == "image" else MediaMode.VIDEO


def baseline_for(mode: str, preset: str, baseline: int | None = None) -> int:
    if baseline is not None and str(baseline).strip() != "":
        return int(baseline)
    value = preset_baseline(mode_enum(mode), preset)
    if value is None:
        raise ValueError("preset 必须是 lossless / general / low_quality / custom；custom 需显式 baseline")
    return value


def validate_options(mode: str, preset: str, baseline: int, concurrency: int) -> None:
    if preset not in PRESET_BASELINES:
        raise ValueError("preset 必须是 lossless / general / low_quality / custom")
    if normalize_mode(mode) == "image":
        if not 0 <= baseline <= 100:
            raise ValueError("图片 quality 必须在 0–100 之间")
    else:
        if not 0 <= baseline <= 51:
            raise ValueError("视频 CRF 必须在 0–51 之间")
    if not 1 <= concurrency <= 16:
        raise ValueError("concurrency 必须在 1–16 之间")


def _j(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _parallel(functions: Sequence[Callable[[], Any]]) -> list[Any]:
    if not functions:
        return []
    if len(functions) == 1:
        return [functions[0]()]
    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        futures = [pool.submit(fn) for fn in functions]
        return [fut.result() for fut in futures]


def _image_encode_args(tools: ToolSet, source: str, temp: str, kind: str,
                       preset: str, effective: int, *, sample: bool = False) -> list[str]:
    if is_lossless_preset(preset) and str(kind or "").upper() != "JPEG":
        z = "4" if sample else "9"
        return [tools.cwebp, "-quiet", "-lossless", "-z", z, "-exact", "-metadata", "all",
                "-mt", source, "-o", temp]
    method = "4" if (sample or not is_lossless_preset(preset)) else "6"
    return [tools.cwebp, "-quiet", "-q", str(effective), "-m", method, "-metadata", "all",
            "-mt", source, "-o", temp]


def _normalized_pixels_for_compare(im) -> Any:
    # Compare in RGBA so opaque-alpha sources that WebP stores without an alpha
    # channel (or RGB sources promoted to RGBA) remain comparable.
    return im.convert("RGBA")


def _verify_lossless_webp_pixels(source: str, output: str) -> None:
    """Require decoded output pixels to equal the source pixels exactly."""
    from PIL import Image
    with Image.open(source) as src_im, Image.open(output) as out_im:
        if src_im.size != out_im.size:
            raise ValueError(
                f"无损 WebP 像素校验失败：尺寸不一致 {src_im.size} != {out_im.size}"
            )
        src_pixels = _normalized_pixels_for_compare(src_im)
        out_pixels = _normalized_pixels_for_compare(out_im)
        if src_pixels.mode != out_pixels.mode or src_pixels.tobytes() != out_pixels.tobytes():
            raise ValueError("无损 WebP 像素校验失败：解码像素与源图不一致")


def _read_metadata(tools: ToolSet, path: str,
                   exif_pool: exiftool.ExifToolPool | None = None) -> str:
    if exif_pool is not None:
        return exif_pool.read_image_metadata_json(path)
    return exiftool.read_image_metadata_json(tools, path)


def _skip_item(store: JobStore, item: dict, code: str, message: str) -> None:
    store.update_item(item["id"], state=FileState.SKIPPED.value, error_code=code,
                      error_message=message[:500])


def _fail_item(store: JobStore, item: dict, code: str, message: str) -> None:
    store.update_item(item["id"], state=FileState.FAILED.value, error_code=code,
                      error_message=message[:500])


def _cancel_item(store: JobStore, item: dict) -> None:
    store.update_item(item["id"], state=FileState.CANCELLED.value,
                      error_code=ErrorCodes.CANCELLED, error_message="用户已取消",
                      encode_progress=0)


def _load_effective_params(item: dict) -> dict:
    try:
        data = json.loads(item.get("effective_params_json") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_effective(item: dict) -> int:
    try:
        return int(_load_effective_params(item).get("effective"))
    except Exception:
        return 0


def _job_min_saving_ratio(job: dict, mode: MediaMode) -> float:
    raw = job.get("min_saving_ratio")
    return low_gain_threshold(mode, None if raw is None else float(raw))


def _job_x265_preset(job: dict) -> str:
    raw = job.get("x265_preset")
    if raw:
        return str(raw)
    return resolve_x265_preset(job.get("preset"), None)


def _make_video_fallback_decision(
    target_mode: str,
    backend: str,
    reason_code: str,
    message: str,
    *,
    min_saving_ratio: float = 0.0,
    cancelled: bool = False,
    x265_preset: str = "",
    nvenc_tune: str | None = None,
) -> video_quality.VideoTargetDecision:
    return video_quality.VideoTargetDecision(
        backend=backend or "",
        target_mode=target_mode,
        x265_preset=x265_preset,
        nvenc_tune=nvenc_tune,
        fallback=True,
        fallback_reason=reason_code,
        failed_reason=message,
        reason=message,
        cancelled=cancelled,
        min_saving_ratio=min_saving_ratio,
        estimate_note=video_quality.ESTIMATE_NOTE,
    )


def _video_selection_params(
    decision: video_quality.VideoTargetDecision, *, target_mode: str
) -> dict[str, Any]:
    """把视频源质量自适应决策展开为 EffectiveQuality 可持久化字段。"""
    metrics = decision.metrics
    secondary = decision.secondary_metrics
    secondary_metric = str(decision.secondary_metric or "").strip().lower()
    selected = decision.selected
    metric = str(decision.used_metric or "").strip().lower()
    return {
        "video_target_mode": decision.target_mode or target_mode or None,
        "video_backend": decision.backend or None,
        "video_native_mode": decision.mode or None,
        "video_native_value": decision.value,
        "video_canonical_crf": decision.canonical_crf,
        "video_x265_preset": decision.x265_preset or None,
        "video_nvenc_tune": decision.nvenc_tune,
        "video_metric": metric if metric and metric != video_quality.METRIC_NONE else None,
        "video_metric_mean": float(metrics.mean) if metrics is not None else None,
        "video_metric_min_window": float(metrics.min_window) if metrics is not None else None,
        "video_metric_frames": int(metrics.frames) if metrics is not None else None,
        "video_mean_threshold": decision.mean_threshold,
        "video_min_window_threshold": decision.min_window_threshold,
        "video_secondary_metric": (
            secondary_metric
            if secondary_metric and secondary_metric != video_quality.METRIC_NONE
            else None
        ),
        "video_secondary_metric_mean": (
            float(secondary.mean) if secondary is not None else None
        ),
        "video_secondary_metric_min_window": (
            float(secondary.min_window) if secondary is not None else None
        ),
        "video_secondary_metric_frames": (
            int(secondary.frames) if secondary is not None else None
        ),
        "video_secondary_mean_threshold": decision.secondary_mean_threshold,
        "video_secondary_min_window_threshold": decision.secondary_min_window_threshold,
        "video_predicted_output_bytes": (
            decision.predicted_output_bytes if selected else None
        ),
        "video_predicted_saving_ratio": (
            decision.predicted_saving_ratio if selected else None
        ),
        "video_estimate_is_estimate": decision.estimate_is_estimate if selected else None,
        "video_estimate_note": decision.estimate_note if selected else None,
        "video_selection_fallback": bool(decision.fallback),
        "video_selection_fallback_reason": decision.fallback_reason or None,
        "video_selection_cancelled": bool(decision.cancelled),
        "video_selection_skipped": bool(decision.skipped),
        "video_selection_skip_reason": decision.skip_reason or None,
        "video_selection_reason": decision.reason or decision.failed_reason or None,
        "video_selection_seconds": float(decision.elapsed_seconds or 0.0),
    }


def _run_video_quality_selection(
    tools: ToolSet,
    job: dict,
    item: dict,
    probe: VideoProbe,
    hardware_capability: hardware.HardwareCapability | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> video_quality.VideoTargetDecision:
    """预检阶段调用视频源质量自适应选择器；任何失败/异常都转为可回退决策。

    用户取消是例外：向上抛出 :class:`PreflightCancelled`，由预检统一中止并标记任务取消。
    """
    preset = str(job.get("preset") or "").strip().lower()
    min_saving = _job_min_saving_ratio(job, MediaMode.VIDEO)
    backend = video_quality.BACKEND_X265
    x265_preset = ""
    nvenc_tune: str | None = None
    hwaccel: str | None = None
    if str(job.get("video_encoder") or "software") == "hardware":
        capability = hardware_capability or hardware.detect_hardware(tools)
        if not capability.available or not capability.backend:
            return _make_video_fallback_decision(
                preset, capability.backend or "", "hardware_unavailable",
                f"硬件加速不可用：{capability.reason or '未检测到受支持硬件'}",
                min_saving_ratio=min_saving,
            )
        if (not capability.conversion_ready or not capability.encode_ready
                or not capability.hwaccel):
            return _make_video_fallback_decision(
                preset, capability.backend, "hardware_not_ready",
                "硬件编解码转换后端尚未启用，无法执行硬件预览试编码",
                min_saving_ratio=min_saving,
            )
        backend = capability.backend
        hwaccel = capability.hwaccel
        if backend == video_quality.BACKEND_NVENC:
            try:
                nvenc_tune = hardware.nvenc_tune(tools)
            except Exception:
                nvenc_tune = "uhq"
    else:
        x265_preset = _job_x265_preset(job)

    try:
        with _VIDEO_PREVIEW_SEMAPHORE:
            decision = video_quality.select_video_target(
                tools,
                item["original_path"],
                probe,
                target_mode=preset,
                backend=backend,
                x265_preset=x265_preset if backend == video_quality.BACKEND_X265 else None,
                nvenc_tune=nvenc_tune,
                hwaccel=hwaccel,
                min_saving_ratio=min_saving,
                cancel_check=cancel_check,
                allow_fallback=True,
                source_size_bytes=int(item["source_size"]),
            )
    except video_quality.VideoQualityCancelled as exc:
        raise PreflightCancelled("预检已取消") from exc
    except Exception as exc:
        return _make_video_fallback_decision(
            preset, backend, "selector_error",
            f"视频源质量自适应选择异常：{type(exc).__name__}: {exc}",
            min_saving_ratio=min_saving, x265_preset=x265_preset, nvenc_tune=nvenc_tune,
        )
    if decision.cancelled or (cancel_check is not None and cancel_check()):
        raise PreflightCancelled("预检已取消")
    return decision


def _video_low_gain_message(
    decision: video_quality.VideoTargetDecision, min_saving: float
) -> str:
    saving = decision.predicted_saving_ratio
    saving_text = f"{saving * 100:.1f}%" if saving is not None else "未知"
    details: list[str] = []
    if decision.metrics is not None:
        fmt = ".4f" if str(decision.used_metric).lower() == "ssim" else ".3f"
        details.append(
            f"{str(decision.used_metric).upper()} 均值 "
            f"{decision.metrics.mean:{fmt}} / 1s 窗最低 "
            f"{decision.metrics.min_window:{fmt}}"
        )
    if decision.secondary_metric and decision.secondary_metrics is not None:
        fmt = ".4f" if str(decision.secondary_metric).lower() == "ssim" else ".3f"
        details.append(
            f"{str(decision.secondary_metric).upper()} 均值 "
            f"{decision.secondary_metrics.mean:{fmt}} / 1s 窗最低 "
            f"{decision.secondary_metrics.min_window:{fmt}}"
        )
    if decision.selected and decision.mode and decision.value is not None:
        details.append(
            f"选中 {decision.backend} {decision.mode}={decision.value}"
            f"（canonical_crf={decision.canonical_crf}）"
        )
    middle = ("；" + "；".join(details)) if details else ""
    return (
        f"视频源质量自适应预估节省 {saving_text}（估算值，可能有误差）"
        f"低于门槛 {min_saving * 100:g}%"
        f"（已预留 {video_quality.PREFLIGHT_LOW_GAIN_MARGIN * 100:g}% 估算误差余量）"
        f"{middle}；预检跳过并保留源文件"
    )


def _has_video_selection(params: dict) -> bool:
    return (
        params.get("video_target_mode") is not None
        or params.get("video_selection_reason") is not None
        or params.get("video_selection_fallback") is not None
    )


def _collect_video_quality_selections(items: Sequence[dict]) -> list[dict]:
    """把各文件 effective_params 中的视频源质量自适应结果汇总到预检报告。"""
    selections: list[dict] = []
    for item in items:
        params = _load_effective_params(item)
        if not _has_video_selection(params):
            continue
        selections.append({
            "item_id": item["id"],
            "relative_path": item["relative_path"],
            "state": item["state"],
            "error_code": item.get("error_code"),
            "error_message": item.get("error_message") or "",
            "target_mode": params.get("video_target_mode"),
            "backend": params.get("video_backend"),
            "mode": params.get("video_native_mode"),
            "value": params.get("video_native_value"),
            "canonical_crf": params.get("video_canonical_crf"),
            "x265_preset": params.get("video_x265_preset"),
            "nvenc_tune": params.get("video_nvenc_tune"),
            "metric": params.get("video_metric"),
            "mean": params.get("video_metric_mean"),
            "min_window": params.get("video_metric_min_window"),
            "frames": params.get("video_metric_frames"),
            "mean_threshold": params.get("video_mean_threshold"),
            "min_window_threshold": params.get("video_min_window_threshold"),
            "secondary_metric": params.get("video_secondary_metric"),
            "secondary_mean": params.get("video_secondary_metric_mean"),
            "secondary_min_window": params.get("video_secondary_metric_min_window"),
            "secondary_frames": params.get("video_secondary_metric_frames"),
            "secondary_mean_threshold": params.get("video_secondary_mean_threshold"),
            "secondary_min_window_threshold": params.get(
                "video_secondary_min_window_threshold"
            ),
            "predicted_output_bytes": params.get("video_predicted_output_bytes"),
            "predicted_saving_ratio": params.get("video_predicted_saving_ratio"),
            "estimate_is_estimate": params.get("video_estimate_is_estimate"),
            "estimate_note": params.get("video_estimate_note"),
            "fallback": bool(params.get("video_selection_fallback")),
            "fallback_reason": params.get("video_selection_fallback_reason"),
            "cancelled": bool(params.get("video_selection_cancelled")),
            "skipped": bool(params.get("video_selection_skipped")),
            "skip_reason": params.get("video_selection_skip_reason"),
            "reason": params.get("video_selection_reason"),
            "elapsed_seconds": params.get("video_selection_seconds"),
        })
    return selections


def video_encode_progress_percent(fields: dict, duration_seconds: float | None) -> float | None:
    """Map one ffmpeg ``-progress`` block to 0..100 using the source duration."""
    if str(fields.get("progress") or "").strip().lower() == "end":
        return 100.0
    if not duration_seconds or float(duration_seconds) <= 0:
        return None
    raw = fields.get("out_time_us") or fields.get("out_time_ms")
    try:
        microseconds = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if microseconds < 0:
        return None
    pct = 100.0 * (microseconds / 1_000_000.0) / float(duration_seconds)
    return max(0.0, min(100.0, pct))


def _video_progress_callback(store: JobStore, item_id: int, duration_seconds: float | None,
                             early_stop: "_LowGainEarlyStop | None" = None):
    last_bucket = [-1]

    def on_progress(fields: dict) -> None:
        if early_stop is not None:
            early_stop.observe(fields)
        pct = video_encode_progress_percent(fields, duration_seconds)
        if pct is None:
            return
        bucket = 100 if pct >= 100.0 else int(pct)
        if bucket == last_bucket[0]:
            return
        last_bucket[0] = bucket
        store.update_item(item_id, encode_progress=pct)

    return on_progress


class _LowGainEarlyStop:
    """Stop an in-flight encode when projected saving is clearly below the threshold."""

    def __init__(self, temp_path: str, source_size: int, duration_seconds: float | None,
                 min_saving_ratio: float):
        self.temp_path = temp_path
        self.source_size = int(source_size)
        self.duration_seconds = duration_seconds
        self.min_saving_ratio = float(min_saving_ratio)
        self.stop_message = ""
        self.observed_size = 0
        self.observed_progress = 0.0

    def observe(self, fields: dict) -> None:
        if self.stop_message:
            return
        if not self.duration_seconds or self.duration_seconds <= 0 or self.source_size <= 0:
            return
        pct = video_encode_progress_percent(fields, self.duration_seconds)
        if pct is None or pct >= 100.0:
            return
        self.observed_progress = pct
        if pct / 100.0 < LOW_GAIN_EARLY_STOP_MIN_PROGRESS:
            return
        if self.duration_seconds * pct / 100.0 < LOW_GAIN_EARLY_STOP_MIN_SECONDS:
            return
        try:
            size = os.path.getsize(self.temp_path)
        except OSError:
            return
        if size <= 0:
            return
        self.observed_size = size
        predicted_size = size * 100.0 / pct
        predicted_saving = (self.source_size - predicted_size) / float(self.source_size)
        if predicted_saving < self.min_saving_ratio - LOW_GAIN_EARLY_STOP_MARGIN:
            self.stop_message = (
                f"编码中途预估节省 {predicted_saving * 100:.1f}% 低于门槛 "
                f"{self.min_saving_ratio * 100:g}%（已编码 {pct:.0f}%），提前停止并保留源文件"
            )

    def should_stop(self) -> bool:
        return bool(self.stop_message)


def _tool_output_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _cancel_requested_checker(store: JobStore, job_id: str, interval: float = 0.5):
    state = {"at": 0.0, "value": False}

    def check() -> bool:
        now = time.monotonic()
        if now - state["at"] >= interval:
            current = store.get_job(job_id) or {}
            state["value"] = bool(current.get("cancel_requested"))
            state["at"] = now
        return bool(state["value"])

    return check


def _load_quality(item: dict) -> dict:
    try:
        return json.loads(item.get("source_quality_json") or "{}")
    except Exception:
        return {}


def _load_extra(item: dict) -> dict:
    try:
        data = json.loads(item.get("extra_json") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _looks_vfr(probe: VideoProbe) -> bool:
    v = probe.primary_video
    if not v or not v.average_frame_rate or not v.real_frame_rate:
        return False
    return abs(v.average_frame_rate - v.real_frame_rate) > max(0.5, v.average_frame_rate * 0.01)


def _unsupported_video_reason(probe: VideoProbe) -> str | None:
    if probe.attachment_stream_count > 0:
        return ErrorCodes.ATTACHMENT_UNSUPPORTED
    if probe.data_stream_count > 0:
        return ErrorCodes.DATA_STREAM_UNSUPPORTED
    if len(probe.video_streams) != 1:
        return ErrorCodes.VIDEO_STREAM_UNSUPPORTED
    if probe.is_dolby_vision:
        return ErrorCodes.DOLBY_VISION
    if _looks_vfr(probe):
        return ErrorCodes.VFR_UNSUPPORTED
    for a in probe.audio_streams:
        if (a.codec_name or "").lower() not in ALLOWED_AUDIO:
            return ErrorCodes.AUDIO_UNSUPPORTED
    for s in probe.subtitle_streams:
        if (s.codec_name or "").lower() not in ALLOWED_SUBTITLE:
            return ErrorCodes.SUBTITLE_UNSUPPORTED
    return None


def _video_metadata_unsupported_reason(probe: VideoProbe) -> str | None:
    """Detect stream tags FFmpeg's MP4 muxer cannot preserve.

    The muxer writes a single track ``name`` atom from the ``title`` metadata key
    and cannot write track ``title`` atoms or language-suffixed track names.
    """
    streams = [
        *probe.video_streams, *probe.audio_streams, *probe.subtitle_streams,
    ]
    for stream in streams:
        tags = {
            str(key).casefold(): str(value)
            for key, value in (stream.tags or {}).items()
            if str(value).strip()
        }
        suffixed = sorted(k for k in tags if k.startswith(("name-", "title-")))
        if suffixed:
            return (
                f"流 {stream.index} 含 MP4 无法保留的语言后缀轨道名："
                + ", ".join(suffixed)
            )
        if "title" in tags:
            if "name" in tags:
                return f"流 {stream.index} 同时含 name 与 title，MP4 仅能保存一个轨道名"
            return f"流 {stream.index} 含 MP4 无法保留的 title 标签"
    return None


def _analyze_item(store: JobStore, fs, tools: ToolSet, job: dict, item: dict,
                  exif_pool: exiftool.ExifToolPool | None = None,
                  hardware_capability: hardware.HardwareCapability | None = None,
                  cancel_check: Callable[[], bool] | None = None) -> bool:
    """Fill source quality + effective params. Return True when the item stays a candidate."""
    if cancel_check is not None and cancel_check():
        raise PreflightCancelled("预检已取消")
    mode = job["mode"]
    # F0 conflict: target and same-name backup already exist. Never overwrite.
    if item["backup_path"]:
        # Same-name video: the final path IS the source path; only the .orig backup
        # must be absent. (Different-container videos have no backup path.)
        if fs.exists(item["backup_path"]):
            _skip_item(store, item, ErrorCodes.ORIG_EXISTS, "同名视频的 .orig 备份已存在；不覆盖、保留源文件")
            return False
    elif fs.exists(item["final_output_path"]):
        _skip_item(store, item, ErrorCodes.TARGET_EXISTS, "目标输出文件已存在；不覆盖、不自动加序号，保留源文件")
        return False
    estimate_context: dict[str, Any] | None = None
    video_skip_message: str | None = None
    try:
        if mode == "image":
            info = mediaprobe.probe_image_info(item["original_path"])
            if info.animated:
                _skip_item(store, item, ErrorCodes.ANIMATED_UNSUPPORTED, "动态图片不参与当前图片转换")
                return False
            if (is_lossless_preset(job["preset"])
                    and item["kind"] != "JPEG"
                    and info.mode not in LOSSLESS_IMAGE_MODES):
                _skip_item(
                    store, item, ErrorCodes.LOSSLESS_UNSUPPORTED,
                    f"无损预设不支持源像素模式 {info.mode}，跳过并保留源文件",
                )
                return False
            signals = ImageQualitySignals(
                file_size_bytes=int(item["source_size"]), width=info.width, height=info.height,
                is_lossy=(item["kind"] == "JPEG"), format=info.format or item["kind"],
            )
            assessment = evaluate_image(signals)
            adaptive_on = bool(job["adaptive"])
            lossless_jpeg_adaptive = (
                adaptive_on and is_lossless_preset(job["preset"]) and item["kind"] == "JPEG"
            )
            source_detail_p75: float | None = None
            if lossless_jpeg_adaptive:
                try:
                    source_detail_p75 = mediaprobe.image_detail_score(item["original_path"])
                except (mediaprobe.ProbeError, OSError, ValueError):
                    source_detail_p75 = float("nan")
            source_jpeg_quality = info.jpeg_quality if lossless_jpeg_adaptive else None
            effective = compute_effective_image(
                int(job["baseline"]), assessment.tier, adaptive_on,
                source_jpeg_quality=source_jpeg_quality,
                source_detail_p75=source_detail_p75,
            )
            estimate_context = {
                "kind": item["kind"],
                "jpeg_quality": info.jpeg_quality,
            }
        else:
            probe = mediaprobe.probe_video(tools, item["original_path"])
            reason = _unsupported_video_reason(probe)
            if reason:
                _skip_item(store, item, reason, f"视频特性当前无法安全保留：{reason}")
                return False
            metadata_reason = _video_metadata_unsupported_reason(probe)
            if metadata_reason:
                _skip_item(store, item, ErrorCodes.VIDEO_METADATA_UNSUPPORTED,
                           f"视频流元数据无法安全保留：{metadata_reason}；跳过并保留源文件")
                return False
            signals = mediaprobe.video_quality_signals(probe)
            assessment = evaluate_video(signals)
            preset_key = str(job.get("preset") or "").strip().lower()
            adaptive_on = bool(job["adaptive"])
            effective = compute_effective_video(
                int(job["baseline"]), assessment.tier, adaptive_on
            )
            if is_lossless_preset(job["preset"]):
                v = probe.primary_video
                assert v is not None
                skip_code = video_lossless_skip_reason(
                    v.codec_name, v.pixel_format, v.bit_depth, assessment.bppf,
                    signals.bitrate_source in (BitrateSource.STREAM, BitrateSource.PACKET_ESTIMATE),
                )
                if skip_code == ErrorCodes.ALREADY_EFFICIENT:
                    _skip_item(store, item, ErrorCodes.ALREADY_EFFICIENT,
                               f"无损预设：源视频已是高效编码（{v.codec_name}），跳过并保留源文件")
                    return False
                if skip_code == ErrorCodes.LOSSLESS_UNSUPPORTED:
                    _skip_item(store, item, ErrorCodes.LOSSLESS_UNSUPPORTED,
                               f"无损预设无法无损保留源色彩格式（{v.pixel_format or '未知'}/"
                               f"{v.bit_depth}-bit），跳过并保留源文件")
                    return False
                if skip_code == ErrorCodes.SOURCE_ALREADY_GOOD:
                    _skip_item(store, item, ErrorCodes.SOURCE_ALREADY_GOOD,
                               f"无损预设：原档码率与质量已充足（bppf={assessment.bppf:.3f}），"
                               "继续转换收益较小，跳过并保留原档")
                    return False
            if str(job.get("video_encoder") or "software") == "hardware":
                hardware_skip = hardware.video_source_skip_reason(probe)
                if hardware_skip:
                    _skip_item(store, item, hardware_skip[0], hardware_skip[1])
                    return False
            if adaptive_on and preset_key in VIDEO_ADAPTIVE_PRESETS:
                decision = _run_video_quality_selection(
                    tools, job, item, probe, hardware_capability,
                    cancel_check=cancel_check,
                )
                selection_params = _video_selection_params(
                    decision, target_mode=preset_key
                )
                if decision.fallback:
                    fallback_code = decision.fallback_reason or "preview_failed"
                    fallback_text = (
                        decision.failed_reason or decision.reason or "未知原因"
                    )
                    effective = dataclasses.replace(
                        effective,
                        reason=(
                            f"源质量自适应试编码回退（{fallback_code}）：{fallback_text}；"
                            f"使用基线 CRF {int(job['baseline'])}"
                        ),
                        **selection_params,
                    )
                else:
                    selected_crf = int(decision.canonical_crf)
                    effective = dataclasses.replace(
                        effective,
                        effective=selected_crf,
                        reason=f"源质量自适应试编码：{decision.reason}",
                        **selection_params,
                    )
                    if decision.skipped and decision.skip_reason == ErrorCodes.LOW_GAIN:
                        video_skip_message = _video_low_gain_message(
                            decision, _job_min_saving_ratio(job, MediaMode.VIDEO)
                        )
            v = probe.primary_video
            source_size = int(item["source_size"])
            duration = probe.duration_seconds if probe.duration_seconds > 0 else None
            video_bps = signals.video_bitrate_bps
            passthrough_bytes = 0
            if (probe.total_bit_rate and video_bps
                    and probe.total_bit_rate > video_bps):
                passthrough_bytes = int(round(
                    source_size * (probe.total_bit_rate - video_bps) / probe.total_bit_rate
                ))
            else:
                audio_bps = sum(int(a.bit_rate) for a in probe.audio_streams if a.bit_rate)
                if duration and audio_bps:
                    passthrough_bytes = int(round(audio_bps * duration / 8.0))
            bppf_value = None
            if signals.bitrate_source in (BitrateSource.STREAM, BitrateSource.PACKET_ESTIMATE):
                bppf_value = assessment.bppf
            estimate_context = {
                "kind": item["kind"],
                "source_codec": (v.codec_name if v else "") or "",
                "bppf": bppf_value,
                "duration_seconds": duration or 0.0,
                "passthrough_bytes": max(0, min(source_size, passthrough_bytes)),
                "high_bit_depth": bool(v and (v.is_hdr or (v.bit_depth or 0) > 8)),
            }
    except (mediaprobe.ProbeError, OSError, ValueError) as exc:
        _skip_item(store, item, ErrorCodes.SOURCE_UNREADABLE, f"无法读取源文件信息：{exc}")
        return False

    extra: dict[str, Any] = {}
    if estimate_context is not None:
        extra["estimate"] = estimate_context
    if mode == "image":
        extra["metadata_unsupported"] = []
    if mode == "image" and tools.exiftool:
        try:
            meta = _read_metadata(tools, item["original_path"], exif_pool)
            unsupported = find_fields_unsupported_by_webp(meta)
        except (exiftool.ExifToolError, ValueError, OSError) as exc:
            _skip_item(store, item, ErrorCodes.METADATA_READ_FAILED,
                       f"无法读取图片元数据：{exc}")
            return False
        extra["metadata_unsupported"] = unsupported

    updates = {
        "source_tier": assessment.tier.value,
        "source_quality_json": _j(dataclasses.asdict(assessment)),
        "effective_params_json": _j(dataclasses.asdict(effective)),
    }
    if extra:
        updates["extra_json"] = _j(extra)
    store.update_item(item["id"], **updates)
    if video_skip_message is not None:
        _skip_item(store, item, ErrorCodes.LOW_GAIN, video_skip_message)
        return False
    return True


def _preset_risk_warning(job: dict) -> str | None:
    if is_lossless_preset(job.get("preset")):
        return None
    cleanup = normalize_cleanup(job.get("cleanup") or "after")
    if cleanup == "keep":
        return "当前预设不是无损预设：重新编码可能造成画质下降；当前保留原档，不会删除源文件。"
    if cleanup == "trash":
        trash_root = path_policy.get_trash_root(job.get("root_path") or "") or "A-trash"
        return (
            "当前预设不是无损预设：重新编码可能造成不可逆画质下降；原档将移入 "
            f"{trash_root} 回收站目录，清空回收站后不可恢复。"
        )
    return "当前预设不是无损预设：重新编码可能造成不可逆画质下降；清理会永久删除原档，删除后无法恢复。"


def _space_estimate_item(item: dict, mode: MediaMode, job: dict,
                         hardware_capability: hardware.HardwareCapability | None = None
                         ) -> SpaceEstimateItem:
    quality = _load_quality(item)
    metrics = quality.get("metrics") if isinstance(quality.get("metrics"), dict) else {}
    extra = _load_extra(item)
    estimate = extra.get("estimate") if isinstance(extra.get("estimate"), dict) else {}

    def _optional_float(value: Any) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _optional_int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    x265_preset = ""
    hardware_backend = ""
    if mode is MediaMode.VIDEO:
        if str(job.get("video_encoder") or "software") == "hardware":
            if hardware_capability is not None and hardware_capability.available:
                hardware_backend = str(hardware_capability.backend or "")
        else:
            x265_preset = _job_x265_preset(job)
    return SpaceEstimateItem(
        int(item["source_size"]),
        max(1, _load_effective(item)),
        mode,
        source_kind=str(estimate.get("kind") or item.get("kind") or ""),
        jpeg_quality=_optional_int(estimate.get("jpeg_quality")),
        source_codec=str(estimate.get("source_codec") or ""),
        bppf=_optional_float(estimate.get("bppf")),
        pixel_count=_optional_float(metrics.get("pixelCount")) or 0.0,
        fps=_optional_float(metrics.get("fps")),
        duration_seconds=_optional_float(estimate.get("duration_seconds")),
        passthrough_bytes=max(0, _optional_int(estimate.get("passthrough_bytes")) or 0),
        preset=str(job.get("preset") or ""),
        x265_preset=x265_preset,
        hardware_backend=hardware_backend,
        high_bit_depth=bool(estimate.get("high_bit_depth")),
    )


def _build_preflight(store: JobStore, fs, tools: ToolSet, job: dict, scan_skipped: dict,
                     scan_issues: list[str], reasons: list[str], warnings: list[str],
                     probe_result, hardware_capability: hardware.HardwareCapability | None = None) -> dict:
    items = store.get_items(job["id"])
    queued = [i for i in items if i["state"] == FileState.QUEUED.value]
    mode = mode_enum(job["mode"])
    estimate_items = [
        _space_estimate_item(i, mode, job, hardware_capability) for i in queued
    ]
    cleanup_mode = normalize_cleanup(job["cleanup"])
    estimate = SpaceEstimator.estimate(estimate_items, cleanup_enum(job["cleanup"]))
    free = fs.free_bytes(job["root_path"])
    if free is not None and estimate.peak_bytes > free:
        reasons.append(
            f"可用空间不足：按当前清理策略预计需要 {estimate.peak_bytes:,} 字节，"
            f"可用 {free:,} 字节，差额 {estimate.peak_bytes - free:,} 字节。"
        )
    if free is None:
        warnings.append("无法读取所选卷的可用空间，未执行空间检查。")
    if queued:
        warnings.append("根目录写/删探针只证明根目录当前权限；子目录和运行中写删仍由逐文件校验处理。")
    trash_root = None
    if cleanup_mode == "trash":
        trash_root = path_policy.get_trash_root(job["root_path"])
        if trash_root is None:
            reasons.append("回收站模式不支持磁盘根目录作为分析目录。")
        else:
            if fs.exists(trash_root):
                try:
                    entry = fs.entry(trash_root)
                    if (entry.is_symlink or entry.is_reparse
                            or fs.is_link_or_reparse(entry) or not entry.is_dir):
                        reasons.append(f"回收站路径已存在但不是普通目录：{trash_root}")
                except OSError as exc:
                    reasons.append(f"无法检查回收站路径：{trash_root}（{exc}）")
            if path_policy.is_within_or_equal(job["root_path"], trash_root):
                reasons.append("回收站目录不能位于分析目录内部。")
            warnings.append(
                f"回收站模式会把成功项原档移入 {trash_root}，不会立即释放磁盘空间；"
                "清空回收站后才会释放，且工具不会自动清空。"
            )
    risk_warning = _preset_risk_warning(job)
    if risk_warning:
        warnings.append(risk_warning)
    skipped_by_reason = dict(scan_skipped)
    skipped_item_groups: dict[str, dict] = {}
    for i in items:
        if i["state"] == FileState.SKIPPED.value and i.get("error_code"):
            code = str(i["error_code"])
            skipped_by_reason[code] = skipped_by_reason.get(code, 0) + 1
            group = skipped_item_groups.setdefault(code, {
                "reason_code": code,
                "label": skip_reason_label(code),
                "items": [],
                "truncated": False,
            })
            if len(group["items"]) < SKIPPED_GROUP_ITEM_LIMIT:
                group["items"].append({
                    "item_id": i["id"],
                    "relative_path": i["relative_path"],
                    "original_path": i["original_path"],
                    "error_code": code,
                    "error_message": i.get("error_message") or "",
                })
            else:
                group["truncated"] = True
    skipped_groups = []
    for code, count in skipped_by_reason.items():
        item_group = skipped_item_groups.get(code) or {}
        skipped_groups.append({
            "reason_code": code,
            "label": skip_reason_label(code),
            "count": int(count),
            "items": item_group.get("items", []),
            "truncated": bool(item_group.get("truncated", False)),
        })
    skipped_groups.sort(key=lambda g: (-g["count"], g["reason_code"]))
    if not queued and skipped_by_reason:
        summary = "，".join(
            f"{skip_reason_label(code)} {count}"
            for code, count in sorted(skipped_by_reason.items())
        )
        if is_lossless_preset(job.get("preset")):
            warnings.append(
                "无损预设未发现可继续压缩的候选（原档已合理压缩或已是高效编码）：" + summary
            )
        else:
            warnings.append("全部候选已跳过：" + summary)
    metadata_unsupported_all = []
    metadata_unsupported_field_counts: dict[str, int] = {}
    for i in queued:
        fields = _load_extra(i).get("metadata_unsupported") or []
        if fields:
            normalized_fields = sorted(str(f) for f in fields)
            for field in normalized_fields:
                metadata_unsupported_field_counts[field] = (
                    metadata_unsupported_field_counts.get(field, 0) + 1
                )
            metadata_unsupported_all.append({
                "item_id": i["id"],
                "relative_path": i["relative_path"],
                "fields": normalized_fields,
            })
    metadata_unsupported_all.sort(key=lambda e: e["relative_path"])
    metadata_unsupported_total = len(metadata_unsupported_all)
    # Extreme folders can contain thousands of files with incompatible metadata;
    # cap the detail list and expose aggregated field counts instead.
    metadata_unsupported_items = metadata_unsupported_all[:20]
    video_quality_selections_all = _collect_video_quality_selections(items)
    selected_video = [
        s for s in video_quality_selections_all if not s["fallback"] and not s["skipped"]
    ]
    skipped_video = [s for s in video_quality_selections_all if s["skipped"]]
    fallback_video = [s for s in video_quality_selections_all if s["fallback"]]
    video_quality_selection_total = len(video_quality_selections_all)
    video_quality_selections = video_quality_selections_all[
        :VIDEO_QUALITY_SELECTION_ITEM_LIMIT
    ]
    video_quality_selections_truncated = (
        video_quality_selection_total > VIDEO_QUALITY_SELECTION_ITEM_LIMIT
    )
    if selected_video:
        warnings.append(
            f"视频源质量自适应：{len(selected_video)} 个文件已用抽段试编码选择目标参数；"
            "预估体积与节省率为估算值，可能有误差。"
        )
    if skipped_video:
        warnings.append(
            f"视频源质量自适应：{len(skipped_video)} 个文件预估节省低于门槛"
            "（估算值，可能有误差），预检阶段已跳过并保留源文件。"
        )
    for entry in fallback_video[:5]:
        warnings.append(
            f"视频源质量自适应试编码回退：{entry['relative_path']}"
            f"（{entry['fallback_reason'] or 'preview_failed'}）；使用基线参数。"
        )
    if len(fallback_video) > 5:
        warnings.append(
            f"另有 {len(fallback_video) - 5} 个视频源质量自适应试编码回退，均已使用基线参数。"
        )
    if video_quality_selections_truncated:
        warnings.append(
            f"视频源质量自适应明细仅展示前 {len(video_quality_selections)} 个，"
            f"共 {video_quality_selection_total} 个；完整逐文件明细见逐文件有效参数与任务报告。"
        )
    cleanup_description = path_policy.cleanup_mode_description(cleanup_enum(job["cleanup"]))
    if trash_root:
        cleanup_description += f" 当前回收站目录：{trash_root}"
    return {
        "passed": len(reasons) == 0,
        "reasons": reasons,
        "warnings": warnings,
        "probe": result_to_dict(probe_result),
        "candidate_count": len(queued),
        "metadata_unsupported_count": metadata_unsupported_total,
        "metadata_unsupported_items": metadata_unsupported_items,
        "metadata_unsupported_field_counts": dict(
            sorted(metadata_unsupported_field_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "video_quality_selections": video_quality_selections,
        "video_quality_selection_count": video_quality_selection_total,
        "video_quality_selections_truncated": video_quality_selections_truncated,
        "video_quality_fallback_count": len(fallback_video),
        "video_quality_skipped_count": len(skipped_video),
        "allow_metadata_loss": bool(job.get("allow_metadata_loss")),
        "skipped_count": sum(1 for i in items if i["state"] == FileState.SKIPPED.value),
        "skipped_by_reason": skipped_by_reason,
        "skipped_groups": skipped_groups,
        "scan_issues": scan_issues[:50],
        "source_bytes": estimate.source_bytes,
        "estimated_output_bytes": estimate.estimated_output_bytes,
        "estimated_output_bytes_low": estimate.estimated_output_bytes_low,
        "estimated_output_bytes_high": estimate.estimated_output_bytes_high,
        "estimated_peak_bytes": estimate.peak_bytes,
        "available_free_bytes": free,
        "cleanup": job["cleanup"],
        "cleanup_name": path_policy.cleanup_mode_name(cleanup_enum(job["cleanup"])),
        "cleanup_description": cleanup_description,
        "cleanup_trash_root": trash_root,
        "trash_root": trash_root,
        "start_button_text": path_policy.start_button_text(cleanup_enum(job["cleanup"])),
        "preset": job["preset"],
        "min_saving_ratio": _job_min_saving_ratio(job, mode),
        "min_saving_percent": round(_job_min_saving_ratio(job, mode) * 100, 4),
        "preset_risk_warning": risk_warning,
        "adaptive": bool(job["adaptive"]),
        "baseline": int(job["baseline"]),
        "concurrency": int(job["concurrency"]),
        "x265_preset": _job_x265_preset(job),
        "video_encoder": job.get("video_encoder") or "software",
        "hardware": hardware_capability.to_dict() if hardware_capability else None,
        "mode": job["mode"],
    }


def _cancel_preflight_job(store: JobStore, job_id: str) -> None:
    """取消预检：标记任务/未开始项为 CANCELLED；预检从不产生输出、journal 或清理。"""
    try:
        for item in store.get_items(job_id):
            if item["state"] == FileState.QUEUED.value:
                store.update_item(
                    item["id"], state=FileState.CANCELLED.value,
                    error_code=ErrorCodes.CANCELLED, error_message="预检已取消",
                )
        store.update_job(
            job_id, status="CANCELLED", finished_at=utcnow(),
            error_message="预检已取消",
        )
    except Exception:
        LOGGER.exception("标记预检取消失败 job=%s", job_id)


def create_and_prepare(store: JobStore, fs, tools: ToolSet, root: str, mode: str = "image",
                       cleanup: str = "after", preset: str = DEFAULT_PRESET,
                       baseline: int | None = None, adaptive: bool = True, extract: bool = False,
                       concurrency: int | None = None, allow_metadata_loss: bool = True,
                       min_saving_ratio: float | None = None,
                       x265_preset: str | None = None,
                       video_encoder: str = "software",
                       progress_callback: Callable[[dict], None] | None = None,
                       cancel_check: Callable[[], bool] | None = None) -> dict:
    """Create a job, scan + analyse + preflight it, and return the job row.

    ``cancel_check`` 提供时会在扫描、逐文件分析（含视频源质量自适应试编码）与收尾
    阶段被轮询；取消后抛出 :class:`PreflightCancelled`，任务与未开始项标记为
    CANCELLED，临时预览目录清理，不产生输出、journal、清理或删除源文件。
    """
    mode = normalize_mode(mode)
    video_encoder = hardware.normalize_video_encoder(video_encoder)
    if video_encoder == hardware.VIDEO_ENCODER_HARDWARE and mode != "video":
        raise ValueError("硬件编码仅适用于视频任务")
    if concurrency is None:
        concurrency = default_concurrency(mode)
    if video_encoder == hardware.VIDEO_ENCODER_HARDWARE:
        concurrency = 1
    cleanup = normalize_cleanup(cleanup)
    baseline = baseline_for(mode, preset, baseline)
    validate_options(mode, preset, baseline, concurrency)
    x265_preset = resolve_x265_preset(preset, x265_preset)
    min_saving_ratio = low_gain_threshold(mode_enum(mode), min_saving_ratio)
    root = fs.normalize(root)
    if not fs.is_dir(root):
        raise ValueError(f"源目录不存在或不可访问：{root}")
    if cancel_check is not None and cancel_check():
        raise PreflightCancelled("预检已取消")

    job = store.create_job(root, mode, cleanup, preset, baseline, adaptive, extract, concurrency,
                           allow_metadata_loss=allow_metadata_loss,
                           min_saving_ratio=min_saving_ratio,
                           x265_preset=x265_preset,
                           video_encoder=video_encoder,
                           status="PREFLIGHTING")
    job_id = job["id"]
    # 同时响应调用方 cancel_check（Web 异步预检任务取消）与任务级
    # cancel_requested（/api/jobs/<id>/cancel、CLI cancel），与运行期取消语义一致。
    job_cancel_check = _cancel_requested_checker(store, job_id)

    def is_cancelled() -> bool:
        if cancel_check is not None and cancel_check():
            return True
        return bool(job_cancel_check())

    def check_cancel() -> None:
        if is_cancelled():
            raise PreflightCancelled("预检已取消")

    def emit(phase: str, completed: int, total: int, percent: float,
             current_path: str = "", message: str = "") -> None:
        if progress_callback is None:
            return
        try:
            progress_callback({
                "phase": phase,
                "completed": int(completed),
                "total": int(total),
                "percent": round(max(0.0, min(100.0, float(percent))), 1),
                "currentPath": current_path,
                "message": message,
            })
        except Exception:
            pass

    hw_capability: hardware.HardwareCapability | None = None
    try:
        check_cancel()
        emit("scan", 0, 0, 0.0, root, "开始扫描目录")
        scan = scan_tree(
            fs, root, MediaMode.IMAGE if mode == "image" else MediaMode.VIDEO,
            progress_callback=lambda count, path: emit(
                "scan", count, 0, 0.0, path, f"已扫描 {count} 项"
            ),
            cancel_check=is_cancelled,
        )
        check_cancel()
        store.add_items(job_id, scan.items)
        emit("scan", scan.scanned_entries, scan.scanned_entries, 15.0, root,
             f"扫描完成，共处理 {scan.scanned_entries} 项")
        # Analyze candidates. Conflict checks here intentionally happen before any encode.
        # ffprobe/Pillow/ExifTool reads are I/O-bound; always use bounded parallelism for
        # preflight (video conversion concurrency defaults to 1 but probes must not be serial).
        candidates = [it for it in store.get_items(job_id) if it["state"] == "QUEUED"]
        total_candidates = len(candidates)
        emit("analyze", 0, total_candidates, 20.0 if total_candidates else 90.0, "",
             "开始预检分析")
        if mode == "video" and video_encoder == hardware.VIDEO_ENCODER_HARDWARE:
            # 预检分析阶段源质量自适应试编码与最终转换共用同一硬件能力判定结果。
            hw_capability = hardware.detect_hardware(tools)
        cancelled_during_analyze = False
        if candidates:
            exif_pool = (
                exiftool.ExifToolPool(tools)
                if mode == "image" and tools.exiftool else None
            )
            analyze_workers = min(8, max(1, int(concurrency)))
            pool = ThreadPoolExecutor(max_workers=analyze_workers)
            try:
                def analyze_one(it):
                    try:
                        _analyze_item(
                            store, fs, tools, job, it, exif_pool,
                            hardware_capability=hw_capability,
                            cancel_check=is_cancelled,
                        )
                    except PreflightCancelled:
                        raise
                    except Exception as exc:
                        if is_cancelled():
                            raise PreflightCancelled("预检已取消") from exc
                        _fail_item(store, it, ErrorCodes.SOURCE_UNREADABLE, f"分析失败：{exc}")
                future_map = {pool.submit(analyze_one, it): it for it in candidates}
                for done_count, future in enumerate(as_completed(future_map), 1):
                    it = future_map[future]
                    try:
                        future.result()
                    except PreflightCancelled:
                        cancelled_during_analyze = True
                    except Exception as exc:
                        if is_cancelled():
                            cancelled_during_analyze = True
                        else:
                            _fail_item(
                                store, it, ErrorCodes.SOURCE_UNREADABLE,
                                f"分析失败：{exc}",
                            )
                    if cancelled_during_analyze or is_cancelled():
                        cancelled_during_analyze = True
                        for pending_future in future_map:
                            pending_future.cancel()
                        break
                    emit(
                        "analyze", done_count, total_candidates,
                        20.0 + 70.0 * done_count / total_candidates,
                        it.get("relative_path") or "",
                        f"已分析 {done_count}/{total_candidates}",
                    )
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
                if exif_pool is not None:
                    exif_pool.close()
        if cancelled_during_analyze:
            raise PreflightCancelled("预检已取消")
        check_cancel()
        emit("finalize", 0, 1, 92.0, "", "生成预检结果")

        reasons: list[str] = []
        warnings: list[str] = []
        missing = tools.missing()
        if missing:
            reasons.append("缺少必需工具：" + ", ".join(missing))
        else:
            from .tool_selftests import validate_tools
            reasons.extend(validate_tools(tools, mode))
        check_cancel()
        warnings.append("空间、数量均为估算，不是实际转换结果。")
        if len(scan.items) == 0:
            warnings.append("未找到可转换候选；任务仍可开始，结果将是全部跳过。")
        probe_result = probe_root(fs, root)
        if not probe_result.succeeded:
            reasons.append(probe_result.message)
        if mode == "video" and video_encoder == hardware.VIDEO_ENCODER_HARDWARE:
            if hw_capability is None:
                hw_capability = hardware.detect_hardware(tools)
            if not hw_capability.available:
                reasons.append(f"硬件加速不可用：{hw_capability.reason}")
            elif not hw_capability.conversion_ready:
                reasons.append(
                    "硬件加速暂不可用：硬件编解码转换后端尚未启用"
                    "（当前版本仅完成能力检测与选项配置）"
                )
            elif hw_capability.encode_ready:
                warnings.append("硬件编码输出体积通常大于 x265，可能更多触发 10% 低收益跳过。")
            else:
                warnings.append(
                    "当前硬件加速仅用于源视频硬件解码，编码仍使用软件 x265；输出规格与软件路径一致。"
                )
        preflight = _build_preflight(store, fs, tools, job, scan.skipped, scan.issues,
                                     reasons, warnings, probe_result, hw_capability)
        check_cancel()
        preflight_json = _j(preflight)
        store.update_job(job_id, preflight_json=preflight_json,
                         status="READY" if preflight["passed"] else "DRAFT",
                         error_message=None if preflight["passed"] else "；".join(reasons))
        emit("done", 1, 1, 100.0, "", "预检完成")
        return store.get_job(job_id) or {}
    except PreflightCancelled:
        _cancel_preflight_job(store, job_id)
        raise
    except ScanCancelled as exc:
        _cancel_preflight_job(store, job_id)
        raise PreflightCancelled("预检已取消") from exc
    except Exception as exc:
        store.update_job(job_id, status="DRAFT", error_message=f"预检失败：{exc}")
        raise


def _current_job(store: JobStore, job_id: str) -> dict:
    job = store.get_job(job_id)
    if job is None:
        raise ValueError(f"任务不存在：{job_id}")
    return job


def set_metadata_policy(store: JobStore, job_id: str, allow: bool) -> dict:
    job = store.get_job(job_id)
    if job is None:
        raise ValueError(f"任务不存在：{job_id}")
    if job.get("status") not in ("DRAFT", "READY"):
        raise ValueError("只有预检阶段（DRAFT/READY）的任务可以修改元数据许可")
    store.update_job(job_id, allow_metadata_loss=bool(allow))
    try:
        pf = json.loads(job.get("preflight_json") or "{}")
    except Exception:
        pf = {}
    if isinstance(pf, dict) and pf:
        pf["allow_metadata_loss"] = bool(allow)
        store.update_job(job_id, preflight_json=_j(pf))
    return store.get_job(job_id) or {}


def _cleanup_file(store: JobStore, fs, job: dict, item: dict) -> None:
    """F8: only the validated cleanupTargetPath may be deleted/moved, never finalOutputPath."""
    store.update_item(item["id"], state=FileState.CLEANING.value)
    journal_saved = False
    deleted = False
    moved = False
    trash_mode = normalize_cleanup(job["cleanup"]) == "trash"
    try:
        mode = normalize_mode(job["mode"])
        out = path_policy.get_output_paths(item["original_path"], mode_enum(mode))
        target = item["cleanup_target_path"]
        if not path_policy.paths_equal(out.cleanup_target_path, target):
            raise ValueError("清理目标与路径规则不一致，拒绝清理")
        if path_policy.paths_equal(target, item["final_output_path"]):
            raise ValueError("清理目标等于最终输出，拒绝清理")
        st = fs.entry(target)
        if st.is_dir:
            raise ValueError("清理目标不是文件，拒绝清理")
        if st.is_symlink or st.is_reparse or fs.is_link_or_reparse(st):
            raise ValueError("清理目标是符号链接 / reparse 点，拒绝清理")
        if st.size != int(item["source_size"]) or st.mtime_ns != int(item["source_mtime_ns"]):
            raise ValueError("源文件在预检后发生变化，拒绝清理")
        if not fs.exists(item["final_output_path"]):
            raise ValueError("最终输出不存在，拒绝清理")
        if item.get("output_size") is not None:
            final_st = fs.entry(item["final_output_path"])
            if final_st.size != int(item["output_size"]):
                raise ValueError("最终输出大小与提交记录不一致，拒绝清理")
        check = store.get_metadata_check(item["id"])
        if not check or not int(check["passed"]):
            raise ValueError("缺少通过的元数据复核记录，拒绝清理")
        if not item.get("output_digest") or check.get("output_digest") != item.get("output_digest"):
            raise ValueError("元数据复核记录的输出摘要与提交记录不一致，拒绝清理")
        if not item.get("source_digest") or check.get("source_digest") != item.get("source_digest"):
            raise ValueError("元数据复核记录的源摘要与源快照不一致，拒绝清理")
        final_digest, target_digest = _parallel([
            lambda: _sha256_file(item["final_output_path"]),
            lambda: _sha256_file(target),
        ])
        if final_digest != item["output_digest"]:
            raise ValueError("最终输出内容摘要与提交记录不一致，拒绝清理")
        if target_digest != item["source_digest"]:
            raise ValueError("清理目标内容摘要与源快照不一致，拒绝清理")
        trash_destination = None
        journal_payload: dict[str, Any] = {
            "cleanup_target_path": target, "final_output_path": item["final_output_path"],
        }
        if trash_mode:
            root = job["root_path"]
            rel = path_policy.trash_relative_path(root, target)
            trash_destination = fs.normalize(path_policy.get_trash_destination(root, rel))
            if path_policy.paths_equal(trash_destination, item["final_output_path"]):
                raise ValueError("回收站目标等于最终输出，拒绝移动")
            if path_policy.paths_equal(trash_destination, target):
                raise ValueError("回收站目标等于清理目标，拒绝移动")
            parent = path_policy.directory_of(trash_destination)
            if parent:
                fs.ensure_directory(parent)
            if fs.exists(trash_destination):
                raise FileExistsError(f"回收站目标已存在，拒绝覆盖：{trash_destination}")
            journal_payload.update({
                "move_to_trash": True,
                "trash_root": path_policy.get_trash_root(root),
                "trash_destination": trash_destination,
            })
        # F8 intent: persisted before the destructive syscall. Recovery can distinguish
        # "target missing because deleted/moved" from "cleanup never started".
        store.save_journal(
            item["id"], "cleanup", "F8_INTENT", int(item["source_size"]),
            int(item["source_mtime_ns"]), item.get("output_size"), item.get("output_digest"),
            journal_payload,
        )
        journal_saved = True
        if trash_mode:
            assert trash_destination is not None
            fs.rename_no_replace(target, trash_destination)
            moved = True
            if fs.exists(target) or not fs.exists(trash_destination):
                raise OSError("移入回收站后校验失败")
            dest_entry = fs.entry(trash_destination)
            if dest_entry.is_dir or dest_entry.size != int(item["source_size"]):
                raise OSError("回收站文件大小与源快照不一致")
            store.update_item(item["id"], state=FileState.CLEANED.value,
                              released_bytes=0, trash_path=trash_destination,
                              error_code=None, error_message=None)
            store.clear_journal(item["id"])
        else:
            fs.delete_file(target)
            deleted = True
            if fs.exists(target):
                raise OSError("删除后文件仍存在")
            store.update_item(item["id"], state=FileState.CLEANED.value,
                              released_bytes=int(item["source_size"]), error_code=None,
                              error_message=None)
            store.clear_journal(item["id"])
    except Exception as exc:
        LOGGER.warning("清理失败 job=%s item=%s path=%s: %s",
                       job.get("id"), item.get("id"), item.get("original_path"), exc)
        action = "移入回收站失败" if trash_mode else "删除源文件失败"
        store.update_item(item["id"], state=FileState.CLEANUP_FAILED.value,
                          error_code=ErrorCodes.CLEANUP_FAILED,
                          error_message=f"{action}；原件保留，输出仍在: {exc}"[:500])
        # If the delete/move never happened, this intent is not a recovery fact. If it
        # did happen but the state write failed, keep the journal for startup reconciliation.
        if journal_saved and not (deleted or moved):
            store.clear_journal(item["id"])


def _delete_temp(fs, path: str) -> None:
    try:
        if fs.exists(path):
            fs.delete_file(path)
    except OSError:
        pass


def _commit_temp_output(store: JobStore, fs, item: dict, temp: str,
                        out_size: int, out_digest: str) -> None:
    """Persist the F5 intent, then do the no-overwrite rename(s).

    For same-name videos the source is first moved to the .orig backup and the temp
    output takes its place. A persisted intent lets recovery tell whether both renames
    completed after a crash.
    """
    original = item["original_path"]
    final = item["final_output_path"]
    backup = item.get("backup_path")
    if backup:
        if fs.exists(backup):
            raise FileExistsError("同名视频的 .orig 备份已存在；不覆盖")
    elif fs.exists(final):
        raise FileExistsError("目标输出已存在；不覆盖")
    payload = {
        "original_path": original, "final_output_path": final,
        "backup_path": backup, "temp_path": temp,
    }
    store.save_journal(item["id"], "commit", "F5_INTENT", int(item["source_size"]),
                       int(item["source_mtime_ns"]), out_size, out_digest, payload)
    if backup:
        fs.rename_no_replace(original, backup)
        try:
            fs.rename_no_replace(temp, final)
        except Exception:
            try:
                fs.rename_no_replace(backup, original)
                store.clear_journal(item["id"])
            except OSError:
                pass
            raise
    else:
        fs.rename_no_replace(temp, final)
    store.update_item(item["id"], state=FileState.COMMITTED.value,
                      output_size=out_size, output_digest=out_digest)
    item["state"] = FileState.COMMITTED.value
    item["output_size"] = out_size
    item["output_digest"] = out_digest
    store.clear_journal(item["id"])


def _convert_item(store: JobStore, fs, tools: ToolSet, job: dict, item: dict,
                  exif_pool: exiftool.ExifToolPool | None = None) -> None:
    original = item["original_path"]
    mode = normalize_mode(job["mode"])
    temp = fs.normalize(path_policy.create_temp_path(original, uuid.uuid4()))
    try:
        st = fs.entry(original)
        if st.is_symlink or st.is_reparse:
            _fail_item(store, item, ErrorCodes.SOURCE_CHANGED, "源文件已变为符号链接 / reparse 点，保留原件")
            return
        if st.size != int(item["source_size"]) or st.mtime_ns != int(item["source_mtime_ns"]):
            _fail_item(store, item, ErrorCodes.SOURCE_CHANGED, "源文件在预检后发生变化，保留原件")
            return
        if mode == "image":
            source_digest, base_meta = _parallel([
                lambda: _sha256_file(original),
                lambda: _read_metadata(tools, original, exif_pool),
            ])
            source_probe = None
        else:
            source_digest, source_probe = _parallel([
                lambda: _sha256_file(original),
                lambda: mediaprobe.probe_video(tools, original),
            ])
            base_meta = None
        st2 = fs.entry(original)
        if (st2.is_symlink or st2.is_reparse
                or st2.size != int(item["source_size"])
                or st2.mtime_ns != int(item["source_mtime_ns"])):
            _fail_item(store, item, ErrorCodes.SOURCE_CHANGED, "源文件在预检后发生变化，保留原件")
            return
        item["source_digest"] = source_digest
        store.update_item(item["id"], state=FileState.ENCODING.value, source_digest=source_digest,
                          encode_progress=0)
        if mode == "image":
            _convert_image(store, fs, tools, job, item, temp, exif_pool=exif_pool,
                           base_meta=base_meta, source_digest=source_digest)
        else:
            _convert_video(store, fs, tools, job, item, temp,
                           source_probe=source_probe, source_digest=source_digest)
    except ToolCancelled:
        _delete_temp(fs, temp)
        _cancel_item(store, item)
    except Exception as exc:
        _delete_temp(fs, temp)
        if isinstance(exc, subprocess.TimeoutExpired):
            tail = _tool_output_text(exc.stderr).strip()
            message = f"ffmpeg 执行超时（超过 {exc.timeout} 秒）"
            if tail:
                message += "：" + tail[-300:]
        else:
            message = str(exc)
        _fail_item(store, item, ErrorCodes.ENCODE_FAILED, message)
    finally:
        if fs.exists(temp):
            _delete_temp(fs, temp)


def _jpeg_scan_data(path: str) -> bytes:
    """Return the JPEG bytes from the SOS marker onward (encoded image data)."""
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("不是 JPEG 文件")
    i = 2
    while i + 1 < len(data):
        if data[i] != 0xFF:
            raise ValueError("JPEG 段结构损坏")
        while i < len(data) and data[i] == 0xFF:
            i += 1
        if i >= len(data):
            break
        marker = data[i]
        i += 1
        if marker == 0xDA:
            return data[i - 2:]
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if i + 2 > len(data):
            raise ValueError("JPEG 段长度损坏")
        length = int.from_bytes(data[i:i + 2], "big")
        if length < 2 or i + length > len(data):
            raise ValueError("JPEG 段长度损坏")
        i += length
    raise ValueError("JPEG 缺少扫描数据")


def _consolidate_jpeg_metadata(tools: ToolSet, original: str, temp_source: str,
                               base_meta: str, ignored_fields: list[str],
                               exif_pool: exiftool.ExifToolPool | None) -> bool:
    """Rebuild a temp JPEG copy with single standard EXIF/XMP segments.

    cwebp keeps only the first EXIF/XMP APP1 marker with an exact header, while
    ExifTool merges duplicate and non-standard markers when reading the source.
    The copy keeps the original scan data byte-for-byte and is verified against the
    original metadata baseline before it may be used for encoding.
    """
    if not tools.exiftool:
        return False
    try:
        shutil.copyfile(original, temp_source)
        cleared = run_tool(tools.exiftool_cmd() + [
            "-overwrite_original", "-all=", "--", temp_source,
        ], 120)
        if cleared.returncode != 0:
            return False
        copied = run_tool(tools.exiftool_cmd() + [
            "-overwrite_original", "-tagsFromFile", original,
            "-all:all", "-unsafe", "-icc_profile", "--", temp_source,
        ], 120)
        if copied.returncode != 0:
            return False
        if _jpeg_scan_data(original) != _jpeg_scan_data(temp_source):
            return False
        copy_meta = _read_metadata(tools, temp_source, exif_pool)
        return compare_images(base_meta, copy_meta, ignored_fields=ignored_fields).passed
    except Exception:
        return False


def _bmp_to_png_temp(original: str, temp_png: str) -> str | None:
    """Decode a BMP with Pillow and store it as a lossless PNG intermediate."""
    from PIL import Image
    try:
        with Image.open(original) as im:
            if getattr(im, "is_animated", False):
                return "动态图片不参与当前图片转换"
            im.save(temp_png, format="PNG")
    except Exception as exc:
        return f"无法解码 BMP 源文件：{exc}"
    return None


def _webp_image_payload_digest(path: str) -> str:
    """Hash all non-metadata WebP chunks so metadata edits cannot touch pixels."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        header = f.read(12)
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
            raise ValueError("不是有效的 WebP 文件")
        metadata_chunks = {b"VP8X", b"EXIF", b"XMP ", b"XMP\0", b"ICCP"}
        while True:
            chunk_header = f.read(8)
            if not chunk_header:
                break
            if len(chunk_header) < 8:
                raise ValueError("WebP chunk 头损坏")
            fourcc = chunk_header[:4]
            size = int.from_bytes(chunk_header[4:8], "little")
            padded = size + (size & 1)
            if fourcc in metadata_chunks:
                f.seek(padded, 1)
                continue
            digest.update(fourcc)
            digest.update(size.to_bytes(8, "little"))
            remaining = size
            while remaining > 0:
                block = f.read(min(1024 * 1024, remaining))
                if not block:
                    raise ValueError("WebP chunk 数据截断")
                digest.update(block)
                remaining -= len(block)
            if size & 1:
                f.seek(1, 1)
    return digest.hexdigest()


def _repair_output_webp_metadata(tools: ToolSet, original: str, output_path: str,
                                 base_meta: str, ignored_fields: list[str],
                                 exif_pool: exiftool.ExifToolPool | None) -> bool:
    """Copy source metadata into a cwebp output that dropped PNG/TIFF EXIF/XMP."""
    if not tools.exiftool:
        return False
    try:
        before_digest = _webp_image_payload_digest(output_path)
        cleared = run_tool(tools.exiftool_cmd() + [
            "-overwrite_original", "-all=", "--", output_path,
        ], 120)
        if cleared.returncode != 0:
            return False
        copied = run_tool(tools.exiftool_cmd() + [
            "-overwrite_original", "-tagsFromFile", original,
            "-all:all", "-unsafe", "-icc_profile", "--", output_path,
        ], 120)
        if copied.returncode != 0:
            return False
        if _webp_image_payload_digest(output_path) != before_digest:
            return False
        repaired_meta = _read_metadata(tools, output_path, exif_pool)
        return compare_images(
            base_meta, repaired_meta, ignored_fields=ignored_fields
        ).passed
    except Exception as exc:
        LOGGER.warning("元数据写入 WebP 修复失败 (%s): %s", original, exc)
        return False


def _convert_image(store: JobStore, fs, tools: ToolSet, job: dict, item: dict, temp: str,
                   exif_pool: exiftool.ExifToolPool | None = None,
                   base_meta: str | None = None,
                   source_digest: str | None = None) -> None:
    original = item["original_path"]
    final = item["final_output_path"]
    source_size = int(item["source_size"])
    kind = str(item["kind"] or "").upper()
    effective = _load_effective(item)
    if base_meta is None:
        base_meta = _read_metadata(tools, original, exif_pool)
    if source_digest is not None:
        item["source_digest"] = source_digest
    current = find_fields_unsupported_by_webp(base_meta)
    ignored_fields: list[str] = []
    if current:
        if not bool(job.get("allow_metadata_loss")):
            _skip_item(store, item, ErrorCodes.METADATA_UNSUPPORTED,
                       "WebP 无法保留以下元数据：" + ", ".join(current[:12]))
            return
        pre_fields = _load_extra(item).get("metadata_unsupported") or []
        unapproved = sorted(set(current) - set(pre_fields))
        if unapproved:
            _fail_item(store, item, ErrorCodes.METADATA_UNSUPPORTED,
                       "预检未许可的 WebP 不兼容元数据：" + ", ".join(unapproved[:12]))
            return
        ignored_fields = sorted(current)
    lossless_webp = is_lossless_preset(job["preset"]) and kind != "JPEG"

    def encode_to_temp(source_path: str) -> str | None:
        # Write WebP via stdout + Python so cwebp never has to open an output path
        # itself (Windows encoded paths / forward-slash temp paths were brittle).
        args = _image_encode_args(tools, source_path, "-", kind, job["preset"], effective)
        r = run_tool_bytes(args, 600)
        err_text = (r.stderr or b"").decode("utf-8", "replace")
        store.add_attempt(
            item["id"], "cwebp", _j(args[1:]), r.returncode, err_text[-2000:], effective,
            len(r.stdout) if r.returncode == 0 and r.stdout else None,
        )
        if r.returncode != 0 or not r.stdout:
            return err_text.strip() or "cwebp 失败"
        try:
            with open(temp, "wb") as f:
                f.write(r.stdout)
        except OSError as exc:
            return f"无法写入临时输出（{temp}）：{exc}"
        if not fs.exists(temp):
            return "cwebp 输出临时文件不存在"
        return None

    def read_output() -> tuple[str, Any, str, Any]:
        return tuple(_parallel([
            lambda: _read_metadata(tools, temp, exif_pool),
            lambda: mediaprobe.probe_image_size(temp),
            lambda: _sha256_file(temp),
            lambda: fs.entry(temp),
        ]))

    encode_source = original
    bmp_temp: str | None = None
    try:
        if kind == "BMP":
            # cwebp has no BMP decoder; use a lossless PNG intermediate.
            bmp_temp = fs.normalize(path_policy.create_temp_path(original, uuid.uuid4()))
            bmp_error = _bmp_to_png_temp(original, bmp_temp)
            if bmp_error:
                _fail_item(store, item, ErrorCodes.ENCODE_FAILED, bmp_error[:500])
                return
            encode_source = bmp_temp
        encode_error = encode_to_temp(encode_source)
        if encode_error:
            _fail_item(store, item, ErrorCodes.ENCODE_FAILED, encode_error[:500])
            return
        if lossless_webp:
            try:
                _verify_lossless_webp_pixels(original, temp)
            except Exception as exc:
                _fail_item(store, item, ErrorCodes.OUTPUT_MISMATCH, str(exc)[:500])
                return
        store.update_item(item["id"], state=FileState.VERIFYING.value)
        out_meta, probe_result, out_digest, out_entry = read_output()
        cmp = compare_images(base_meta, out_meta, ignored_fields=ignored_fields)
        if not cmp.passed and cmp.missing_fields and kind == "JPEG":
            retry_source = fs.normalize(path_policy.create_temp_path(original, uuid.uuid4()))
            try:
                if _consolidate_jpeg_metadata(
                    tools, original, retry_source, base_meta, ignored_fields, exif_pool
                ):
                    if encode_to_temp(retry_source) is None:
                        out_meta, probe_result, out_digest, out_entry = read_output()
                        cmp = compare_images(base_meta, out_meta, ignored_fields=ignored_fields)
            finally:
                _delete_temp(fs, retry_source)
        if (not cmp.passed and cmp.missing_fields
                and _repair_output_webp_metadata(
                    tools, original, temp, base_meta, ignored_fields, exif_pool
                )):
            out_meta, probe_result, out_digest, out_entry = read_output()
            cmp = compare_images(base_meta, out_meta, ignored_fields=ignored_fields)
        if not cmp.passed:
            _fail_item(store, item, ErrorCodes.METADATA_MISMATCH,
                       "元数据校验失败：" + cmp.summary[:300])
            return
    finally:
        if bmp_temp:
            _delete_temp(fs, bmp_temp)
    src_q = _load_quality(item)
    expected = (src_q.get("metrics") or {})
    w, h, _, _ = probe_result
    if expected.get("width") and (w != int(expected["width"]) or h != int(expected["height"])):
        _fail_item(store, item, ErrorCodes.OUTPUT_MISMATCH, "输出尺寸与源图不一致")
        return
    out_size = int(out_entry.size)
    store.save_metadata_check(item["id"], passed=True, missing_fields=list(cmp.missing_fields),
                              changed_fields=list(cmp.changed_fields),
                              ignored_fields=ignored_fields,
                              source_digest=item.get("source_digest"), output_digest=out_digest)
    min_saving = _job_min_saving_ratio(job, MediaMode.IMAGE)
    if not meets_low_gain_threshold(MediaMode.IMAGE, source_size, out_size, min_saving):
        _skip_item(store, item, ErrorCodes.LOW_GAIN,
                   f"图片节省不足 {min_saving * 100:g}%，跳过并保留源文件")
        return
    if fs.exists(final):
        _fail_item(store, item, ErrorCodes.TARGET_EXISTS, "提交时目标输出已存在；不覆盖")
        return
    store.update_item(item["id"], state=FileState.COMMITTING.value, output_size=out_size,
                      output_digest=out_digest)
    _commit_temp_output(store, fs, item, temp, out_size, out_digest)
    if normalize_cleanup(job["cleanup"]) == "oncommit":
        _cleanup_file(store, fs, job, item)


def _stream_name_metadata_args(probe: VideoProbe) -> list[str]:
    """Map stream ``name`` tags to ``title`` so the MP4 muxer writes track ``name`` atoms.

    The MOV/MP4 muxer writes the track ``name`` atom from the stream metadata key
    ``title``, while the demuxer exposes that atom as the stream tag ``name``.
    Sources with a stream ``title`` or language-suffixed track names are skipped at
    preflight because MP4 cannot carry them.
    """
    args: list[str] = []
    streams = [*probe.video_streams, *probe.audio_streams, *probe.subtitle_streams]
    for stream in streams:
        tags = {
            str(key).casefold(): str(value)
            for key, value in (stream.tags or {}).items()
            if str(value).strip()
        }
        if "title" in tags or any(
            key.startswith(("name-", "title-")) for key in tags
        ):
            continue
        name = tags.get("name")
        if name:
            args += [f"-metadata:s:{stream.index}", f"title={name}"]
    return args


def _persisted_hardware_native_params(
    effective_params: dict,
    hardware_backend: str | None,
) -> tuple[str | None, int | None]:
    """读取预检持久化的硬件原生质量参数，后端不匹配/旧任务时返回 (None, None)。

    旧任务或 low_quality/custom/adaptive off/回退路径没有原生字段；若预检选中的
    后端与当前正式编码后端不一致（例如跨设备恢复任务），同样忽略原生值，由
    调用方按当前后端从有效 CRF 重新映射，避免把另一种后端的分值直接套用。
    """
    if not hardware_backend:
        return None, None
    selected_backend = effective_params.get("video_backend")
    if selected_backend not in (None, "", hardware_backend):
        return None, None
    raw_value = effective_params.get("video_native_value")
    if raw_value is None or isinstance(raw_value, bool):
        return None, None
    try:
        hardware_native_value = int(raw_value)
    except (TypeError, ValueError):
        return None, None
    raw_mode = effective_params.get("video_native_mode")
    hardware_native_mode = str(raw_mode) if raw_mode else None
    return hardware_native_mode, hardware_native_value


def _persisted_nvenc_tune(
    effective_params: dict,
    hardware_backend: str | None,
) -> str | None:
    """读取预检持久化的 NVENC tune，后端不匹配/旧任务/非法值时返回 None。

    预检试编码与最终整片应使用同一 ``-tune`` 参数；仅当持久化值属于已知有效值
    （``hq`` / ``uhq``）且预检后端与当前编码后端一致时采用，否则由调用方重新探测。
    """
    if hardware_backend != "nvenc":
        return None
    selected_backend = effective_params.get("video_backend")
    if selected_backend not in (None, "", "nvenc"):
        return None
    raw = effective_params.get("video_nvenc_tune")
    if not isinstance(raw, str):
        return None
    value = raw.strip().lower()
    if value not in ("hq", "uhq"):
        return None
    return value


def _resolve_hardware_quality_value(
    backend: str,
    effective: int,
    native_mode: str | None,
    native_value: int | None,
) -> int:
    """解析硬件编码质量参数：显式原生值优先，否则按旧映射从有效 CRF 推导。"""
    if backend == "nvenc":
        expected_mode, low, high = "cq", 1, 51
    elif backend == "videotoolbox":
        expected_mode, low, high = "q:v", 1, 100
    else:
        raise ValueError(f"不支持的硬件编码后端：{backend}")
    if native_value is None:
        return int(hardware.hardware_quality_params(backend, effective)["value"])
    mode = str(native_mode or expected_mode).strip().lower()
    if mode != expected_mode:
        raise ValueError(
            f"硬件编码 {backend} 需要原生模式 {expected_mode}，收到 {native_mode!r}"
        )
    if isinstance(native_value, bool):
        raise ValueError("硬件编码原生质量参数必须是整数")
    try:
        value = int(native_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("硬件编码原生质量参数必须是整数") from exc
    if not low <= value <= high:
        raise ValueError(f"硬件编码原生质量参数超出范围：{value}")
    return value


def _video_encode_args(tools: ToolSet, source: str, temp: str, probe: VideoProbe,
                       effective: int, preset: str, *, x265_preset: str | None = None,
                       progress: bool = False, hardware_decode: str | None = None,
                       hardware_backend: str | None = None,
                       nvenc_tune: str | None = None,
                       hardware_native_mode: str | None = None,
                       hardware_native_value: int | None = None) -> list[str]:
    v = probe.primary_video
    if not v:
        raise ValueError("视频没有视频流")
    hdr = v.is_hdr
    pix_fmt = "yuv420p10le" if (hdr or v.bit_depth > 8) else "yuv420p"
    x265_preset = x265_preset or resolve_x265_preset(preset, None)
    args = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if progress:
        args += ["-progress", "pipe:1"]
    if hardware_decode:
        args += ["-hwaccel", hardware_decode]
    args += ["-noautorotate", "-i", source, "-map", "0", "-map_metadata", "0", "-map_chapters", "0"]
    args += _stream_name_metadata_args(probe)
    args += video_quality._range_filter_args(v)
    if hardware_backend:
        quality_value = _resolve_hardware_quality_value(
            hardware_backend, effective, hardware_native_mode, hardware_native_value
        )
        if hardware_backend == "nvenc":
            args += ["-c:v", "hevc_nvenc", "-profile:v", "main", "-preset", "p7",
                     "-tune", nvenc_tune or "uhq", "-rc", "vbr",
                     "-cq", str(quality_value), "-b:v", "0", "-pix_fmt", "yuv420p"]
        elif hardware_backend == "videotoolbox":
            args += ["-c:v", "hevc_videotoolbox", "-profile:v", "main",
                     "-q:v", str(quality_value), "-b:v", "0",
                     "-allow_sw", "0", "-realtime", "0", "-prio_speed", "0",
                     "-pix_fmt", "yuv420p"]
        else:
            raise ValueError(f"不支持的硬件编码后端：{hardware_backend}")
    else:
        args += ["-c:v", "libx265", "-preset", x265_preset, "-crf", str(effective),
                 "-pix_fmt", pix_fmt]
    args += ["-tag:v", "hvc1", "-movflags", "+faststart",
             "-c:a", "copy", "-c:s", "copy", "-max_muxing_queue_size", "4096",
             "-fps_mode", "passthrough"]
    args += video_quality._color_args(v)
    if not hardware_backend:
        args += ["-x265-params", "hdr10=1:repeat-headers=1:log-level=error" if hdr else "log-level=error"]
    args += ["-f", "mp4", temp]
    return args


def _convert_video(store: JobStore, fs, tools: ToolSet, job: dict, item: dict, temp: str,
                   source_probe: VideoProbe | None = None,
                   source_digest: str | None = None) -> None:
    hardware_decode: str | None = None
    hardware_backend: str | None = None
    nvenc_tune_value: str | None = None
    encoder_name = "libx265"
    if str(job.get("video_encoder") or "software") == "hardware":
        capability = hardware.detect_hardware(tools)
        if not capability.available:
            _fail_item(store, item, ErrorCodes.ENCODE_FAILED,
                       f"硬件加速不可用：{capability.reason}；拒绝回退软件编码")
            return
        if not capability.conversion_ready or not capability.hwaccel:
            _fail_item(store, item, ErrorCodes.ENCODE_FAILED,
                       "硬件编解码转换后端尚未启用，拒绝回退软件编码")
            return
        if not capability.encode_ready or not capability.encoder_name:
            _fail_item(store, item, ErrorCodes.ENCODE_FAILED,
                       "硬件编码后端尚未启用，拒绝回退软件编码")
            return
        hardware_decode = capability.hwaccel
        hardware_backend = capability.backend
        encoder_name = capability.encoder_name
    original = item["original_path"]
    final = item["final_output_path"]
    backup = item.get("backup_path")
    source_size = int(item["source_size"])
    effective_params = _load_effective_params(item)
    effective = _load_effective(item)
    if hardware_backend == "nvenc":
        nvenc_tune_value = _persisted_nvenc_tune(effective_params, hardware_backend)
        if nvenc_tune_value is None:
            nvenc_tune_value = hardware.nvenc_tune(tools)
    # v10：预检试编码选中的硬件原生参数直接沿用，避免二次映射偏差；旧任务或
    # 自定义/低质量/自适应关闭/回退路径没有原生字段时继续使用映射。
    hardware_native_mode, hardware_native_value = _persisted_hardware_native_params(
        effective_params, hardware_backend
    )
    if source_digest is not None:
        item["source_digest"] = source_digest
    if source_probe is None:
        source_probe = mediaprobe.probe_video(tools, original)
    reason = _unsupported_video_reason(source_probe)
    if reason:
        _skip_item(store, item, reason, "视频特性不支持")
        return
    metadata_reason = _video_metadata_unsupported_reason(source_probe)
    if metadata_reason:
        _skip_item(store, item, ErrorCodes.VIDEO_METADATA_UNSUPPORTED,
                   f"视频流元数据无法安全保留：{metadata_reason}；跳过并保留源文件")
        return
    args = _video_encode_args(tools, original, temp, source_probe, effective, job["preset"],
                              x265_preset=_job_x265_preset(job), progress=True,
                              hardware_decode=hardware_decode,
                              hardware_backend=hardware_backend,
                              nvenc_tune=nvenc_tune_value,
                              hardware_native_mode=hardware_native_mode,
                              hardware_native_value=hardware_native_value)
    started_at = utcnow()
    cancel_check = _cancel_requested_checker(store, job["id"])
    min_saving = _job_min_saving_ratio(job, MediaMode.VIDEO)
    early_stop = _LowGainEarlyStop(
        temp, source_size, source_probe.duration_seconds, min_saving,
    )

    def run_encode():
        return run_tool_progress(
            args, VIDEO_ENCODE_TIMEOUT_SECONDS,
            on_progress=_video_progress_callback(
                store, item["id"], source_probe.duration_seconds, early_stop=early_stop,
            ),
            cancel_check=cancel_check,
            stop_check=early_stop.should_stop,
        )

    try:
        if hardware_backend:
            with hardware.hardware_encode_lock():
                r = run_encode()
        else:
            r = run_encode()
    except ToolCancelled as exc:
        store.add_attempt(item["id"], encoder_name, _j(args[1:]), None,
                          _tool_output_text(exc.stderr)[-2000:], effective, None,
                          started_at=started_at)
        raise
    except ToolStopped as exc:
        store.add_attempt(item["id"], encoder_name, _j(args[1:]), None,
                          _tool_output_text(exc.stderr)[-2000:], effective,
                          early_stop.observed_size or None, started_at=started_at)
        _delete_temp(fs, temp)
        _skip_item(store, item, ErrorCodes.LOW_GAIN,
                   early_stop.stop_message or "编码中途预估节省不足，提前停止并保留源文件")
        return
    except subprocess.TimeoutExpired as exc:
        stderr_tail = _tool_output_text(exc.stderr)[-2000:]
        store.add_attempt(item["id"], encoder_name, _j(args[1:]), None, stderr_tail,
                          effective, None, started_at=started_at)
        detail = stderr_tail.strip()
        message = (f"ffmpeg 编码超时（超过 {int(VIDEO_ENCODE_TIMEOUT_SECONDS)} 秒）"
                   + (f"：{detail[-300:]}" if detail
                      else "；可尝试更快的视频编码速度 preset 或拆分任务"))
        _fail_item(store, item, ErrorCodes.ENCODE_FAILED, message)
        return
    store.add_attempt(item["id"], encoder_name, _j(args[1:]), r.returncode, (r.stderr or "")[-2000:],
                      effective, os.path.getsize(temp) if os.path.isfile(temp) else None,
                      started_at=started_at)
    if r.returncode != 0 or not fs.exists(temp):
        _fail_item(store, item, ErrorCodes.ENCODE_FAILED, (r.stderr or "ffmpeg 失败")[:500])
        return
    store.update_item(item["id"], state=FileState.VERIFYING.value)

    def probe_out():
        try:
            return mediaprobe.probe_video(tools, temp)
        except Exception as exc:  # surfaced after decode status is checked
            return exc

    dec, out_probe, out_digest, out_entry = _parallel([
        lambda: run_tool_progress(
            [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror",
             "-nostdin", "-i", temp, "-f", "null", "-"],
            1800, cancel_check=cancel_check,
        ),
        probe_out,
        lambda: _sha256_file(temp),
        lambda: fs.entry(temp),
    ])
    if dec.returncode != 0 or (dec.stderr or "").strip():
        _fail_item(store, item, ErrorCodes.DECODE_FAILED, "输出解码校验失败：" + (dec.stderr or "")[:500])
        return
    if isinstance(out_probe, BaseException):
        raise out_probe
    cmp = compare_videos(source_probe, out_probe)
    if not cmp.passed:
        _fail_item(store, item, ErrorCodes.METADATA_MISMATCH, "视频元数据校验失败：" + cmp.summary[:300])
        return
    out_size = int(out_entry.size)
    store.save_metadata_check(item["id"], passed=True, missing_fields=list(cmp.missing_fields),
                              changed_fields=list(cmp.changed_fields),
                              source_digest=item.get("source_digest"), output_digest=out_digest)
    if not meets_low_gain_threshold(MediaMode.VIDEO, source_size, out_size, min_saving):
        _skip_item(store, item, ErrorCodes.LOW_GAIN,
                   f"视频节省不足 {min_saving * 100:g}%，跳过并保留源文件")
        return
    store.update_item(item["id"], state=FileState.COMMITTING.value, output_size=out_size,
                      output_digest=out_digest)
    _commit_temp_output(store, fs, item, temp, out_size, out_digest)
    if normalize_cleanup(job["cleanup"]) == "oncommit":
        _cleanup_file(store, fs, job, item)


def _cleanup_phase(store: JobStore, fs, tools: ToolSet, job: dict) -> None:
    """AfterConversion/Trash: conversions are drained, now verify and clean committed files."""
    if normalize_cleanup(job["cleanup"]) not in ("after", "trash"):
        return
    todo = [i for i in store.get_items(job["id"]) if i["state"] == FileState.COMMITTED.value]
    if not todo:
        return
    store.update_job(job["id"], status="CLEANING")
    job_id = job["id"]
    LOGGER.info("清理阶段开始 job=%s cleanup=%s pending=%d", job_id, job["cleanup"], len(todo))

    def cleanup_one(it: dict) -> None:
        try:
            current = store.get_job(job_id) or {}
            if current.get("cancel_requested") or current.get("pause_requested"):
                return
            LOGGER.info("F8 清理开始 job=%s item=%s target=%s", job_id, it.get("id"),
                        it.get("cleanup_target_path"))
            _cleanup_file(store, fs, job, it)
            LOGGER.info("F8 清理结束 job=%s item=%s", job_id, it.get("id"))
        except Exception as exc:
            LOGGER.exception("清理线程异常 job=%s item=%s path=%s: %s",
                             job_id, it.get("id"), it.get("original_path"), exc)
            raise

    # Cleanup is dominated by filesystem checks; a small pool is plenty.
    try:
        with ThreadPoolExecutor(max_workers=min(4, max(1, int(job["concurrency"])))) as pool:
            list(pool.map(cleanup_one, todo))
    except Exception as exc:
        LOGGER.exception("清理阶段异常中止 job=%s: %s", job_id, exc)
        raise
    LOGGER.info("清理阶段结束 job=%s", job_id)


def run_job(store: JobStore, fs, tools: ToolSet, job_id: str) -> dict:
    """Run a job under cross-process job + root-directory locks."""
    with acquire_job_lock(store.db_path, job_id):
        job = _current_job(store, job_id)
        if job["status"] in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED"):
            return job
        root_lock = acquire_root_lock(store.db_path, job["root_path"])
        try:
            LOGGER.info("任务开始 job=%s root=%s mode=%s cleanup=%s preset=%s concurrency=%s",
                        job_id, job["root_path"], job["mode"], job["cleanup"],
                        job["preset"], job["concurrency"])
            try:
                result = _run_job_locked(store, fs, tools, job_id)
                LOGGER.info("任务结束 job=%s status=%s", job_id, result.get("status"))
                return result
            except Exception:
                LOGGER.exception("任务运行异常 job=%s", job_id)
                raise
        finally:
            root_lock.release()


def _run_job_locked(store: JobStore, fs, tools: ToolSet, job_id: str) -> dict:
    """Run all queued files in a job using a bounded scheduler, then finalize."""
    job = _current_job(store, job_id)
    if job["status"] in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED"):
        return job
    pf = json.loads(job.get("preflight_json") or "{}")
    if not pf.get("passed"):
        raise ValueError("预检尚未通过，不能开始")
    store.update_job(job_id, status="RUNNING", started_at=job.get("started_at") or utcnow(),
                     finished_at=None)
    items = store.get_items(job_id)
    pending = [i for i in items if i["state"] == FileState.QUEUED.value]
    max_workers = max(1, min(16, int(job["concurrency"])))
    active: dict = {}
    stop_reason: str | None = None
    exif_pool = (
        exiftool.ExifToolPool(tools)
        if job["mode"] == "image" and tools.exiftool else None
    )
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            while True:
                job = _current_job(store, job_id)
                if job["cancel_requested"]:
                    stop_reason = "cancel"
                elif job["pause_requested"]:
                    stop_reason = "pause"
                if stop_reason:
                    if stop_reason == "cancel":
                        for it in pending:
                            store.update_item(it["id"], state=FileState.CANCELLED.value,
                                              error_code=ErrorCodes.CANCELLED, error_message="用户已取消")
                        pending = []
                    for fut in list(active):
                        try:
                            fut.result()
                        except Exception:
                            pass
                    active.clear()
                    break
                while pending and len(active) < max_workers:
                    it = pending.pop(0)
                    active[pool.submit(_convert_item, store, fs, tools, job, it, exif_pool)] = it
                if not active and not pending:
                    break
                done, _ = wait(list(active), timeout=0.25, return_when=FIRST_COMPLETED)
                for fut in done:
                    active.pop(fut, None)
                    try:
                        fut.result()
                    except Exception:
                        pass
            if stop_reason is None:
                _cleanup_phase(store, fs, tools, job)
    except Exception as exc:
        LOGGER.exception("任务执行阶段异常 job=%s: %s", job_id, exc)
        store.update_job(job_id, error_message=f"运行失败：{exc}")
    finally:
        if exif_pool is not None:
            exif_pool.close()

    job = _current_job(store, job_id)
    if stop_reason == "cancel" or job["cancel_requested"]:
        store.update_job(job_id, status="CANCELLED", finished_at=utcnow())
        _write_report_safely(store, job_id)
        return _current_job(store, job_id)
    if job["pause_requested"] or stop_reason == "pause":
        store.update_job(job_id, status="PAUSED")
        return _current_job(store, job_id)

    final_states = []
    for i in store.get_items(job_id):
        try:
            final_states.append(FileState(i["state"]))
        except ValueError:
            pass
    terminal = determine_terminal(final_states, False, True)
    if terminal is None:
        store.update_job(job_id, status="FAILED", finished_at=utcnow(),
                         error_message="任务没有可以判定的终态")
    else:
        store.update_job(job_id, status=terminal.value, finished_at=utcnow())
    _write_report_safely(store, job_id)
    return _current_job(store, job_id)


def _write_report_safely(store: JobStore, job_id: str) -> None:
    try:
        from .report import write_report
        write_report(store, job_id)
    except Exception as exc:  # report must never turn a safe result into an unsafe failure
        LOGGER.exception("报告生成失败 job=%s: %s", job_id, exc)
        job = store.get_job(job_id)
        prior = (job or {}).get("error_message") or ""
        store.update_job(job_id, error_message=(prior + "；报告生成失败：" + str(exc)).strip("；")[:1000])


def run_jobs(store: JobStore, fs, tools: ToolSet, job_ids: list[str], parallel: int = 2) -> list[dict]:
    """Run several independent jobs with bounded task-level parallelism.

    Each job still uses its own run_job lock and its own per-file concurrency snapshot.
    A PAUSED job in the list is explicitly resumed (pause flag cleared), matching the old
    CLI run-jobs semantics.
    """
    ids: list[str] = []
    for jid in job_ids:
        if jid not in ids:
            ids.append(jid)
    results: dict[str, dict] = {}
    valid: list[str] = []
    for jid in ids:
        job = store.get_job(jid)
        if job is None:
            results[jid] = {"jobId": jid, "error": "任务不存在"}
            continue
        if job["status"] == "PAUSED":
            store.set_pause(jid, False)
        valid.append(jid)

    def one(jid: str) -> tuple[str, dict]:
        try:
            out = run_job(store, fs, tools, jid)
            return jid, {"jobId": jid, "status": out["status"], "counts": store.counts(jid)}
        except Exception as exc:
            return jid, {"jobId": jid, "error": str(exc),
                         "lock_error": isinstance(exc, JobLockError)}

    if valid:
        with ThreadPoolExecutor(max_workers=max(1, min(16, int(parallel)))) as pool:
            for jid, result in pool.map(one, valid):
                results[jid] = result
    return [results[jid] for jid in ids]


def retry_cleanup(store: JobStore, fs, tools: ToolSet, job_id: str) -> dict:
    """Old CLI semantics: only CLEANUP_FAILED items of an uncancelled PARTIAL job.

    No re-encoding happens. F8 re-verifies every precondition for each retried item.
    """
    with acquire_job_lock(store.db_path, job_id):
        job = store.get_job(job_id)
        if job is None:
            raise ValueError(f"任务不存在：{job_id}")
        if job["status"] != "PARTIAL" or normalize_cleanup(job["cleanup"]) == "keep":
            raise ValueError("只有未取消且使用清理策略的 PARTIAL 任务才允许重试清理")
        failed = [i for i in store.get_items(job_id) if i["state"] == FileState.CLEANUP_FAILED.value]
        if not failed:
            return job
        for it in failed:
            store.update_item(it["id"], state=FileState.CLEANUP_PENDING.value,
                              error_code=None, error_message=None)
        store.update_job(job_id, status="CLEANING", finished_at=None, error_message=None)
        job = store.get_job(job_id)
        for it in store.get_items(job_id):
            if it["state"] == FileState.CLEANUP_PENDING.value:
                _cleanup_file(store, fs, job, it)
        states = []
        for it in store.get_items(job_id):
            try:
                states.append(FileState(it["state"]))
            except ValueError:
                pass
        terminal = determine_terminal(states, False, True)
        if terminal is None:
            store.update_job(job_id, status="FAILED", finished_at=utcnow(),
                             error_message="清理重试后没有可判定的终态")
        else:
            store.update_job(job_id, status=terminal.value, finished_at=utcnow())
        _write_report_safely(store, job_id)
        return store.get_job(job_id)
