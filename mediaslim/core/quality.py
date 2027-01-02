"""Port of ``src/MediaSlim.Core/QualityPolicy.cs`` (quality-policy-v11).

Thresholds, precedence, strict less-than comparisons and the image adaptive rules
are reproduced exactly.  v2 added the user-facing preset table (``lossless`` /
``general`` / ``low_quality`` / ``custom``); v10 removed the video tier CRF caps
from effective params and moved lossless/general video source-quality adaptation
to real preview encoding + VMAF/SSIM selection (``mediaslim/video_quality.py``).
v11 re-calibrates those video target thresholds/CRF ranges, requires both VMAF
and SSIM (when available) in automatic selection, fixes VMAF/SSIM input order and
preserves full-range color levels.  The public API is snake_case, with PascalCase
names exposed on :class:`QualityPolicy` for parity with the C# code.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from .models import (
    BitrateSource,
    CleanupMode,
    EffectiveQuality,
    ImageQualitySignals,
    MediaMode,
    QualityPolicySnapshot,
    SourceQualityAssessment,
    SourceQualityTier,
    SpaceEstimate,
    SpaceEstimateItem,
    VideoQualitySignals,
)


VERSION = "quality-policy-v11"

DEFAULT_IMAGE_QUALITY = 82
DEFAULT_VIDEO_CRF = 24
DEFAULT_PRESET = "lossless"

#: User-facing presets. ``None`` means the caller must pass an explicit baseline.
PRESET_BASELINES: dict[str, dict[str, int | None]] = {
    "lossless": {"image": 95, "video": 18},
    "general": {"image": 82, "video": 24},
    "low_quality": {"image": 75, "video": 27},
    "custom": {"image": None, "video": None},
}

LOSSLESS_IMAGE_QUALITY = 95
LOSSLESS_VIDEO_CRF = 18
LOSSLESS_SKIP_VIDEO_BPPF = 0.15

#: Adaptive image quality may lower the preset baseline through the source-JPEG
#: quality cap, but never below ``baseline - margin`` (lossless 95 -> 75).
ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN = 20

#: Conservative empirical lossless JPEG table: upper detail-score bound -> WebP q.
#: Calibrated on 184 public/synthetic originals (1152 JPEG source samples); each
#: entry is the 95th-percentile visual-parity target for that detail bucket.
LOSSLESS_DETAIL_TABLE: tuple[tuple[float, int], ...] = (
    (1.0, 98),
    (10.0, 93),
    (50.0, 93),
    (150.0, 92),
    (500.0, 88),
    (float("inf"), 85),
)
LOSSLESS_DETAIL_FALLBACK_QUALITY = 95

#: WebP quality is not directly comparable to the IJG JPEG quality estimate:
#: at the same numeric quality WebP loses visibly more fine detail. The adaptive
#: source cap therefore adds this cross-codec margin before capping.
ADAPTIVE_SOURCE_QUALITY_MARGIN = 15

#: 8-bit Pillow modes that cwebp can encode losslessly to WebP without dropping
#: channels or precision. 16-bit, CMYK and other modes are skipped by the caller.
LOSSLESS_IMAGE_MODES = frozenset({"1", "L", "LA", "P", "PA", "RGB", "RGBA"})

#: Source video codecs already using a high-efficiency codec; the lossless preset
#: skips these instead of re-encoding to HEVC.
LOSSLESS_SKIP_VIDEO_CODECS = frozenset({"hevc", "av1", "vp9"})

KIB = 1024.0
MIB = 1024.0 * 1024.0

# Image thresholds: a condition triggers when the value is strictly below the limit.
VERY_LOW_MAX_JPEG_BYTES = 0.5 * MIB
VERY_LOW_MAX_LONG_EDGE_EXCLUSIVE = 1280.0
VERY_LOW_MAX_BPP = 0.25
LOW_MAX_JPEG_BYTES = 1.0 * MIB
LOW_MAX_LONG_EDGE_EXCLUSIVE = 1920.0
LOW_MAX_BPP = 0.5

# Video thresholds. Pixel counts use the display orientation.
VERY_LOW_MAX_PIXELS_EXCLUSIVE = 921_600.0
LOW_MAX_PIXELS_EXCLUSIVE = 2_073_600.0
VERY_LOW_MAX_BPPF = 0.03
LOW_MAX_BPPF = 0.06

VERY_LOW_IMAGE_QUALITY_FLOOR = 93
LOW_IMAGE_QUALITY_FLOOR = 90
#: v10：历史档位 CRF 上限（<=v9 曾用于把自适应视频 CRF 压到 18/20）。
#: 仅保留常量与策略快照字段以兼容旧报告/测试；v10 计算有效 CRF 时不再应用。
VERY_LOW_VIDEO_CRF_CAP = 18
LOW_VIDEO_CRF_CAP = 20

#: v11 视频源质量自适应目标档位（与 ``mediaslim.video_quality.TARGET_PROFILES``
#: 保持一致；这里定义纯数据常量，供策略快照与测试引用，避免 core 依赖外部工具层）。
#: 值分别为 (VMAF 均值, VMAF 1s 窗最低) / (SSIM 均值, SSIM 1s 窗最低) 与候选 CRF 范围。
VIDEO_ADAPTIVE_TARGET_PROFILES: dict[str, dict[str, Any]] = {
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
#: 目标模式（预设）中启用预览试编码选择的集合；low_quality / custom 固定基线。
VIDEO_ADAPTIVE_PRESETS = frozenset(VIDEO_ADAPTIVE_TARGET_PROFILES)

DEFAULT_MIN_SAVING_RATIO = 0.10
IMAGE_LOW_GAIN_THRESHOLD = 0.10
VIDEO_LOW_GAIN_THRESHOLD = 0.10

SIGNAL_SMALL_JPEG = "SMALL_JPEG"
SIGNAL_SMALL_DIMENSION = "SMALL_IMAGE_DIMENSION"
SIGNAL_LOW_BPP = "LOW_BPP"
SIGNAL_SMALL_PIXEL_COUNT = "SMALL_VIDEO_PIXEL_COUNT"
SIGNAL_LOW_VIDEO_BITRATE = "LOW_VIDEO_BITRATE"
SIGNAL_TOTAL_UPPER_BOUND = "TOTAL_BITRATE_UPPER_BOUND"
SIGNAL_APPROXIMATE = "APPROXIMATE_VIDEO_BITRATE"


def is_lossless_preset(preset: str | None) -> bool:
    return str(preset or "").strip().lower() == "lossless"


def preset_baseline(mode: MediaMode | str, preset: str) -> int | None:
    """Return the configured baseline for a preset, or None for custom/unknown."""
    key = "image" if _coerce_mode(mode) is MediaMode.IMAGE else "video"
    entry = PRESET_BASELINES.get(str(preset or "").strip().lower())
    return None if entry is None else entry.get(key)


#: x265 / libx265 speed presets exposed as a per-job option (veryslow..ultrafast).
#: Faster presets trade compression efficiency (larger output at the same CRF) for speed.
X265_PRESETS = (
    "veryslow", "slower", "slow", "medium", "fast", "faster", "veryfast", "superfast", "ultrafast",
)
X265_PRESET_AUTO = "auto"


def default_x265_preset(preset: str | None) -> str:
    """Default x265 preset for a quality preset (lossless=medium, others=fast)."""
    return "medium" if is_lossless_preset(preset) else "fast"


def resolve_x265_preset(preset: str | None, x265_preset: str | None = None) -> str:
    """Resolve ``auto``/empty to the preset default; validate explicit medium/fast."""
    raw = str(x265_preset or "").strip().lower()
    if raw in ("", X265_PRESET_AUTO):
        return default_x265_preset(preset)
    if raw not in X265_PRESETS:
        raise ValueError("视频编码速度必须是 veryslow 到 ultrafast 之间的 x265 preset（或 auto 使用预设默认）")
    return raw


def _coerce_detail_score(detail_p75: float | None) -> float | None:
    if detail_p75 is None:
        return None
    try:
        score = float(detail_p75)
    except (TypeError, ValueError):
        return None
    if math.isnan(score):
        return None
    return max(0.0, score)


def lossless_detail_quality(detail_p75: float | None) -> int:
    """Conservative lossless JPEG target quality from the block detail score."""
    score = _coerce_detail_score(detail_p75)
    if score is None:
        return LOSSLESS_DETAIL_FALLBACK_QUALITY
    for upper, quality in LOSSLESS_DETAIL_TABLE:
        if score <= upper:
            return quality
    return LOSSLESS_DETAIL_TABLE[-1][1]


def video_lossless_skip_reason(
    codec_name: str,
    pixel_format: str,
    bit_depth: int,
    bppf: float | None,
    bppf_can_prove_quality: bool,
) -> str | None:
    """Return a stable skip code when a video source must not be re-encoded.

    ``bppf_can_prove_quality`` is False for container-total upper bounds: a high
    total bitrate cannot prove the video stream itself is already high quality.
    """
    if str(codec_name or "").strip().lower() in LOSSLESS_SKIP_VIDEO_CODECS:
        return "ALREADY_EFFICIENT"
    pix = str(pixel_format or "").lower()
    if "420" not in pix or int(bit_depth or 0) > 10:
        return "LOSSLESS_UNSUPPORTED"
    if (
        bppf is not None
        and bppf_can_prove_quality
        and float(bppf) >= LOSSLESS_SKIP_VIDEO_BPPF
    ):
        return "SOURCE_ALREADY_GOOD"
    return None


def _format_number(value: float) -> str:
    """C# ``value.ToString("0.###", InvariantCulture)`` for non-negative values."""
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text if text else "0"


