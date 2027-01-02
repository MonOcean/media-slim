"""Lightweight sample comparison: top-5 images or one 1-minute video clip.

Sample outputs live only in the application data directory and never participate
in jobs, journals, metadata proofs, formal output paths, or cleanup.
"""
from __future__ import annotations

import dataclasses
import json
from concurrent.futures import ThreadPoolExecutor
import os
import random
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field

from . import hardware, mediaprobe, video_quality
from .app_paths import AppPaths
from .core.models import BitrateSource, ErrorCodes, ImageQualitySignals, MediaMode, VideoProbe
from .core.quality import (
    DEFAULT_PRESET, LOSSLESS_IMAGE_MODES, VIDEO_ADAPTIVE_PRESETS, compute_effective_image,
    compute_effective_video, evaluate_image, evaluate_video, is_lossless_preset,
    low_gain_threshold, resolve_x265_preset, video_lossless_skip_reason,
)
from .engine import (
    _VIDEO_PREVIEW_SEMAPHORE, _image_encode_args, _make_video_fallback_decision,
    _unsupported_video_reason, _verify_lossless_webp_pixels, _video_encode_args,
    _video_metadata_unsupported_reason, _video_selection_params, baseline_for,
    normalize_mode, validate_options,
)
from .scanner import ScanCancelled, scan_tree
from .tools import ToolSet, run_tool, run_tool_bytes


class SampleCancelled(RuntimeError):
    """试样流程被取消：清理本次试样缓存目录，不触碰源文件与正式任务数据。"""


def _raise_if_cancelled(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise SampleCancelled("用户已取消")


@dataclass
class SampleItem:
    kind: str
    relative_path: str
    original_path: str
    original_preview: str
    converted_preview: str
    source_size: int
    output_size: int
    effective: int
    source_tier: str = ""
    width: int = 0
    height: int = 0
    duration_seconds: float = 0.0
    segment_start: float = 0.0
    segment_end: float = 0.0
    unsupported_metadata: list[str] = field(default_factory=list)
    frames: list[dict[str, str]] = field(default_factory=list)
    # v10 视频源质量自适应试编码选择信息（图片与非自适应视频保持默认空值）。
    selection_reason: str = ""
    selection_target_mode: str = ""
    selection_backend: str = ""
    selection_mode: str = ""
    selection_value: int | None = None
    selection_canonical_crf: int | None = None
    selection_metric: str = ""
    selection_metric_mean: float | None = None
    selection_metric_min_window: float | None = None
    selection_mean_threshold: float | None = None
    selection_min_window_threshold: float | None = None
    selection_secondary_metric: str = ""
    selection_secondary_metric_mean: float | None = None
    selection_secondary_metric_min_window: float | None = None
    selection_secondary_mean_threshold: float | None = None
    selection_secondary_min_window_threshold: float | None = None
    selection_predicted_output_bytes: int | None = None
    selection_predicted_saving_ratio: float | None = None
    selection_estimate_note: str = ""
    selection_fallback: bool = False
    selection_fallback_reason: str = ""


@dataclass
class SampleResult:
    id: str
    mode: str
    root_path: str
    created_at: str
    preset: str
    baseline: int
    adaptive: bool
    items: list[SampleItem]
    warnings: list[str] = field(default_factory=list)
    video_encoder: str = "software"
    hardware_backend: str = ""
    hardware_gpu: str = ""
    x265_preset: str = ""


_SAMPLE_ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]*$")
_SAMPLE_LOCK = threading.Lock()

#: Sample previews intentionally cap size/duration so preflight feedback stays fast.
SAMPLE_VIDEO_MAX_SECONDS = 10.0
#: Bounded directory scan so samples stay fast regardless of collection size.
SAMPLE_SCAN_MAX_ENTRIES = 4000
SAMPLE_SCAN_TIME_BUDGET_SECONDS = 2.0
SAMPLE_IMAGE_ATTEMPT_LIMIT = 200
SAMPLE_VIDEO_PROBE_LIMIT = 20
SAMPLE_VIDEO_PIXEL_FRAME_BUDGET = 1280 * 720 * 30 * 10
#: 试样源质量自适应预览的较小时间预算（避免试样等待过久；正式预检使用默认预算）。
SAMPLE_VIDEO_PREVIEW_PER_CANDIDATE_TIMEOUT = 25.0
SAMPLE_VIDEO_PREVIEW_TOTAL_BUDGET = 75.0
_BROWSER_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def samples_root(paths: AppPaths) -> str:
    return os.path.join(paths.root, "samples")