def _coerce_tier(tier: object) -> SourceQualityTier:
    if isinstance(tier, SourceQualityTier):
        return tier
    try:
        return SourceQualityTier(tier)
    except (ValueError, TypeError):
        return SourceQualityTier.NORMAL


def _coerce_mode(mode: object) -> MediaMode:
    if isinstance(mode, MediaMode):
        return mode
    try:
        return MediaMode(mode)
    except (ValueError, TypeError):
        # C# treats every non-Image value as Video.
        return MediaMode.VIDEO


def _coerce_bitrate_source(source: object) -> BitrateSource:
    if isinstance(source, BitrateSource):
        return source
    try:
        return BitrateSource(source)
    except (ValueError, TypeError):
        return BitrateSource.NONE


def _distinct(values: Iterable[str]) -> list[str]:
    """Order-preserving distinct, matching LINQ ``Distinct()``."""
    return list(dict.fromkeys(values))


def _signal_details(
    signals: ImageQualitySignals, long_edge: float, bpp: float
) -> str:
    parts = [f"longEdge={_format_number(long_edge)}"]
    if signals.is_lossy:
        parts.append(f"size={_format_number(signals.file_size_bytes / MIB)}MiB")
        parts.append(f"bpp={_format_number(bpp)}")
    return ", ".join(parts)


def evaluate_image(signals: ImageQualitySignals) -> SourceQualityAssessment:
    if signals.width <= 0 or signals.height <= 0:
        raise ValueError("Image dimensions must be positive.")
    if signals.file_size_bytes < 0:
        raise ValueError("File size must be non-negative.")

    pixels = float(signals.width) * signals.height
    long_edge = max(signals.width, signals.height)
    bpp = signals.file_size_bytes * 8.0 / pixels

    signal_codes: list[str] = []
    very_low = False
    low = False

    if signals.is_lossy:
        if signals.file_size_bytes < VERY_LOW_MAX_JPEG_BYTES:
            very_low = True
            signal_codes.append(SIGNAL_SMALL_JPEG)
        elif signals.file_size_bytes < LOW_MAX_JPEG_BYTES:
            low = True
            signal_codes.append(SIGNAL_SMALL_JPEG)

        if bpp < VERY_LOW_MAX_BPP:
            very_low = True
            signal_codes.append(SIGNAL_LOW_BPP)
        elif bpp < LOW_MAX_BPP:
            low = True
            signal_codes.append(SIGNAL_LOW_BPP)

    # Lossless sources are judged only by their resolution. Their size/bpp does not
    # indicate visual quality, so PNG/BMP/TIFF must never be tiered by those signals.
    if long_edge < VERY_LOW_MAX_LONG_EDGE_EXCLUSIVE:
        very_low = True
        signal_codes.append(SIGNAL_SMALL_DIMENSION)
    elif long_edge < LOW_MAX_LONG_EDGE_EXCLUSIVE:
        low = True
        signal_codes.append(SIGNAL_SMALL_DIMENSION)

    if very_low:
        tier = SourceQualityTier.VERY_LOW
    elif low:
        tier = SourceQualityTier.LOW
    else:
        tier = SourceQualityTier.NORMAL

    metrics: dict[str, float] = {
        "fileSizeBytes": float(signals.file_size_bytes),
        "width": float(signals.width),
        "height": float(signals.height),
        "longEdge": float(long_edge),
        "pixelCount": pixels,
        "bpp": round(bpp, 6),
        "isLossy": 1.0 if signals.is_lossy else 0.0,
    }

    if tier is SourceQualityTier.VERY_LOW:
        explanation = (
            f"very_low: {', '.join(signal_codes)} "
            f"({_signal_details(signals, long_edge, bpp)})"
        )
    elif tier is SourceQualityTier.LOW:
        explanation = (
            f"low: {', '.join(signal_codes)} "
            f"({_signal_details(signals, long_edge, bpp)})"
        )
    else:
        explanation = f"normal: long edge {int(long_edge)}px, {_format_number(bpp)} bpp"
        if not signals.is_lossy:
            explanation += " (lossless: size/bpp signals ignored)"

    return SourceQualityAssessment(
        tier=tier,
        signals=_distinct(signal_codes),
        metrics=metrics,
        explanation=explanation,
        bpp=bpp,
    )


def normalize_rotation(rotation: int) -> int:
    r = rotation % 360
    if r < 0:
        r += 360
    return r


def display_dimensions(width: int, height: int, rotation: int) -> tuple[int, int]:
    r = normalize_rotation(rotation)
    if r in (90, 270):
        return height, width
    return width, height


def evaluate_video(signals: VideoQualitySignals) -> SourceQualityAssessment:
    if signals.width <= 0 or signals.height <= 0:
        raise ValueError("Video dimensions must be positive.")

    display_width, display_height = display_dimensions(
        signals.width, signals.height, signals.rotation
    )
    pixels = float(display_width) * display_height
    fps = (
        signals.average_frame_rate
        if signals.average_frame_rate is not None
        and signals.average_frame_rate > 0
        else None
    )

    signal_codes: list[str] = []
    very_low = pixels < VERY_LOW_MAX_PIXELS_EXCLUSIVE
    low = not very_low and pixels < LOW_MAX_PIXELS_EXCLUSIVE
    if very_low or low:
        signal_codes.append(SIGNAL_SMALL_PIXEL_COUNT)

    source = _coerce_bitrate_source(signals.bitrate_source)
    has_video_rate = (
        signals.video_bitrate_bps is not None
        and signals.video_bitrate_bps > 0
        and fps is not None
        and source in (BitrateSource.STREAM, BitrateSource.PACKET_ESTIMATE)
    )
    # Whenever no usable video-stream bitrate exists, the container total bitrate is
    # still an upper bound for the video stream. It is never treated as a precise value.
    has_total_rate = (
        not has_video_rate
        and signals.total_bitrate_bps is not None
        and signals.total_bitrate_bps > 0
        and fps is not None
    )

    bppf: float | None = None
    approximate = False
    bitrate_source = source.csharp_name

    if has_video_rate:
        bppf = signals.video_bitrate_bps / (pixels * fps)  # type: ignore[operator]
        if bppf < VERY_LOW_MAX_BPPF:
            very_low = True
            signal_codes.append(SIGNAL_LOW_VIDEO_BITRATE)
        elif bppf < LOW_MAX_BPPF:
            low = True
            signal_codes.append(SIGNAL_LOW_VIDEO_BITRATE)

        if source is BitrateSource.PACKET_ESTIMATE:
            approximate = True
            signal_codes.append(SIGNAL_APPROXIMATE)
    elif has_total_rate:
        # The total container bitrate includes audio, subtitles and mux overhead. It is
        # only an upper bound for the video stream bitrate. A value below a threshold proves
        # the video stream is at most that low. A value above a threshold proves
        # nothing, so the tier is conservatively kept at least low.
        bppf = signals.total_bitrate_bps / (pixels * fps)  # type: ignore[operator]
        approximate = True
        signal_codes.append(SIGNAL_TOTAL_UPPER_BOUND)
        signal_codes.append(SIGNAL_APPROXIMATE)
        bitrate_source = BitrateSource.TOTAL_UPPER_BOUND.csharp_name
        if not very_low and bppf < VERY_LOW_MAX_BPPF:
            very_low = True
        elif not very_low and bppf < LOW_MAX_BPPF:
            low = True
        elif not very_low:
            low = True
    else:
        # Without a video-stream bitrate estimate, normal can never be proven.
        if not very_low:
            low = True
        approximate = True
        signal_codes.append(SIGNAL_APPROXIMATE)

    if very_low:
        tier = SourceQualityTier.VERY_LOW
    elif low:
        tier = SourceQualityTier.LOW
    else:
        tier = SourceQualityTier.NORMAL

    metrics: dict[str, float] = {
        "width": float(display_width),
        "height": float(display_height),
        "pixelCount": pixels,
        "rotation": float(normalize_rotation(signals.rotation)),
    }
    if fps is not None:
        metrics["fps"] = round(fps, 6)
    if bppf is not None:
        metrics["bppf"] = round(bppf, 6)
    if signals.video_bitrate_bps is not None:
        metrics["videoBitrateBps"] = float(signals.video_bitrate_bps)
    if signals.total_bitrate_bps is not None:
        metrics["totalBitrateBps"] = float(signals.total_bitrate_bps)

    distinct_signals = _distinct(signal_codes)
    bppf_text = "n/a" if bppf is None else _format_number(bppf)
    fps_text = "n/a" if fps is None else _format_number(fps)
    explanation = (
        f"{tier_name(tier)}: pixels={display_width}x{display_height}, "
        f"fps={fps_text}, bppf={bppf_text}, bitrateSource={bitrate_source}"
    )
    if distinct_signals:
        explanation += ", signals=" + ",".join(distinct_signals)
    if approximate:
        explanation += ", approximate"

    return SourceQualityAssessment(
        tier=tier,
        signals=distinct_signals,
        metrics=metrics,
        explanation=explanation,
        approximate=approximate,
        bitrate_source_label=bitrate_source,
        display_width=display_width,
        display_height=display_height,
        bppf=bppf,
    )