def _validate_sample_id(sample_id: str) -> str:
    if not isinstance(sample_id, str) or not _SAMPLE_ID_RE.fullmatch(sample_id):
        raise ValueError("非法的试样 id")
    return sample_id


def _sample_dir(paths: AppPaths, sample_id: str) -> str:
    _validate_sample_id(sample_id)
    return os.path.join(samples_root(paths), sample_id)


def cleanup_sample_cache(paths: AppPaths) -> None:
    root = samples_root(paths)
    if not os.path.isdir(root):
        return
    try:
        entries = os.listdir(root)
    except OSError:
        return
    for name in entries:
        p = os.path.join(root, name)
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
        except OSError:
            pass


def _choose_segment(duration_seconds: float,
                    rng: random.Random | None = None,
                    max_seconds: float = SAMPLE_VIDEO_MAX_SECONDS) -> tuple[float, float]:
    duration = max(0.0, float(duration_seconds))
    limit = max(0.1, float(max_seconds))
    if duration <= limit:
        return (0.0, duration)
    r = rng if rng is not None else random.Random()
    return (r.uniform(0.0, duration - limit), limit)


def _sample_video_seconds(probe: VideoProbe) -> float:
    """Cap preview length by pixel rate so encoding stays fast on HD/4K videos."""
    v = probe.primary_video
    if v is None or v.width <= 0 or v.height <= 0:
        return SAMPLE_VIDEO_MAX_SECONDS
    fps = v.average_frame_rate or v.real_frame_rate or 30.0
    if fps <= 0:
        fps = 30.0
    adaptive = SAMPLE_VIDEO_PIXEL_FRAME_BUDGET / (float(v.width * v.height) * fps)
    return max(2.0, min(SAMPLE_VIDEO_MAX_SECONDS, adaptive))


def sample_file_path(paths: AppPaths, sample_id: str, name: str) -> str:
    base = os.path.realpath(_sample_dir(paths, sample_id))
    if (not isinstance(name, str) or not name or name in (".", "..")
            or name != os.path.basename(name) or "/" in name or "\\" in name):
        raise ValueError("非法的试样文件名")
    candidate = os.path.realpath(os.path.join(base, name))
    try:
        inside = os.path.commonpath([base, candidate]) == base
    except ValueError:
        inside = False
    if not inside or candidate == base:
        raise ValueError("非法的试样文件路径")
    return candidate