def tier_name(tier: SourceQualityTier) -> str:
    tier = _coerce_tier(tier)
    if tier is SourceQualityTier.VERY_LOW:
        return "very_low"
    if tier is SourceQualityTier.LOW:
        return "low"
    return "normal"


def compute_effective(
    mode: MediaMode, baseline: int, tier: SourceQualityTier, adaptive: bool
) -> EffectiveQuality:
    if _coerce_mode(mode) is MediaMode.IMAGE:
        return compute_effective_image(baseline, tier, adaptive)
    return compute_effective_video(baseline, tier, adaptive)


def compute_effective_image(
    baseline: int, tier: SourceQualityTier, adaptive: bool,
    source_jpeg_quality: int | None = None,
    source_detail_p75: float | None = None,
) -> EffectiveQuality:
    if baseline < 0 or baseline > 100:
        raise ValueError("baseline")
    tier = _coerce_tier(tier)
    if tier is SourceQualityTier.VERY_LOW:
        floor: int | None = VERY_LOW_IMAGE_QUALITY_FLOOR
    elif tier is SourceQualityTier.LOW:
        floor = LOW_IMAGE_QUALITY_FLOOR
    else:
        floor = None

    estimated_source: int | None = None
    source_cap: int | None = None
    if adaptive and source_jpeg_quality is not None:
        try:
            estimated_source = max(1, min(100, int(source_jpeg_quality)))
        except (TypeError, ValueError):
            estimated_source = None
        if estimated_source is not None:
            source_cap = min(
                100, estimated_source + ADAPTIVE_SOURCE_QUALITY_MARGIN
            )

    if not adaptive:
        return EffectiveQuality(
            mode=MediaMode.IMAGE,
            baseline=baseline,
            effective=baseline,
            adaptive_enabled=adaptive,
            tier=tier,
            tier_bound=None,
            reason=(
                f"adaptive off: quality stays at baseline {baseline}; "
                f"tier floor is not applied"
            ),
        )
    if source_detail_p75 is not None:
        detail_score = _coerce_detail_score(source_detail_p75)
        adaptive_floor = max(1, baseline - ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN)
        if detail_score is None:
            effective = max(
                adaptive_floor, min(100, LOSSLESS_DETAIL_FALLBACK_QUALITY)
            )
            reason = (
                f"lossless detail table: detail unavailable -> fallback "
                f"quality {effective}"
            )
        else:
            effective = max(
                adaptive_floor, min(100, lossless_detail_quality(detail_score))
            )
            reason = (
                f"lossless detail table: detail p75 {detail_score:g} "
                f"-> quality {effective}"
            )
        return EffectiveQuality(
            mode=MediaMode.IMAGE,
            baseline=baseline,
            effective=effective,
            adaptive_enabled=adaptive,
            tier=tier,
            tier_bound=None,
            source_quality_bound=None,
            source_detail_p75=detail_score,
            reason=reason,
        )
    if floor is None and source_cap is None:
        return EffectiveQuality(
            mode=MediaMode.IMAGE,
            baseline=baseline,
            effective=baseline,
            adaptive_enabled=adaptive,
            tier=tier,
            tier_bound=None,
            reason=f"normal tier: quality stays at baseline {baseline}",
        )

    effective = baseline if floor is None else min(100, max(baseline, floor))
    source_bound: int | None = None
    reasons = [f"baseline {baseline}"]
    if floor is not None:
        reasons.append(f"{tier_name(tier)} floor {floor}")
    adaptive_floor = max(1, baseline - ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN)
    if source_cap is not None:
        bounded_cap = max(source_cap, adaptive_floor)
        if bounded_cap < effective:
            effective = bounded_cap
            source_bound = bounded_cap
            if source_cap < adaptive_floor:
                reasons.append(
                    f"source JPEG quality {estimated_source} + "
                    f"{ADAPTIVE_SOURCE_QUALITY_MARGIN} hits adaptive floor "
                    f"{adaptive_floor} (baseline {baseline} - "
                    f"{ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN})"
                )
            else:
                reasons.append(
                    f"source JPEG quality {estimated_source} + "
                    f"{ADAPTIVE_SOURCE_QUALITY_MARGIN} caps target at {source_cap}"
                )
    reasons.append(f"-> {effective}")
    return EffectiveQuality(
        mode=MediaMode.IMAGE,
        baseline=baseline,
        effective=effective,
        adaptive_enabled=adaptive,
        tier=tier,
        tier_bound=floor,
        source_quality_bound=source_bound,
        reason=", ".join(reasons),
    )


def compute_effective_video(
    baseline_crf: int, tier: SourceQualityTier, adaptive: bool
) -> EffectiveQuality:
    """v10：有效视频 CRF 纯函数保持预设基线，不再按像素数/bppf 档位压低 CRF。

    ``low_quality`` / ``custom`` 因此严格保持用户参数；``lossless`` / ``general``
    开启源质量自适应时，具体的 CRF / 硬件原生参数由预检阶段针对当前源视频抽段
    试编码 + VMAF/SSIM 选择（``video_quality.select_video_target``），试编码失败或
    关闭自适应时回退到这里的基线。``tier`` 仅继续用于评估/记录与无损跳过判断。
    """
    if baseline_crf < 0 or baseline_crf > 51:
        raise ValueError("baselineCrf")
    tier = _coerce_tier(tier)
    if not adaptive:
        return EffectiveQuality(
            mode=MediaMode.VIDEO,
            baseline=baseline_crf,
            effective=baseline_crf,
            adaptive_enabled=adaptive,
            tier=tier,
            tier_bound=None,
            reason=(
                f"adaptive off: CRF stays at baseline {baseline_crf}; "
                "video preview selection and tier cap are not applied"
            ),
        )
    return EffectiveQuality(
        mode=MediaMode.VIDEO,
        baseline=baseline_crf,
        effective=baseline_crf,
        adaptive_enabled=adaptive,
        tier=tier,
        tier_bound=None,
        reason=(
            f"CRF stays at preset baseline {baseline_crf} ({tier_name(tier)} tier); "
            "quality-policy-v11 keeps video tier CRF caps removed; "
            "lossless/general adaptive selection is performed by encoder preview in preflight"
        ),
    )


def low_gain_threshold(mode: MediaMode, min_saving_ratio: float | None = None) -> float:
    if min_saving_ratio is not None:
        value = float(min_saving_ratio)
        if not 0.0 <= value <= 1.0:
            raise ValueError("min_saving_ratio 必须在 0–1 之间")
        return value
    return (
        IMAGE_LOW_GAIN_THRESHOLD
        if _coerce_mode(mode) is MediaMode.IMAGE
        else VIDEO_LOW_GAIN_THRESHOLD
    )


def saving_ratio(source_bytes: int, output_bytes: int) -> float:
    """Actual saving ratio relative to the source file. Negative when output is larger."""
    if source_bytes <= 0:
        return 0.0
    return (source_bytes - output_bytes) / float(source_bytes)


def meets_low_gain_threshold(
    mode: MediaMode, source_bytes: int, output_bytes: int,
    min_saving_ratio: float | None = None
) -> bool:
    return output_bytes < source_bytes and saving_ratio(
        source_bytes, output_bytes
    ) >= low_gain_threshold(mode, min_saving_ratio)


def _video_adaptive_snapshot_thresholds() -> dict[str, float]:
    values: dict[str, float] = {}
    for mode_name, profile in VIDEO_ADAPTIVE_TARGET_PROFILES.items():
        vmaf_mean, vmaf_min = profile["vmaf"]
        ssim_mean, ssim_min = profile["ssim"]
        crf_low, crf_high = profile["crf_range"]
        values[f"video.adaptive.{mode_name}.vmafMean"] = float(vmaf_mean)
        values[f"video.adaptive.{mode_name}.vmafMinWindow"] = float(vmaf_min)
        values[f"video.adaptive.{mode_name}.ssimMean"] = float(ssim_mean)
        values[f"video.adaptive.{mode_name}.ssimMinWindow"] = float(ssim_min)
        values[f"video.adaptive.{mode_name}.crfMin"] = float(crf_low)
        values[f"video.adaptive.{mode_name}.crfMax"] = float(crf_high)
    return values


def create_snapshot() -> QualityPolicySnapshot:
    return QualityPolicySnapshot(
        version=VERSION,
        thresholds={
            "image.veryLowMaxJpegBytesExclusive": VERY_LOW_MAX_JPEG_BYTES,
            "image.veryLowMaxLongEdgeExclusive": VERY_LOW_MAX_LONG_EDGE_EXCLUSIVE,
            "image.veryLowMaxBpp": VERY_LOW_MAX_BPP,
            "image.lowMaxJpegBytesExclusive": LOW_MAX_JPEG_BYTES,
            "image.lowMaxLongEdgeExclusive": LOW_MAX_LONG_EDGE_EXCLUSIVE,
            "image.lowMaxBpp": LOW_MAX_BPP,
            "image.lowGainMinSavingRatio": IMAGE_LOW_GAIN_THRESHOLD,
            "video.veryLowMaxPixelsExclusive": VERY_LOW_MAX_PIXELS_EXCLUSIVE,
            "video.lowMaxPixelsExclusive": LOW_MAX_PIXELS_EXCLUSIVE,
            "video.veryLowMaxBppf": VERY_LOW_MAX_BPPF,
            "video.lowMaxBppf": LOW_MAX_BPPF,
            "video.lowGainMinSavingRatio": VIDEO_LOW_GAIN_THRESHOLD,
            "lossless.skipVideoBppf": LOSSLESS_SKIP_VIDEO_BPPF,
            **_video_adaptive_snapshot_thresholds(),
        },
        image_floors={
            "very_low": VERY_LOW_IMAGE_QUALITY_FLOOR,
            "low": LOW_IMAGE_QUALITY_FLOOR,
        },
        # 保留 v9 及更早快照字段结构；v10 不再应用视频档位 CRF 上限。
        video_caps={
            "very_low": VERY_LOW_VIDEO_CRF_CAP,
            "low": LOW_VIDEO_CRF_CAP,
        },
        presets={
            name: {"image": values["image"], "video": values["video"]}
            for name, values in PRESET_BASELINES.items()
        },
        notes=(
            "Threshold conditions are strict less-than comparisons. Image size/bpp signals "
            "apply only to lossy JPEG sources; PNG/BMP/TIFF are tiered by resolution only. "
            "Video bitrate is taken from the stream, then packet estimate; the container "
            "total bitrate is only an upper bound and can never prove tier=normal. "
            "Video x265 preset defaults to medium for lossless and fast for other presets; "
            "jobs may override it with any preset from veryslow to ultrafast. "
            "quality-policy-v11: video tier CRF caps (very_low 18 / low 20) remain retained only "
            "as historical snapshot constants and are not applied; low_quality and custom keep "
            "their baseline CRF. Lossless/general with adaptive on select the highest CRF or "
            "lowest hardware quality parameter that meets the measured visual thresholds via "
            "preview encoding; automatic metric mode requires both VMAF and SSIM when both "
            "filters are available (lossless VMAF mean/min 96/94, SSIM 0.992/0.990, CRF 16-24; "
            "general VMAF 95/93, SSIM 0.988/0.985, CRF 18-28), and fall back to the preset "
            "baseline on preview/metric failure. VMAF/SSIM input order is distorted-first, "
            "reference-second as required by the filters. Video encodes/reference clips keep explicit "
            "full-range (scale=in_range=full:out_range=full) when the source is pc/yuvj so "
            "levels/color range are not silently converted to limited. Hardware preview and "
            "final encode use the same backend and native parameters (NVENC cq / VideoToolbox "
            "q:v); community-hardware-v1 mapping is retained for "
            "low_quality/custom/adaptive-off and legacy tasks. "
            "Lossless adaptive JPEG uses the conservative detail-p75 lookup table; "
            "estimated JPEG quality >= 90 is no longer skipped before encoding."
        ),
    )