def load_sample(paths: AppPaths, sample_id: str) -> SampleResult:
    sample_dir = _sample_dir(paths, sample_id)
    with open(os.path.join(sample_dir, "manifest.json"), encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("试样 manifest 格式错误")
    item_fields = {f.name for f in dataclasses.fields(SampleItem)}
    items = [
        SampleItem(**{k: v for k, v in it.items() if k in item_fields})
        for it in (data.get("items") or []) if isinstance(it, dict)
    ]
    return SampleResult(
        id=str(data.get("id") or sample_id),
        mode=str(data.get("mode") or "image"),
        root_path=str(data.get("root_path") or ""),
        created_at=str(data.get("created_at") or ""),
        preset=str(data.get("preset") or DEFAULT_PRESET),
        baseline=int(data.get("baseline") or 0),
        adaptive=bool(data.get("adaptive")),
        items=items,
        warnings=list(data.get("warnings") or []),
        video_encoder=str(data.get("video_encoder") or "software"),
        hardware_backend=str(data.get("hardware_backend") or ""),
        hardware_gpu=str(data.get("hardware_gpu") or ""),
        x265_preset=str(data.get("x265_preset") or ""),
    )


def _write_manifest(paths: AppPaths, result: SampleResult) -> None:
    sample_dir = _sample_dir(paths, result.id)
    os.makedirs(sample_dir, exist_ok=True)
    with open(os.path.join(sample_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(dataclasses.asdict(result), f, ensure_ascii=False, indent=2)


def _extract_frame(tools: ToolSet, source: str, at: float, dest: str,
                   warnings: list[str]) -> bool:
    r = run_tool([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{at:.3f}", "-i", source, "-frames:v", "1", "-q:v", "2", dest,
    ], 120)
    if r.returncode != 0 or not os.path.isfile(dest) or os.path.getsize(dest) == 0:
        warnings.append(f"抽取对比帧失败：{os.path.basename(dest)}")
        try:
            if os.path.exists(dest):
                os.unlink(dest)
        except OSError:
            pass
        return False
    return True


def _extract_frame_at_index(tools: ToolSet, source: str, frame_index: int,
                            dest: str, warnings: list[str]) -> bool:
    """按解码帧序号抽取对比帧，避免两侧容器 start_time 不同时抽到相邻帧。"""
    try:
        index = int(frame_index)
    except (TypeError, ValueError):
        index = -1
    if index < 0:
        warnings.append(f"抽取对比帧失败：非法帧序号（{os.path.basename(dest)}）")
        return False
    r = run_tool([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", source, "-vf", f"select=eq(n\\,{index})", "-fps_mode", "passthrough",
        "-frames:v", "1", "-q:v", "2", dest,
    ], 120)
    if r.returncode != 0 or not os.path.isfile(dest) or os.path.getsize(dest) == 0:
        warnings.append(f"抽取对比帧失败：{os.path.basename(dest)}")
        try:
            if os.path.exists(dest):
                os.unlink(dest)
        except OSError:
            pass
        return False
    return True


def _sample_frame_indices(total_frames: int) -> list[int]:
    if total_frames <= 0:
        return []
    indices: list[int] = []
    for fraction in (0.25, 0.5, 0.75):
        index = min(total_frames - 1, max(0, int(total_frames * fraction)))
        if index not in indices:
            indices.append(index)
    return indices


def _sample_images(paths: AppPaths, fs, tools: ToolSet, root: str, baseline: int,
                   adaptive: bool, sample_id: str, preset: str,
                   cancel_check=None) -> tuple[list[SampleItem], list[str]]:
    warnings: list[str] = []
    items: list[SampleItem] = []
    sample_dir = os.path.join(samples_root(paths), sample_id)
    _raise_if_cancelled(cancel_check)
    try:
        scan = scan_tree(
            fs, root, MediaMode.IMAGE,
            max_entries=SAMPLE_SCAN_MAX_ENTRIES,
            time_budget=SAMPLE_SCAN_TIME_BUDGET_SECONDS,
            cancel_check=cancel_check,
        )
    except ScanCancelled as exc:
        raise SampleCancelled("用户已取消") from exc
    if scan.truncated:
        warnings.append("目录较大，试样仅从部分已扫描的图片中选取")
    candidates = sorted(
        scan.items,
        key=lambda it: (-int(it["source_size"]), str(it["relative_path"])),
    )
    attempts = 0
    for candidate in candidates:
        _raise_if_cancelled(cancel_check)
        if len(items) >= 5 or attempts >= SAMPLE_IMAGE_ATTEMPT_LIMIT:
            break
        if candidate.get("backup_path"):
            if fs.exists(candidate["backup_path"]):
                continue
        elif fs.exists(candidate["final_output_path"]):
            continue
        attempts += 1
        original = candidate["original_path"]
        try:
            info = mediaprobe.probe_image_info(original)
        except (mediaprobe.ProbeError, OSError, ValueError):
            continue
        if info.animated:
            continue
        if (is_lossless_preset(preset) and candidate["kind"] != "JPEG"
                and info.mode not in LOSSLESS_IMAGE_MODES):
            continue
        width, height, pillow_fmt = info.width, info.height, info.format
        signals = ImageQualitySignals(
            file_size_bytes=int(candidate["source_size"]), width=width, height=height,
            is_lossy=(candidate["kind"] == "JPEG"), format=pillow_fmt or candidate["kind"],
        )
        assessment = evaluate_image(signals)
        lossless_jpeg_adaptive = (
            adaptive and is_lossless_preset(preset) and candidate["kind"] == "JPEG"
        )
        source_detail_p75: float | None = None
        if lossless_jpeg_adaptive:
            try:
                source_detail_p75 = mediaprobe.image_detail_score(original)
            except (mediaprobe.ProbeError, OSError, ValueError):
                source_detail_p75 = float("nan")
        source_jpeg_quality = info.jpeg_quality if lossless_jpeg_adaptive else None
        effective_obj = compute_effective_image(
            baseline, assessment.tier, bool(adaptive),
            source_jpeg_quality=source_jpeg_quality,
            source_detail_p75=source_detail_p75,
        )
        effective = int(effective_obj.effective)
        unsupported: list[str] = []
        idx = len(items)
        suffix = os.path.splitext(original)[1].lower()
        converted_name = f"img-{idx}-converted.webp"
        converted_path = os.path.join(sample_dir, converted_name)
        original_path = os.path.join(sample_dir, f"img-{idx}-original{suffix}")
        try:
            if suffix in _BROWSER_IMAGE_SUFFIXES:
                shutil.copyfile(original, original_path)
                original_name = os.path.basename(original_path)
            else:
                from PIL import Image
                original_path = os.path.join(sample_dir, f"img-{idx}-original.png")
                with Image.open(original) as im:
                    im.save(original_path, format="PNG")
                original_name = os.path.basename(original_path)
        except Exception as exc:
            warnings.append(f"{candidate['relative_path']}：无法生成原图预览（{exc}）")
            continue
        args = _image_encode_args(tools, original, "-", candidate["kind"], preset, effective, sample=True)
        r = run_tool_bytes(args, 600)
        if r.returncode != 0 or not r.stdout:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()[:160]
            warnings.append(f"{candidate['relative_path']}：cwebp 试样失败 {err}")
            try:
                if os.path.exists(original_path):
                    os.unlink(original_path)
                if os.path.exists(converted_path):
                    os.unlink(converted_path)
            except OSError:
                pass
            continue
        try:
            with open(converted_path, "wb") as f:
                f.write(r.stdout)
        except OSError as exc:
            warnings.append(f"{candidate['relative_path']}：无法写入试样文件（{exc}）")
            try:
                if os.path.exists(original_path):
                    os.unlink(original_path)
            except OSError:
                pass
            continue
        if is_lossless_preset(preset) and candidate["kind"] != "JPEG":
            try:
                _verify_lossless_webp_pixels(original, converted_path)
            except Exception as exc:
                warnings.append(f"{candidate['relative_path']}：{exc}")
                try:
                    if os.path.exists(original_path):
                        os.unlink(original_path)
                    if os.path.exists(converted_path):
                        os.unlink(converted_path)
                except OSError:
                    pass
                continue
        items.append(SampleItem(
            kind="image",
            relative_path=str(candidate["relative_path"]),
            original_path=original,
            original_preview=original_name,
            converted_preview=converted_name,
            source_size=int(candidate["source_size"]) or os.path.getsize(original),
            output_size=os.path.getsize(converted_path),
            effective=effective,
            source_tier=assessment.tier.value,
            width=width,
            height=height,
            unsupported_metadata=unsupported,
        ))
    if not items:
        warnings.append("没有可试样的图片")
    if attempts >= SAMPLE_IMAGE_ATTEMPT_LIMIT and len(items) < 5:
        warnings.append("图片试样达到探测数量上限，仅从部分候选中选取")
    return items, warnings


def _sample_video(paths: AppPaths, fs, tools: ToolSet, root: str, baseline: int,
                  adaptive: bool, preset: str, sample_dir: str,
                  video_encoder: str = "software",
                  hardware_capability: hardware.HardwareCapability | None = None,
                  x265_preset: str = "",
                  cancel_check=None
                  ) -> tuple[list[SampleItem], list[str], dict]:
    warnings: list[str] = []
    _raise_if_cancelled(cancel_check)
    try:
        scan = scan_tree(
            fs, root, MediaMode.VIDEO,
            max_entries=SAMPLE_SCAN_MAX_ENTRIES,
            time_budget=SAMPLE_SCAN_TIME_BUDGET_SECONDS,
            cancel_check=cancel_check,
        )
    except ScanCancelled as exc:
        raise SampleCancelled("用户已取消") from exc
    if scan.truncated:
        warnings.append("目录较大，试样仅从部分已扫描的视频中选取")
    candidates = sorted(
        scan.items,
        key=lambda it: (-int(it["source_size"]), str(it["relative_path"])),
    )
    chosen = None
    chosen_probe: VideoProbe | None = None
    attempts = 0
    for candidate in candidates:
        _raise_if_cancelled(cancel_check)
        if attempts >= SAMPLE_VIDEO_PROBE_LIMIT:
            break
        if candidate.get("backup_path"):
            if fs.exists(candidate["backup_path"]):
                continue
        elif fs.exists(candidate["final_output_path"]):
            continue
        attempts += 1
        try:
            probe = mediaprobe.probe_video(tools, candidate["original_path"])
        except (mediaprobe.ProbeError, OSError, ValueError) as exc:
            warnings.append(f"{candidate['relative_path']}：无法读取视频信息（{exc}）")
            continue
        reason = _unsupported_video_reason(probe)
        if reason or _video_metadata_unsupported_reason(probe):
            continue
        if is_lossless_preset(preset):
            v = probe.primary_video
            q_signals = mediaprobe.video_quality_signals(probe)
            q_assessment = evaluate_video(q_signals)
            skip_code = video_lossless_skip_reason(
                v.codec_name if v else "", v.pixel_format if v else "",
                v.bit_depth if v else 0, q_assessment.bppf,
                q_signals.bitrate_source in (BitrateSource.STREAM, BitrateSource.PACKET_ESTIMATE),
            )
            if skip_code:
                continue
        chosen = candidate
        chosen_probe = probe
        break
    if chosen is None or chosen_probe is None:
        raise ValueError("没有可试样的视频")

    original = chosen["original_path"]
    _raise_if_cancelled(cancel_check)
    duration = chosen_probe.duration_seconds
    if duration <= 0:
        raise ValueError("无法确定视频时长")
    start, length = _choose_segment(duration, max_seconds=_sample_video_seconds(chosen_probe))
    if length <= 0:
        raise ValueError("视频试样时长为 0")
    original_clip = os.path.join(sample_dir, "video-original.mp4")
    converted_clip = os.path.join(sample_dir, "video-converted.mp4")
    r = run_tool([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{start:.3f}", "-i", original, "-t", f"{length:.3f}",
        "-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero",
        "-movflags", "+faststart", original_clip,
    ], 600)
    if r.returncode != 0 or not os.path.isfile(original_clip):
        warnings.append("视频片段流复制失败，改用重编码生成对比原片")
        try:
            if os.path.exists(original_clip):
                os.unlink(original_clip)
        except OSError:
            pass
        fallback_video = chosen_probe.primary_video
        fallback_args = [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-ss", f"{start:.3f}", "-i", original, "-t", f"{length:.3f}",
        ]
        if fallback_video is not None:
            fallback_args += video_quality._range_filter_args(fallback_video)
        fallback_args += [
            "-map", "0", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        ]
        if fallback_video is not None:
            fallback_args += video_quality._color_args(fallback_video)
        fallback_args += ["-movflags", "+faststart", original_clip]
        r2 = run_tool(fallback_args, 1800)
        if r2.returncode != 0 or not os.path.isfile(original_clip):
            raise ValueError("无法生成视频试样片段："
                             + (r2.stderr or r2.stdout or "").strip()[:300])

    clip_probe = mediaprobe.probe_video(tools, original_clip)
    _raise_if_cancelled(cancel_check)
    signals = mediaprobe.video_quality_signals(chosen_probe)
    assessment = evaluate_video(signals)
    effective_obj = compute_effective_video(baseline, assessment.tier, bool(adaptive))
    use_hardware = (
        video_encoder == hardware.VIDEO_ENCODER_HARDWARE
        and hardware_capability is not None
        and hardware_capability.conversion_ready
        and hardware_capability.encode_ready
        and bool(hardware_capability.hwaccel)
    )
    hardware_info = {"video_encoder": "software", "hardware_backend": "", "hardware_gpu": ""}
    if video_encoder == hardware.VIDEO_ENCODER_HARDWARE:
        skip = hardware.video_source_skip_reason(chosen_probe)
        if skip is None:
            skip = hardware.video_source_skip_reason(clip_probe)
        if skip is not None:
            warnings.append(
                f"硬件加速模式下该视频会被跳过（{skip[1]}），试样改用软件 x265 预览"
            )
            use_hardware = False
        elif not use_hardware:
            raise ValueError("硬件编解码转换后端尚未启用")
    nvenc_tune: str | None = None
    if use_hardware:
        assert hardware_capability is not None
        nvenc_tune = (
            hardware.nvenc_tune(tools)
            if hardware_capability.backend == "nvenc" else None
        )
        hardware_info = {
            "video_encoder": "hardware",
            "hardware_backend": hardware_capability.backend or "",
            "hardware_gpu": hardware_capability.gpu_name or "",
        }

    # v10 视频试样参数：adaptive off / low_quality / custom 保持基线；
    # lossless / general 开启自适应时对同一试样片段运行与正式预检一致的
    # select_video_target（试样使用较小预览预算，软件路径沿用正式任务的
    # x265 preset，避免 ultrafast 与正式成片画质不一致误导对比图）。
    preset_key = str(preset or "").strip().lower()
    resolved_x265_preset = x265_preset or resolve_x265_preset(preset, None)
    selected_native_mode: str | None = None
    selected_native_value: int | None = None
    selection_fields: dict = {}
    if bool(adaptive) and preset_key in VIDEO_ADAPTIVE_PRESETS:
        clip_size = os.path.getsize(original_clip)
        min_saving = low_gain_threshold(MediaMode.VIDEO)
        if use_hardware:
            assert hardware_capability is not None
            backend = hardware_capability.backend or video_quality.BACKEND_X265
            hwaccel = hardware_capability.hwaccel
            x265_preset_for_preview = ""
        else:
            backend = video_quality.BACKEND_X265
            hwaccel = None
            x265_preset_for_preview = resolved_x265_preset
        try:
            with _VIDEO_PREVIEW_SEMAPHORE:
                decision = video_quality.select_video_target(
                    tools, original_clip, clip_probe,
                    target_mode=preset_key,
                    backend=backend,
                    x265_preset=x265_preset_for_preview or None,
                    nvenc_tune=nvenc_tune if use_hardware else None,
                    hwaccel=hwaccel,
                    min_saving_ratio=min_saving,
                    cancel_check=cancel_check,
                    allow_fallback=True,
                    per_candidate_timeout=SAMPLE_VIDEO_PREVIEW_PER_CANDIDATE_TIMEOUT,
                    total_budget=SAMPLE_VIDEO_PREVIEW_TOTAL_BUDGET,
                    source_size_bytes=clip_size,
                )
        except video_quality.VideoQualityCancelled as exc:
            raise SampleCancelled("用户已取消") from exc
        except Exception as exc:
            decision = _make_video_fallback_decision(
                preset_key, backend, "selector_error",
                f"视频试样源质量自适应选择异常：{type(exc).__name__}: {exc}",
                min_saving_ratio=min_saving,
                x265_preset=x265_preset_for_preview,
                nvenc_tune=nvenc_tune if use_hardware else None,
            )
        if decision.cancelled or (
            cancel_check is not None and cancel_check()
        ):
            raise SampleCancelled("用户已取消")
        effective_params = _video_selection_params(decision, target_mode=preset_key)
        selection_fields = {
            "selection_reason": decision.reason or decision.failed_reason or "",
            "selection_target_mode": decision.target_mode or preset_key,
            "selection_backend": decision.backend or "",
            "selection_mode": decision.mode or "",
            "selection_value": decision.value,
            "selection_canonical_crf": decision.canonical_crf,
            "selection_metric": effective_params.get("video_metric") or "",
            "selection_metric_mean": effective_params.get("video_metric_mean"),
            "selection_metric_min_window": effective_params.get("video_metric_min_window"),
            "selection_mean_threshold": decision.mean_threshold,
            "selection_min_window_threshold": decision.min_window_threshold,
            "selection_secondary_metric": effective_params.get("video_secondary_metric") or "",
            "selection_secondary_metric_mean": effective_params.get(
                "video_secondary_metric_mean"
            ),
            "selection_secondary_metric_min_window": effective_params.get(
                "video_secondary_metric_min_window"
            ),
            "selection_secondary_mean_threshold": decision.secondary_mean_threshold,
            "selection_secondary_min_window_threshold": (
                decision.secondary_min_window_threshold
            ),
            "selection_predicted_output_bytes": effective_params.get(
                "video_predicted_output_bytes"
            ),
            "selection_predicted_saving_ratio": effective_params.get(
                "video_predicted_saving_ratio"
            ),
            "selection_estimate_note": effective_params.get("video_estimate_note") or "",
            "selection_fallback": bool(decision.fallback),
            "selection_fallback_reason": decision.fallback_reason or "",
        }
        if decision.fallback:
            fallback_text = decision.failed_reason or decision.reason or "未知原因"
            selection_fields["selection_reason"] = (
                f"试编码回退（{decision.fallback_reason or 'preview_failed'}）：{fallback_text}"
            )
            effective_obj = dataclasses.replace(
                effective_obj,
                reason=(
                    f"源质量自适应试编码回退（{decision.fallback_reason or 'preview_failed'}）："
                    f"{fallback_text}；使用基线 CRF {baseline}"
                ),
                **effective_params,
            )
            warnings.append(
                f"视频试样源质量自适应试编码回退（{decision.fallback_reason or 'preview_failed'}），"
                f"已使用基线 CRF {baseline}：{fallback_text}"
            )
        else:
            effective_obj = dataclasses.replace(
                effective_obj,
                effective=int(decision.canonical_crf),
                reason=f"源质量自适应试编码：{decision.reason}",
                **effective_params,
            )
            selected_native_mode = decision.mode
            selected_native_value = decision.value
            if decision.skipped and decision.skip_reason == ErrorCodes.LOW_GAIN:
                saving = decision.predicted_saving_ratio
                saving_text = f"{saving * 100:.1f}%" if saving is not None else "未知"
                warnings.append(
                    f"视频试样源质量自适应预估节省 {saving_text}（估算值，可能有误差）"
                    f"低于门槛 {min_saving * 100:g}%"
                    f"（已预留 {video_quality.PREFLIGHT_LOW_GAIN_MARGIN * 100:g}% 估算误差余量）；"
                    "正式任务预检可能直接跳过并保留源文件。"
                )
    effective = int(effective_obj.effective)
    _raise_if_cancelled(cancel_check)
    if use_hardware:
        assert hardware_capability is not None
        args = _video_encode_args(
            tools, original_clip, converted_clip, clip_probe, effective, preset,
            progress=True, hardware_decode=hardware_capability.hwaccel,
            hardware_backend=hardware_capability.backend, nvenc_tune=nvenc_tune,
            hardware_native_mode=selected_native_mode,
            hardware_native_value=selected_native_value,
        )
    else:
        args = _video_encode_args(tools, original_clip, converted_clip, clip_probe,
                                  effective, preset, x265_preset=resolved_x265_preset)
    enc = run_tool(args, 3600)
    if enc.returncode != 0 or not os.path.isfile(converted_clip):
        raise ValueError("视频试样编码失败："
                         + (enc.stderr or enc.stdout or "").strip()[:300])

    try:
        original_frame_count = video_quality.count_video_frames(
            tools, original_clip, timeout=120)
        converted_frame_count = video_quality.count_video_frames(
            tools, converted_clip, timeout=120)
    except Exception as exc:
        original_frame_count = 0
        converted_frame_count = 0
        warnings.append(
            f"无法统计试样片段帧数，回退按时间抽帧（可能错帧）：{exc}"
        )
    if original_frame_count > 0 and converted_frame_count > 0:
        common_frames = min(original_frame_count, converted_frame_count)
        if original_frame_count != converted_frame_count:
            warnings.append(
                f"试样原片与压缩片段帧数不一致（{original_frame_count} vs "
                f"{converted_frame_count}），对比帧按共同帧序抽取"
            )
        frame_targets = [
            ("index", index) for index in _sample_frame_indices(common_frames)
        ]
    else:
        frame_targets = [
            ("time", length * fraction) for fraction in (0.25, 0.5, 0.75)
        ]

    def extract_pair(args):
        i, (mode, target) = args
        original_frame = f"video-frame-{i}-original.jpg"
        converted_frame = f"video-frame-{i}-converted.jpg"
        extractor = _extract_frame_at_index if mode == "index" else _extract_frame
        ok_original = extractor(tools, original_clip, target,
                                os.path.join(sample_dir, original_frame), warnings)
        ok_converted = extractor(tools, converted_clip, target,
                                 os.path.join(sample_dir, converted_frame), warnings)
        if ok_original and ok_converted:
            return {"original": original_frame, "converted": converted_frame}
        return None

    frames: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for frame in pool.map(extract_pair, enumerate(frame_targets)):
            if frame is not None:
                frames.append(frame)

    primary = clip_probe.primary_video
    item = SampleItem(
        kind="video",
        relative_path=str(chosen["relative_path"]),
        original_path=original,
        original_preview="video-original.mp4",
        converted_preview="video-converted.mp4",
        source_size=os.path.getsize(original_clip),
        output_size=os.path.getsize(converted_clip),
        effective=effective,
        source_tier=assessment.tier.value,
        width=int(primary.width) if primary else 0,
        height=int(primary.height) if primary else 0,
        duration_seconds=length,
        segment_start=start,
        segment_end=start + length,
        frames=frames,
        **selection_fields,
    )
    return [item], warnings, hardware_info


def create_sample(paths: AppPaths, fs, tools: ToolSet, root: str, mode: str,
                  preset: str = DEFAULT_PRESET, baseline: int | None = None,
                  adaptive: bool = True, video_encoder: str = "software",
                  x265_preset: str | None = None,
                  cancel_check=None) -> SampleResult:
    # Serialize cache cleanup + creation so concurrent requests cannot delete each
    # other's active sample directory.
    with _SAMPLE_LOCK:
        return _create_sample_locked(paths, fs, tools, root, mode, preset, baseline,
                                     adaptive, video_encoder, x265_preset=x265_preset,
                                     cancel_check=cancel_check)


def _create_sample_locked(paths: AppPaths, fs, tools: ToolSet, root: str, mode: str,
                          preset: str = DEFAULT_PRESET, baseline: int | None = None,
                          adaptive: bool = True, video_encoder: str = "software",
                          x265_preset: str | None = None,
                          cancel_check=None) -> SampleResult:
    mode = normalize_mode(mode)
    video_encoder = hardware.normalize_video_encoder(video_encoder)
    if video_encoder == hardware.VIDEO_ENCODER_HARDWARE and mode != "video":
        raise ValueError("硬件编码仅适用于视频任务")
    baseline_value = baseline_for(mode, preset, baseline)
    validate_options(mode, preset, baseline_value, 1)
    resolved_x265_preset = (
        resolve_x265_preset(preset, x265_preset) if mode == "video" else ""
    )
    root = fs.normalize(root)
    if not fs.is_dir(root):
        raise ValueError(f"源目录不存在或不可访问：{root}")
    missing: list[str] = []
    if mode == "image":
        if not tools.cwebp:
            missing.append("cwebp")
    else:
        if not tools.ffmpeg:
            missing.append("ffmpeg")
        if not tools.ffprobe:
            missing.append("ffprobe")
    if missing:
        raise ValueError("缺少必需工具：" + ", ".join(missing))
    _raise_if_cancelled(cancel_check)
    hardware_capability = None
    if mode == "video" and video_encoder == hardware.VIDEO_ENCODER_HARDWARE:
        hardware_capability = hardware.detect_hardware(tools)
        if not hardware_capability.available:
            raise ValueError(f"硬件加速不可用：{hardware_capability.reason}")
        if (not hardware_capability.conversion_ready
                or not hardware_capability.encode_ready
                or not hardware_capability.hwaccel):
            raise ValueError("硬件编解码转换后端尚未启用")

    cleanup_sample_cache(paths)
    sample_id = (time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-"
                 + uuid.uuid4().hex[:8])
    sample_dir = os.path.join(samples_root(paths), sample_id)
    os.makedirs(sample_dir, exist_ok=False)
    result = SampleResult(
        id=sample_id, mode=mode, root_path=root,
        created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        preset=preset, baseline=baseline_value, adaptive=bool(adaptive), items=[],
    )
    try:
        if mode == "image":
            items, warnings = _sample_images(
                paths, fs, tools, root, baseline_value,
                bool(adaptive), sample_id, preset, cancel_check=cancel_check,
            )
        else:
            items, warnings, hardware_info = _sample_video(
                paths, fs, tools, root, baseline_value, bool(adaptive), preset,
                sample_dir, video_encoder=video_encoder,
                hardware_capability=hardware_capability,
                x265_preset=resolved_x265_preset,
                cancel_check=cancel_check,
            )
            result.video_encoder = hardware_info.get("video_encoder", "software")
            result.hardware_backend = hardware_info.get("hardware_backend", "")
            result.hardware_gpu = hardware_info.get("hardware_gpu", "")
            result.x265_preset = (
                resolved_x265_preset if result.video_encoder == "software" else ""
            )
        result.items = items
        result.warnings = warnings
        _write_manifest(paths, result)
        return result
    except Exception:
        shutil.rmtree(sample_dir, ignore_errors=True)
        raise