#: Segmented preflight space-estimate heuristics (uncalibrated community values).
#: Source bitrate/quality is used only to choose a segment; the result is shown as a
#: range and the disk-space peak uses the conservative high bound.
SPACE_VIDEO_REFERENCE_BPPF = {
    "h264": 0.08,
    "hevc": 0.05,
    "av1": 0.045,
    "vp9": 0.055,
}
SPACE_VIDEO_DEFAULT_REFERENCE_BPPF = 0.09
SPACE_VIDEO_BASE_BPPF_AT_CRF18 = 0.075
SPACE_VIDEO_BPPF_EXPONENT = 0.5
SPACE_VIDEO_PRESET_FACTORS = {
    "veryslow": 0.92,
    "slower": 0.94,
    "slow": 0.97,
    "medium": 1.0,
    "fast": 1.08,
    "faster": 1.16,
    "veryfast": 1.24,
    "superfast": 1.32,
    "ultrafast": 1.42,
}
SPACE_VIDEO_HARDWARE_FACTORS = {"nvenc": 1.35, "videotoolbox": 1.30}
SPACE_VIDEO_HIGH_BIT_DEPTH_FACTOR = 1.10
SPACE_VIDEO_RATIO_MIN = 0.05
SPACE_VIDEO_RATIO_MAX = 1.50
SPACE_VIDEO_LOW_FACTOR = 0.65
SPACE_VIDEO_HIGH_FACTOR = 1.50
SPACE_IMAGE_JPEG_EQUAL_QUALITY_RATIO = 0.72
SPACE_IMAGE_QUALITY_HALVING_STEP = 18.0
SPACE_IMAGE_LOSSLESS_RATIOS = {"PNG": 0.72, "TIFF": 0.45, "BMP": 0.12}
SPACE_IMAGE_LOSSY_BASE_PNG_RATIO = 0.25
SPACE_IMAGE_LOSSY_KIND_FACTORS = {"PNG": 1.0, "TIFF": 0.9, "BMP": 0.18}
SPACE_IMAGE_RATIO_MIN = 0.02
SPACE_IMAGE_RATIO_MAX = 2.0
SPACE_IMAGE_LOW_FACTOR = 0.70
SPACE_IMAGE_HIGH_FACTOR = 1.35


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _image_space_bounds(item: SpaceEstimateItem) -> tuple[int, int, int] | None:
    source = max(0, int(item.source_bytes))
    kind = str(item.source_kind or "").strip().upper()
    if kind not in ("JPEG", "PNG", "TIFF", "BMP"):
        return None
    quality = int(item.effective_quality_or_crf)
    if kind == "JPEG":
        source_quality = int(item.jpeg_quality) if item.jpeg_quality is not None else 80
        ratio = SPACE_IMAGE_JPEG_EQUAL_QUALITY_RATIO * (
            2.0 ** ((quality - source_quality) / SPACE_IMAGE_QUALITY_HALVING_STEP)
        )
    elif is_lossless_preset(item.preset):
        ratio = SPACE_IMAGE_LOSSLESS_RATIOS.get(kind, 0.72)
    else:
        base = SPACE_IMAGE_LOSSY_BASE_PNG_RATIO * (
            2.0 ** ((quality - 82) / SPACE_IMAGE_QUALITY_HALVING_STEP)
        )
        ratio = base * SPACE_IMAGE_LOSSY_KIND_FACTORS.get(kind, 1.0)
    ratio = _clamp(ratio, SPACE_IMAGE_RATIO_MIN, SPACE_IMAGE_RATIO_MAX)
    point = int(math.ceil(source * ratio))
    low = int(math.ceil(source * ratio * SPACE_IMAGE_LOW_FACTOR))
    high = int(math.ceil(source * ratio * SPACE_IMAGE_HIGH_FACTOR))
    return low, point, high


def _video_space_bounds(item: SpaceEstimateItem) -> tuple[int, int, int] | None:
    source = max(0, int(item.source_bytes))
    if not (item.source_codec or item.bppf is not None or item.pixel_count > 0):
        return None
    crf = int(item.effective_quality_or_crf)
    passthrough = max(0, min(source, int(item.passthrough_bytes or 0)))
    video_bytes = source - passthrough
    base_bppf = SPACE_VIDEO_BASE_BPPF_AT_CRF18 * (
        2.0 ** ((18 - crf) / 6.0)
    )
    codec = str(item.source_codec or "").strip().lower()
    reference = SPACE_VIDEO_REFERENCE_BPPF.get(
        codec, SPACE_VIDEO_DEFAULT_REFERENCE_BPPF
    )
    bppf = item.bppf
    if bppf is not None and float(bppf) > 0:
        predicted_bppf = base_bppf * (
            (float(bppf) / reference) ** SPACE_VIDEO_BPPF_EXPONENT
        )
        pixels = float(item.pixel_count or 0)
        fps = float(item.fps or 0)
        duration = float(item.duration_seconds or 0)
        if pixels > 0 and fps > 0 and duration > 0 and video_bytes > 0:
            predicted_video = predicted_bppf * pixels * fps * duration / 8.0
            ratio = predicted_video / video_bytes
        else:
            ratio = predicted_bppf / float(bppf)
    else:
        ratio = base_bppf / reference
    if not item.hardware_backend:
        ratio *= SPACE_VIDEO_PRESET_FACTORS.get(
            str(item.x265_preset or "").strip().lower(), 1.0
        )
    ratio *= SPACE_VIDEO_HARDWARE_FACTORS.get(
        str(item.hardware_backend or "").strip().lower(), 1.0
    )
    if item.high_bit_depth:
        ratio *= SPACE_VIDEO_HIGH_BIT_DEPTH_FACTOR
    ratio = _clamp(ratio, SPACE_VIDEO_RATIO_MIN, SPACE_VIDEO_RATIO_MAX)
    estimated_video = int(math.ceil(video_bytes * ratio))
    point = passthrough + estimated_video
    low = passthrough + int(math.ceil(estimated_video * SPACE_VIDEO_LOW_FACTOR))
    high = passthrough + int(math.ceil(estimated_video * SPACE_VIDEO_HIGH_FACTOR))
    return low, point, high


class SpaceEstimator:
    """Segmented, explicitly-estimated output ranges for preflight space checks."""

    @staticmethod
    def estimated_output_ratio(mode: MediaMode, effective: int) -> float:
        if _coerce_mode(mode) is MediaMode.IMAGE:
            ratio = 0.18 + 0.006 * (effective - 40)
        else:
            # Lower CRF means higher quality and therefore a larger estimated output.
            ratio = 0.20 + 0.015 * (32 - effective)
        return min(1.0, max(0.10, ratio))

    @staticmethod
    def estimate_output_bytes(mode: MediaMode, source_bytes: int, effective: int) -> int:
        if source_bytes <= 0:
            return 0
        return int(
            math.ceil(source_bytes * SpaceEstimator.estimated_output_ratio(mode, effective))
        )

    @staticmethod
    def item_output_bounds(item: SpaceEstimateItem) -> tuple[int, int, int]:
        """Return (low, point, high) output bytes for one item."""
        source = max(0, int(item.source_bytes))
        if source <= 0:
            return 0, 0, 0
        mode = _coerce_mode(item.mode)
        bounds = (
            _image_space_bounds(item)
            if mode is MediaMode.IMAGE
            else _video_space_bounds(item)
        )
        if bounds is None:
            point = SpaceEstimator.estimate_output_bytes(
                mode, source, int(item.effective_quality_or_crf)
            )
            return point, point, point
        return bounds

    @staticmethod
    def estimate(
        items: Iterable[SpaceEstimateItem], cleanup_mode: CleanupMode
    ) -> SpaceEstimate:
        positive = [item for item in items if item.source_bytes > 0]
        source = sum(item.source_bytes for item in positive)
        bounds = [SpaceEstimator.item_output_bounds(item) for item in positive]
        output_low = sum(bound[0] for bound in bounds)
        output_point = sum(bound[1] for bound in bounds)
        output_high = sum(bound[2] for bound in bounds)
        after_conversion_peak = source + output_high
        mode = (
            cleanup_mode
            if isinstance(cleanup_mode, CleanupMode)
            else CleanupMode(cleanup_mode)
        )
        if mode is CleanupMode.KEEP_SOURCE:
            peak = output_high
            explanation = "keeps source files: conservative upper-bound sum of all outputs"
        elif mode is CleanupMode.ON_COMMIT:
            max_source = max((item.source_bytes for item in positive), default=0)
            peak = min(after_conversion_peak, output_high + max_source)
            explanation = (
                "immediate cleanup: conservative upper-bound outputs plus one worst-case "
                "in-flight source (capped by the after-conversion peak)"
            )
        else:
            peak = after_conversion_peak
            explanation = (
                "after conversion: every source and its output coexist until the "
                "conversion queue drains (conservative upper-bound outputs)"
            )
        return SpaceEstimate(
            peak_bytes=peak,
            estimated_output_bytes=output_point,
            source_bytes=source,
            explanation=explanation,
            estimated_output_bytes_low=output_low,
            estimated_output_bytes_high=output_high,
        )

    # C# spelling aliases (the names above are already staticmethod objects).
    EstimatedOutputRatio = estimated_output_ratio
    EstimateOutputBytes = estimate_output_bytes
    ItemOutputBounds = item_output_bounds
    Estimate = estimate


estimated_output_ratio = SpaceEstimator.estimated_output_ratio
estimate_output_bytes = SpaceEstimator.estimate_output_bytes
space_estimate = SpaceEstimator.estimate


class QualityPolicy:
    """PascalCase namespace mirroring the C# static class (plus Python names)."""

    Version = VERSION
    VERSION = VERSION
    DefaultImageQuality = DEFAULT_IMAGE_QUALITY
    DefaultVideoCrf = DEFAULT_VIDEO_CRF
    KiB = KIB
    MiB = MIB
    VeryLowMaxJpegBytes = VERY_LOW_MAX_JPEG_BYTES
    VeryLowMaxLongEdgeExclusive = VERY_LOW_MAX_LONG_EDGE_EXCLUSIVE
    VeryLowMaxBpp = VERY_LOW_MAX_BPP
    LowMaxJpegBytes = LOW_MAX_JPEG_BYTES
    LowMaxLongEdgeExclusive = LOW_MAX_LONG_EDGE_EXCLUSIVE
    LowMaxBpp = LOW_MAX_BPP
    VeryLowMaxPixelsExclusive = VERY_LOW_MAX_PIXELS_EXCLUSIVE
    LowMaxPixelsExclusive = LOW_MAX_PIXELS_EXCLUSIVE
    VeryLowMaxBppf = VERY_LOW_MAX_BPPF
    LowMaxBppf = LOW_MAX_BPPF
    VeryLowImageQualityFloor = VERY_LOW_IMAGE_QUALITY_FLOOR
    LowImageQualityFloor = LOW_IMAGE_QUALITY_FLOOR
    VeryLowVideoCrfCap = VERY_LOW_VIDEO_CRF_CAP
    LowVideoCrfCap = LOW_VIDEO_CRF_CAP
    VideoAdaptiveTargetProfiles = VIDEO_ADAPTIVE_TARGET_PROFILES
    VideoAdaptivePresets = VIDEO_ADAPTIVE_PRESETS
    DefaultPreset = DEFAULT_PRESET
    Presets = PRESET_BASELINES
    LosslessImageQuality = LOSSLESS_IMAGE_QUALITY
    LosslessVideoCrf = LOSSLESS_VIDEO_CRF
    LosslessSkipVideoBppf = LOSSLESS_SKIP_VIDEO_BPPF
    AdaptiveImageQualityFloorMargin = ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN
    AdaptiveSourceQualityMargin = ADAPTIVE_SOURCE_QUALITY_MARGIN
    LosslessDetailTable = LOSSLESS_DETAIL_TABLE
    LosslessDetailFallbackQuality = LOSSLESS_DETAIL_FALLBACK_QUALITY
    LosslessDetailQuality = staticmethod(lossless_detail_quality)
    IsLosslessPreset = staticmethod(is_lossless_preset)
    PresetBaseline = staticmethod(preset_baseline)
    DefaultX265Preset = staticmethod(default_x265_preset)
    ResolveX265Preset = staticmethod(resolve_x265_preset)
    is_lossless_preset = staticmethod(is_lossless_preset)
    preset_baseline = staticmethod(preset_baseline)
    default_x265_preset = staticmethod(default_x265_preset)
    resolve_x265_preset = staticmethod(resolve_x265_preset)
    ImageLowGainThreshold = IMAGE_LOW_GAIN_THRESHOLD
    VideoLowGainThreshold = VIDEO_LOW_GAIN_THRESHOLD
    DefaultMinSavingRatio = DEFAULT_MIN_SAVING_RATIO
    SignalSmallJpeg = SIGNAL_SMALL_JPEG
    SignalSmallDimension = SIGNAL_SMALL_DIMENSION
    SignalLowBpp = SIGNAL_LOW_BPP
    SignalSmallPixelCount = SIGNAL_SMALL_PIXEL_COUNT
    SignalLowVideoBitrate = SIGNAL_LOW_VIDEO_BITRATE
    SignalTotalUpperBound = SIGNAL_TOTAL_UPPER_BOUND
    SignalApproximate = SIGNAL_APPROXIMATE

    EvaluateImage = staticmethod(evaluate_image)
    EvaluateVideo = staticmethod(evaluate_video)
    NormalizeRotation = staticmethod(normalize_rotation)
    DisplayDimensions = staticmethod(display_dimensions)
    TierName = staticmethod(tier_name)
    ComputeEffective = staticmethod(compute_effective)
    ComputeEffectiveImage = staticmethod(compute_effective_image)
    ComputeEffectiveVideo = staticmethod(compute_effective_video)
    LowGainThreshold = staticmethod(low_gain_threshold)
    SavingRatio = staticmethod(saving_ratio)
    MeetsLowGainThreshold = staticmethod(meets_low_gain_threshold)
    CreateSnapshot = staticmethod(create_snapshot)

    # snake_case static aliases for consistency with the module functions.
    evaluate_image = staticmethod(evaluate_image)
    evaluate_video = staticmethod(evaluate_video)
    normalize_rotation = staticmethod(normalize_rotation)
    display_dimensions = staticmethod(display_dimensions)
    tier_name = staticmethod(tier_name)
    compute_effective = staticmethod(compute_effective)
    compute_effective_image = staticmethod(compute_effective_image)
    compute_effective_video = staticmethod(compute_effective_video)
    low_gain_threshold = staticmethod(low_gain_threshold)
    saving_ratio = staticmethod(saving_ratio)
    meets_low_gain_threshold = staticmethod(meets_low_gain_threshold)
    create_snapshot = staticmethod(create_snapshot)


# PascalCase module-level aliases (C# method names).
EvaluateImage = evaluate_image
EvaluateVideo = evaluate_video
NormalizeRotation = normalize_rotation
DisplayDimensions = display_dimensions
TierName = tier_name
ComputeEffective = compute_effective
ComputeEffectiveImage = compute_effective_image
ComputeEffectiveVideo = compute_effective_video
LowGainThreshold = low_gain_threshold
SavingRatio = saving_ratio
MeetsLowGainThreshold = meets_low_gain_threshold
CreateSnapshot = create_snapshot


__all__ = [
    "VERSION",
    "DEFAULT_IMAGE_QUALITY",
    "DEFAULT_VIDEO_CRF",
    "DEFAULT_PRESET",
    "PRESET_BASELINES",
    "LOSSLESS_IMAGE_QUALITY",
    "LOSSLESS_VIDEO_CRF",
    "LOSSLESS_SKIP_VIDEO_BPPF",
    "ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN",
    "ADAPTIVE_SOURCE_QUALITY_MARGIN",
    "LOSSLESS_DETAIL_TABLE",
    "LOSSLESS_DETAIL_FALLBACK_QUALITY",
    "LOSSLESS_IMAGE_MODES",
    "LOSSLESS_SKIP_VIDEO_CODECS",
    "X265_PRESETS",
    "X265_PRESET_AUTO",
    "default_x265_preset",
    "resolve_x265_preset",
    "is_lossless_preset",
    "preset_baseline",
    "lossless_detail_quality",
    "video_lossless_skip_reason",
    "KIB",
    "MIB",
    "VERY_LOW_MAX_JPEG_BYTES",
    "VERY_LOW_MAX_LONG_EDGE_EXCLUSIVE",
    "VERY_LOW_MAX_BPP",
    "LOW_MAX_JPEG_BYTES",
    "LOW_MAX_LONG_EDGE_EXCLUSIVE",
    "LOW_MAX_BPP",
    "VERY_LOW_MAX_PIXELS_EXCLUSIVE",
    "LOW_MAX_PIXELS_EXCLUSIVE",
    "VERY_LOW_MAX_BPPF",
    "LOW_MAX_BPPF",
    "VERY_LOW_IMAGE_QUALITY_FLOOR",
    "LOW_IMAGE_QUALITY_FLOOR",
    "VERY_LOW_VIDEO_CRF_CAP",
    "LOW_VIDEO_CRF_CAP",
    "VIDEO_ADAPTIVE_TARGET_PROFILES",
    "VIDEO_ADAPTIVE_PRESETS",
    "DEFAULT_MIN_SAVING_RATIO",
    "IMAGE_LOW_GAIN_THRESHOLD",
    "VIDEO_LOW_GAIN_THRESHOLD",
    "SIGNAL_SMALL_JPEG",
    "SIGNAL_SMALL_DIMENSION",
    "SIGNAL_LOW_BPP",
    "SIGNAL_SMALL_PIXEL_COUNT",
    "SIGNAL_LOW_VIDEO_BITRATE",
    "SIGNAL_TOTAL_UPPER_BOUND",
    "SIGNAL_APPROXIMATE",
    "evaluate_image",
    "evaluate_video",
    "normalize_rotation",
    "display_dimensions",
    "tier_name",
    "compute_effective",
    "compute_effective_image",
    "compute_effective_video",
    "low_gain_threshold",
    "saving_ratio",
    "meets_low_gain_threshold",
    "create_snapshot",
    "SpaceEstimator",
    "SpaceEstimateItem",
    "SpaceEstimate",
    "QualityPolicy",
    "EvaluateImage",
    "EvaluateVideo",
    "NormalizeRotation",
    "DisplayDimensions",
    "TierName",
    "ComputeEffective",
    "ComputeEffectiveImage",
    "ComputeEffectiveVideo",
    "LowGainThreshold",
    "SavingRatio",
    "MeetsLowGainThreshold",
    "CreateSnapshot",
    "estimated_output_ratio",
    "estimate_output_bytes",
    "space_estimate",
]
