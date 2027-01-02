"""Python port of tests/MediaSlim.Tests/QualityPolicyTests.cs (quality-policy-v11)."""

import pytest

from mediaslim.core.models import (
    BitrateSource,
    CleanupMode,
    EffectiveQuality,
    ErrorCodes,
    ImageHeader,
    ImageQualitySignals,
    MediaMode,
    MetadataComparisonResult,
    SourceQualityTier,
    SpaceEstimateItem,
    VideoProbe,
    VideoQualitySignals,
    VideoStreamInfo,
)
from mediaslim.core.quality import (
    SIGNAL_APPROXIMATE,
    SIGNAL_LOW_BPP,
    SIGNAL_LOW_VIDEO_BITRATE,
    SIGNAL_SMALL_DIMENSION,
    SIGNAL_SMALL_JPEG,
    SIGNAL_SMALL_PIXEL_COUNT,
    SIGNAL_TOTAL_UPPER_BOUND,
    DEFAULT_PRESET,
    PRESET_BASELINES,
    VIDEO_ADAPTIVE_PRESETS,
    VIDEO_ADAPTIVE_TARGET_PROFILES,
    QualityPolicy,
    compute_effective,
    compute_effective_image,
    compute_effective_video,
    create_snapshot,
    resolve_x265_preset,
    display_dimensions,
    evaluate_image,
    evaluate_video,
    lossless_detail_quality,
    is_lossless_preset,
    low_gain_threshold,
    meets_low_gain_threshold,
    normalize_rotation,
    preset_baseline,
    saving_ratio,
    tier_name,
    video_lossless_skip_reason,
)


def Img(bytes_, w, h, lossy=True):
    return evaluate_image(
        ImageQualitySignals(
            file_size_bytes=bytes_, width=w, height=h, is_lossy=lossy
        )
    )


def Vid(w, h, fps, bitrate, source, total=None, rotation=0):
    return evaluate_video(
        VideoQualitySignals(
            width=w,
            height=h,
            average_frame_rate=fps,
            video_bitrate_bps=bitrate,
            bitrate_source=source,
            total_bitrate_bps=total,
            rotation=rotation,
        )
    )


def test_image_small_jpeg_is_very_low_and_gets_quality_93_floor():
    a = Img(100_000, 1600, 1200)
    assert a.tier == SourceQualityTier.VERY_LOW
    assert SIGNAL_SMALL_JPEG in a.signals
    assert a.bpp == pytest.approx(100_000 * 8.0 / (1600 * 1200), abs=1e-5)
    e = compute_effective_image(82, a.tier, adaptive=True)
    assert e.effective == 93
    assert e.baseline == 82
    assert e.tier_bound == 93


def test_image_jpeg_size_boundaries_are_strict_less_than():
    assert Img(524287, 2000, 2000).tier == SourceQualityTier.VERY_LOW
    assert Img(524288, 2000, 2000).tier == SourceQualityTier.LOW
    assert Img(1048575, 2000, 2000).tier == SourceQualityTier.LOW
    assert Img(1048576, 2000, 2000).tier == SourceQualityTier.NORMAL


def test_image_bpp_signals_can_trigger_on_large_files():
    assert Img(1_999_999, 8000, 8000).tier == SourceQualityTier.VERY_LOW
    low = Img(2_000_000, 8000, 8000)
    assert low.tier == SourceQualityTier.LOW
    assert SIGNAL_LOW_BPP in low.signals
    assert SIGNAL_SMALL_JPEG not in low.signals
    # 0.5 bpp is not < 0.5; the size/low-edge signals are far above their limits here.
    assert Img(4_000_000, 8000, 8000).tier == SourceQualityTier.NORMAL


def test_image_long_edge_boundaries():
    assert Img(4_000_000, 1279, 720).tier == SourceQualityTier.VERY_LOW
    assert Img(4_000_000, 1280, 720).tier == SourceQualityTier.LOW
    assert Img(8_000_000, 1919, 1080).tier == SourceQualityTier.LOW
    assert Img(8_000_000, 1920, 1080).tier == SourceQualityTier.NORMAL


def test_lossless_images_ignore_size_and_bpp_signals():
    assert Img(1, 2000, 2000, lossy=False).tier == SourceQualityTier.NORMAL
    assert Img(1, 1600, 1200, lossy=False).tier == SourceQualityTier.LOW
    assert Img(1, 1279, 800, lossy=False).tier == SourceQualityTier.VERY_LOW
    a = Img(1024, 3000, 3000, lossy=False)
    assert SIGNAL_SMALL_JPEG not in a.signals
    assert SIGNAL_LOW_BPP not in a.signals
    # Resolution signals still apply to lossless sources.
    assert SIGNAL_SMALL_DIMENSION in Img(1, 1600, 1200, lossy=False).signals


def test_image_effective_quality_never_lowers_baseline():
    assert compute_effective_image(95, SourceQualityTier.VERY_LOW, True).effective == 95
    assert (
        min(100, compute_effective_image(100, SourceQualityTier.VERY_LOW, True).effective)
        == 100
    )
    assert compute_effective_image(82, SourceQualityTier.NORMAL, True).effective == 82
    assert compute_effective_image(82, SourceQualityTier.LOW, True).effective == 90
    assert compute_effective_image(82, SourceQualityTier.VERY_LOW, False).effective == 82
    assert (
        compute_effective_image(82, SourceQualityTier.VERY_LOW, False).tier_bound is None
    )
    assert compute_effective_image(70, SourceQualityTier.VERY_LOW, True).effective == 93
    normal = compute_effective_image(82, SourceQualityTier.NORMAL, True)
    assert normal.tier_bound is None
    off = compute_effective_image(82, SourceQualityTier.VERY_LOW, False)
    assert "adaptive off" in off.reason
    assert "not applied" in off.reason


def test_image_adaptive_caps_target_quality_to_source_jpeg_quality():
    # WebP gets the cross-codec margin (+15) on top of the JPEG quality estimate.
    capped = compute_effective_image(95, SourceQualityTier.NORMAL, True, source_jpeg_quality=78)
    assert capped.effective == 93
    assert capped.source_quality_bound == 93
    assert "source JPEG quality 78" in capped.reason
    assert "+ 15" in capped.reason
    # Adaptive off ignores the source-quality cap and keeps baseline.
    off = compute_effective_image(95, SourceQualityTier.NORMAL, False, source_jpeg_quality=78)
    assert off.effective == 95
    assert off.source_quality_bound is None
    # A high-quality source never raises the target above baseline.
    high = compute_effective_image(95, SourceQualityTier.NORMAL, True, source_jpeg_quality=98)
    assert high.effective == 95
    assert high.source_quality_bound is None
    # A source at estimate 80 maps to WebP 95 and keeps the baseline uncapped.
    source80 = compute_effective_image(95, SourceQualityTier.NORMAL, True, source_jpeg_quality=80)
    assert source80.effective == 95 and source80.source_quality_bound is None
    assert (
        compute_effective_image(
            95, SourceQualityTier.NORMAL, True, source_jpeg_quality=70
        ).effective
        == 85
    )
    # Source-quality capping never drops below preset baseline - 20 (lossless 95 -> 75).
    low_source = compute_effective_image(
        95, SourceQualityTier.NORMAL, True, source_jpeg_quality=0
    )
    assert low_source.effective == 75
    assert low_source.source_quality_bound == 75
    assert "source JPEG quality 1" in low_source.reason
    assert "adaptive floor 75" in low_source.reason
    assert (
        compute_effective_image(
            95, SourceQualityTier.NORMAL, True, source_jpeg_quality=50
        ).effective
        == 75
    )
    assert (
        compute_effective_image(
            95, SourceQualityTier.NORMAL, True, source_jpeg_quality=60
        ).effective
        == 75
    )
    floor_at_75 = compute_effective_image(
        95, SourceQualityTier.NORMAL, True, source_jpeg_quality=75
    )
    assert floor_at_75.effective == 90 and floor_at_75.source_quality_bound == 90
    above_floor = compute_effective_image(
        95, SourceQualityTier.NORMAL, True, source_jpeg_quality=76
    )
    assert above_floor.effective == 91 and above_floor.source_quality_bound == 91
    assert (
        compute_effective_image(
            95, SourceQualityTier.VERY_LOW, True, source_jpeg_quality=50
        ).effective
        == 75
    )
    general_floor = compute_effective_image(
        82, SourceQualityTier.NORMAL, True, source_jpeg_quality=30
    )
    assert general_floor.effective == 62 and general_floor.source_quality_bound == 62
    general_above_floor = compute_effective_image(
        82, SourceQualityTier.NORMAL, True, source_jpeg_quality=50
    )
    assert general_above_floor.effective == 65
    assert general_above_floor.source_quality_bound == 65
    assert (
        compute_effective_image(
            95, SourceQualityTier.NORMAL, True, source_jpeg_quality=200
        ).effective
        == 95
    )


def test_lossless_detail_table_maps_detail_p75_to_conservative_quality():
    assert lossless_detail_quality(None) == 95
    assert lossless_detail_quality(0) == 98
    assert lossless_detail_quality(1.0) == 98
    assert lossless_detail_quality(1.01) == 93
    assert lossless_detail_quality(10.0) == 93
    assert lossless_detail_quality(50.0) == 93
    assert lossless_detail_quality(50.01) == 92
    assert lossless_detail_quality(150.0) == 92
    assert lossless_detail_quality(150.01) == 88
    assert lossless_detail_quality(500.0) == 88
    assert lossless_detail_quality(500.01) == 85
    assert lossless_detail_quality(100000) == 85
    assert lossless_detail_quality(float("inf")) == 85
    assert lossless_detail_quality(float("nan")) == 95

    table = compute_effective_image(
        95, SourceQualityTier.VERY_LOW, True, source_detail_p75=0.0
    )
    assert table.effective == 98
    assert table.source_detail_p75 == 0.0
    assert table.tier_bound is None and table.source_quality_bound is None
    assert "lossless detail table" in table.reason

    # The calibrated table supersedes heuristic tier floors and source caps.
    mid = compute_effective_image(
        95, SourceQualityTier.VERY_LOW, True,
        source_jpeg_quality=80, source_detail_p75=2.0,
    )
    assert mid.effective == 93
    low = compute_effective_image(
        95, SourceQualityTier.LOW, True, source_jpeg_quality=99, source_detail_p75=777.0
    )
    assert low.effective == 85
    assert low.source_quality_bound is None
    # Unavailable detail score falls back to the named 95 fallback, not q98.
    unavailable = compute_effective_image(
        95, SourceQualityTier.NORMAL, True, source_detail_p75=float("nan")
    )
    assert unavailable.effective == 95
    assert unavailable.source_detail_p75 is None
    assert "fallback" in unavailable.reason
    # Adaptive off still keeps the baseline and ignores the detail table.
    off = compute_effective_image(
        95, SourceQualityTier.NORMAL, False, source_detail_p75=777.0
    )
    assert off.effective == 95 and off.source_detail_p75 is None


def test_video_pixels_use_display_dimensions_and_v10_has_no_tier_crf_cap():
    normal = Vid(1920, 1080, 30, 20_000_000, BitrateSource.STREAM)
    assert normal.tier == SourceQualityTier.NORMAL
    assert compute_effective_video(24, normal.tier, True).effective == 24
    low = Vid(1280, 720, 25, 5_000_000, BitrateSource.STREAM)
    assert low.tier == SourceQualityTier.LOW
    assert compute_effective_video(24, low.tier, True).effective == 24
    very_low = Vid(1279, 720, 25, 5_000_000, BitrateSource.STREAM)
    assert very_low.tier == SourceQualityTier.VERY_LOW
    # v10：tier 仍被评估并记录，但不再把有效 CRF 压到 18/20。
    assert compute_effective_video(24, very_low.tier, True).effective == 24
    # low_quality / custom 基线严格保持，不被 tier cap 抬高质量。
    assert compute_effective_video(27, very_low.tier, True).effective == 27
    assert compute_effective_video(27, low.tier, True).effective == 27
    assert compute_effective_video(35, very_low.tier, True).effective == 35
    assert compute_effective_video(35, low.tier, True).effective == 35
    assert compute_effective_video(24, very_low.tier, True).tier_bound is None
    assert Vid(1919, 1080, 30, 50_000_000, BitrateSource.STREAM).tier == SourceQualityTier.LOW
    # 1280x720 is exactly 921,600 pixels, so it is not very_low from pixel count.
    assert SIGNAL_SMALL_PIXEL_COUNT in low.signals
    assert SIGNAL_SMALL_PIXEL_COUNT in very_low.signals


def test_video_bppf_boundaries():
    low_threshold_rate = 1_866_240  # 0.03 bppf at 1920x1080, 30 fps
    assert (
        Vid(1920, 1080, 30, low_threshold_rate - 1, BitrateSource.STREAM).tier
        == SourceQualityTier.VERY_LOW
    )
    assert (
        Vid(1920, 1080, 30, low_threshold_rate, BitrateSource.STREAM).tier
        == SourceQualityTier.LOW
    )
    assert (
        Vid(1920, 1080, 30, 3_732_479, BitrateSource.STREAM).tier
        == SourceQualityTier.LOW
    )
    assert (
        Vid(1920, 1080, 30, 3_732_480, BitrateSource.STREAM).tier
        == SourceQualityTier.NORMAL
    )
    assert (
        Vid(1920, 1080, 30, 20_000_000, BitrateSource.STREAM).tier
        == SourceQualityTier.NORMAL
    )
    assert SIGNAL_LOW_VIDEO_BITRATE in Vid(
        1920, 1080, 30, low_threshold_rate, BitrateSource.STREAM
    ).signals


def test_total_bitrate_is_only_an_upper_bound_and_never_proves_normal():
    # total bppf 0.02 -> very_low; 0.05 -> low; 0.2 (above threshold) -> still low, approximate
    total = 2_073_600 * 30
    vl = Vid(
        1920, 1080, 30, None, BitrateSource.TOTAL_UPPER_BOUND, int(total * 0.02)
    )
    assert vl.tier == SourceQualityTier.VERY_LOW
    assert vl.approximate is True
    assert SIGNAL_TOTAL_UPPER_BOUND in vl.signals
    low = Vid(
        1920, 1080, 30, None, BitrateSource.TOTAL_UPPER_BOUND, int(total * 0.05)
    )
    assert low.tier == SourceQualityTier.LOW
    high_total = Vid(
        1920, 1080, 30, None, BitrateSource.TOTAL_UPPER_BOUND, int(total * 0.2)
    )
    assert high_total.tier == SourceQualityTier.LOW
    assert high_total.approximate is True
    assert "TotalUpperBound" in high_total.bitrate_source_label
    assert normalize_rotation(-90) == normalize_rotation(270)
    # A total bitrate never adds the precise video-bitrate signal.
    assert SIGNAL_LOW_VIDEO_BITRATE not in high_total.signals
    assert SIGNAL_APPROXIMATE in high_total.signals


def test_missing_video_bitrate_or_fps_never_yields_normal():
    none = Vid(1920, 1080, 30, None, BitrateSource.NONE)
    assert none.tier == SourceQualityTier.LOW
    assert none.approximate is True
    no_fps = Vid(
        1920, 1080, 0, 50_000_000, BitrateSource.STREAM, 50_000_000
    )
    assert no_fps.tier == SourceQualityTier.LOW
    assert no_fps.approximate is True

    # Packet estimate is an estimate but may still prove normal above both thresholds.
    packet = Vid(1920, 1080, 30, 20_000_000, BitrateSource.PACKET_ESTIMATE)
    assert packet.tier == SourceQualityTier.NORMAL
    assert packet.approximate is True
    assert SIGNAL_APPROXIMATE in packet.signals

    # A Stream bitrate with missing fps cannot be trusted as precise; total bitrate
    # does not rescue it because fps is missing too: still conservative low.
    assert no_fps.approximate is True


def test_video_rotation_swaps_display_dimensions_but_not_pixel_count():
    a = Vid(1920, 1080, 30, 20_000_000, BitrateSource.STREAM, rotation=90)
    assert a.display_width == 1080
    assert a.display_height == 1920
    assert a.metrics["pixelCount"] == 1920.0 * 1080
    assert (
        Vid(1920, 1080, 30, 20_000_000, BitrateSource.STREAM, rotation=-90).display_width
        == 1080
    )
    assert display_dimensions(1920, 1080, 450) == (1080, 1920)
    assert display_dimensions(1920, 1080, 360) == (1920, 1080)
    assert normalize_rotation(-450) == 270


def test_video_adaptive_off_and_on_without_preview_keep_preset_baseline():
    assert compute_effective_video(16, SourceQualityTier.LOW, True).effective == 16
    assert compute_effective_video(24, SourceQualityTier.NORMAL, True).effective == 24
    assert compute_effective_video(30, SourceQualityTier.VERY_LOW, False).effective == 30
    # v10：自适应开启但纯函数路径没有试编码结果，保持基线，由预检选择器决定目标。
    assert compute_effective_video(24, SourceQualityTier.LOW, True).effective == 24
    assert compute_effective_video(24, SourceQualityTier.VERY_LOW, True).effective == 24
    assert compute_effective_video(27, SourceQualityTier.VERY_LOW, True).effective == 27
    off = compute_effective_video(24, SourceQualityTier.VERY_LOW, False)
    assert off.tier_bound is None
    assert "adaptive off" in off.reason
    assert "tier cap" in off.reason
    on = compute_effective_video(21, SourceQualityTier.NORMAL, True)
    assert on.effective == 21
    assert on.tier_bound is None
    assert "quality-policy-v11" in on.reason
    assert "tier CRF caps" in on.reason
    assert "preview" in on.reason


def test_low_gain_defaults_to_ten_percent_and_can_be_overridden():
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 90) is True
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 91) is False
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 100) is False
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 120) is False
    assert meets_low_gain_threshold(MediaMode.VIDEO, 100, 90) is True
    assert meets_low_gain_threshold(MediaMode.VIDEO, 100, 91) is False
    assert low_gain_threshold(MediaMode.IMAGE) == 0.10
    assert low_gain_threshold(MediaMode.VIDEO) == 0.10
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 86, 0.15) is False
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 86, 0.10) is True
    with pytest.raises(ValueError):
        low_gain_threshold(MediaMode.IMAGE, 1.5)
    assert saving_ratio(100, 120) < 0
    assert saving_ratio(0, 0) == 0
    assert saving_ratio(-10, 5) == 0
    # Adaptive raising quality can make a file fail the threshold, never the reverse.
    e = compute_effective_image(75, SourceQualityTier.VERY_LOW, True)
    assert e.effective == 93
    assert meets_low_gain_threshold(MediaMode.IMAGE, 100, 91) is False


def test_quality_policy_snapshot_contains_version_thresholds_and_bounds():
    snap = create_snapshot()
    assert snap.version == "quality-policy-v11"
    assert snap.image_floors["very_low"] == 93
    assert snap.image_floors["low"] == 90
    # v10 保留历史快照字段；这些上限不再应用于有效 CRF（仅记录/兼容旧报告）。
    assert snap.video_caps["very_low"] == 18
    assert snap.video_caps["low"] == 20
    assert snap.thresholds["video.veryLowMaxPixelsExclusive"] == 921_600
    assert snap.thresholds["video.lowMaxPixelsExclusive"] == 2_073_600
    assert snap.thresholds["image.veryLowMaxJpegBytesExclusive"] == 0.5 * 1024 * 1024
    assert snap.thresholds["video.lowMaxBppf"] == 0.06
    assert "lossless.skipJpegQuality" not in snap.thresholds
    assert snap.thresholds["lossless.skipVideoBppf"] == 0.15
    # v10 视频源质量自适应阈值与 CRF 候选范围进入策略快照。
    assert snap.thresholds["video.adaptive.lossless.vmafMean"] == 96.0
    assert snap.thresholds["video.adaptive.lossless.vmafMinWindow"] == 94.0
    assert snap.thresholds["video.adaptive.lossless.ssimMean"] == 0.992
    assert snap.thresholds["video.adaptive.lossless.ssimMinWindow"] == 0.990
    assert snap.thresholds["video.adaptive.lossless.crfMin"] == 16
    assert snap.thresholds["video.adaptive.lossless.crfMax"] == 24
    assert snap.thresholds["video.adaptive.general.vmafMean"] == 95.0
    assert snap.thresholds["video.adaptive.general.vmafMinWindow"] == 93.0
    assert snap.thresholds["video.adaptive.general.ssimMean"] == 0.988
    assert snap.thresholds["video.adaptive.general.ssimMinWindow"] == 0.985
    assert snap.thresholds["video.adaptive.general.crfMin"] == 18
    assert snap.thresholds["video.adaptive.general.crfMax"] == 28
    assert snap.presets["lossless"] == {"image": 95, "video": 18}
    assert snap.presets["general"] == {"image": 82, "video": 24}
    assert snap.presets["low_quality"] == {"image": 75, "video": 27}
    assert len(snap.thresholds) == 25
    assert "strict less-than" in snap.notes
    assert "can never prove tier=normal" in snap.notes
    assert "quality-policy-v11" in snap.notes
    assert "not applied" in snap.notes
    assert "VMAF" in snap.notes and "SSIM" in snap.notes
    # The snapshot is a fresh copy: callers cannot mutate policy state.
    snap.thresholds["video.lowMaxBppf"] = 99
    assert create_snapshot().thresholds["video.lowMaxBppf"] == 0.06


def test_video_adaptive_profiles_match_video_quality_module():
    from mediaslim import video_quality

    assert VIDEO_ADAPTIVE_TARGET_PROFILES == video_quality.TARGET_PROFILES
    assert VIDEO_ADAPTIVE_PRESETS == frozenset({"lossless", "general"})
    assert QualityPolicy.VideoAdaptiveTargetProfiles == VIDEO_ADAPTIVE_TARGET_PROFILES
    assert QualityPolicy.VideoAdaptivePresets == VIDEO_ADAPTIVE_PRESETS


def test_quality_policy_constant_surface_and_csharp_aliases():
    assert QualityPolicy.Version == "quality-policy-v11"
    assert QualityPolicy.DefaultImageQuality == 82
    assert QualityPolicy.DefaultVideoCrf == 24
    assert QualityPolicy.VeryLowImageQualityFloor == 93
    assert QualityPolicy.VeryLowVideoCrfCap == 18
    assert QualityPolicy.AdaptiveImageQualityFloorMargin == 20
    assert QualityPolicy.AdaptiveSourceQualityMargin == 15
    assert QualityPolicy.LosslessDetailFallbackQuality == 95
    assert QualityPolicy.LosslessDetailQuality(0.5) == 98
    a = QualityPolicy.EvaluateImage(
        ImageQualitySignals(file_size_bytes=100_000, width=1600, height=1200, is_lossy=True)
    )
    assert a.tier == SourceQualityTier.VERY_LOW
    assert QualityPolicy.TierName(SourceQualityTier.VERY_LOW) == "very_low"
    assert QualityPolicy.LowGainThreshold(MediaMode.VIDEO) == 0.10
    assert QualityPolicy.CreateSnapshot().version == "quality-policy-v11"
    # snake_case functions also exist as class attributes.
    assert QualityPolicy.evaluate_image is evaluate_image
    # Default policy version is stamped on assessments and effective params.
    assert a.policy_version == "quality-policy-v11"
    assert (
        compute_effective(MediaMode.IMAGE, 82, SourceQualityTier.LOW, True).policy_version
        == "quality-policy-v11"
    )


def test_compute_effective_dispatch_and_argument_validation():
    assert compute_effective(MediaMode.IMAGE, 82, SourceQualityTier.LOW, True).effective == 90
    assert compute_effective(MediaMode.VIDEO, 24, SourceQualityTier.LOW, True).effective == 24
    for bad in (-1, 101):
        with pytest.raises(ValueError):
            compute_effective_image(bad, SourceQualityTier.NORMAL, True)
    for bad in (-1, 52):
        with pytest.raises(ValueError):
            compute_effective_video(bad, SourceQualityTier.NORMAL, True)
    # Boundary values are valid.
    assert compute_effective_image(0, SourceQualityTier.VERY_LOW, True).effective == 93
    assert compute_effective_image(100, SourceQualityTier.VERY_LOW, True).effective == 100
    assert compute_effective_video(0, SourceQualityTier.LOW, True).effective == 0
    assert compute_effective_video(51, SourceQualityTier.LOW, True).effective == 51
    with pytest.raises(ValueError):
        evaluate_image(ImageQualitySignals(file_size_bytes=10, width=0, height=10))
    with pytest.raises(ValueError):
        evaluate_image(ImageQualitySignals(file_size_bytes=-1, width=10, height=10))
    with pytest.raises(ValueError):
        evaluate_video(VideoQualitySignals(width=0, height=10))


def test_quality_assessment_metrics_and_explanations():
    a = Img(100_000, 1600, 1200)
    assert a.metrics["fileSizeBytes"] == 100_000
    assert a.metrics["width"] == 1600
    assert a.metrics["height"] == 1200
    assert a.metrics["longEdge"] == 1600
    assert a.metrics["pixelCount"] == 1600.0 * 1200
    assert a.metrics["bpp"] == round(a.bpp, 6)
    assert a.metrics["isLossy"] == 1
    assert a.explanation.startswith("very_low: ")
    assert "SMALL_JPEG" in a.explanation
    assert a.signals == [SIGNAL_SMALL_JPEG, SIGNAL_LOW_BPP, SIGNAL_SMALL_DIMENSION]
    normal = Img(4_000_000, 8000, 8000)
    assert normal.explanation.startswith("normal: long edge 8000px")
    lossless = Img(1, 3000, 3000, lossy=False)
    assert "(lossless: size/bpp signals ignored)" in lossless.explanation
    assert lossless.metrics["isLossy"] == 0
    v = Vid(1920, 1080, 30, 20_000_000, BitrateSource.STREAM)
    assert v.metrics["width"] == 1920
    assert v.metrics["height"] == 1080
    assert v.metrics["fps"] == 30
    assert v.metrics["videoBitrateBps"] == 20_000_000
    assert "bitrateSource=Stream" in v.explanation
    assert v.bitrate_source_label == "Stream"
    assert v.approximate is False


def test_enum_and_code_models():
    assert MediaMode.IMAGE.value == "IMAGE"
    assert str(MediaMode.IMAGE) == "IMAGE"
    assert MediaMode.Image is MediaMode.IMAGE
    assert MediaMode("Video") is MediaMode.VIDEO
    assert SourceQualityTier("very_low") is SourceQualityTier.VERY_LOW
    assert SourceQualityTier.VERY_LOW.csharp_name == "VeryLow"
    assert BitrateSource.PACKET_ESTIMATE.csharp_name == "PacketEstimate"
    assert BitrateSource.TOTAL_UPPER_BOUND.csharp_name == "TotalUpperBound"
    assert CleanupMode.AFTER_CONVERSION.csharp_name == "AfterConversion"
    assert ErrorCodes.TARGET_EXISTS == "TARGET_EXISTS"
    assert ErrorCodes.TargetExists == ErrorCodes.TARGET_EXISTS
    assert ErrorCodes.Canceled == "CANCELLED"
    assert ErrorCodes.CLEANUP_VERIFICATION_FAILED == "CLEANUP_VERIFICATION_FAILED"
    assert ErrorCodes.CleanupVerificationFailed == "CLEANUP_VERIFICATION_FAILED"

    ok = MetadataComparisonResult.ok()
    assert ok.passed is True
    assert ok.summary == "metadata ok"
    assert MetadataComparisonResult.OK.passed is True
    bad = MetadataComparisonResult(False, ["a"], ["b"])
    assert bad.summary == "metadata check failed: missing=[a] changed=[b]"

    header = ImageHeader(width=10, height=-2, bit_depth=8, has_alpha=False, is_hdr=False, is_animated=False)
    assert header.pixel_count == 0

    stream = VideoStreamInfo(width=10, height=10)
    assert stream.is_hdr is False
    probe = VideoProbe(video_streams=[stream])
    assert probe.primary_video is stream
    assert probe.is_hdr is False
    assert probe.is_dolby_vision is False
    hdr_stream = VideoStreamInfo(color_transfer="smpte2084")
    assert hdr_stream.is_hdr is True
    hdr_probe = VideoProbe(
        video_streams=[VideoStreamInfo(has_mastering_display_metadata=True, is_dolby_vision=True)]
    )
    assert hdr_probe.is_hdr is True
    assert hdr_probe.is_dolby_vision is True
    assert VideoProbe().primary_video is None
    assert VideoProbe().is_hdr is False

    item = SpaceEstimateItem(10, 80, MediaMode.IMAGE)
    assert item.source_bytes == 10
    assert isinstance(ok, MetadataComparisonResult)
    assert isinstance(compute_effective_image(82, SourceQualityTier.NORMAL, True), EffectiveQuality)


def test_v2_preset_table_and_helpers():
    assert DEFAULT_PRESET == "lossless"
    assert PRESET_BASELINES["lossless"] == {"image": 95, "video": 18}
    assert PRESET_BASELINES["general"] == {"image": 82, "video": 24}
    assert PRESET_BASELINES["low_quality"] == {"image": 75, "video": 27}
    assert PRESET_BASELINES["custom"] == {"image": None, "video": None}
    assert is_lossless_preset("lossless") is True
    assert is_lossless_preset("general") is False
    assert preset_baseline(MediaMode.IMAGE, "lossless") == 95
    assert preset_baseline("video", "low_quality") == 27
    assert preset_baseline(MediaMode.IMAGE, "custom") is None
    assert video_lossless_skip_reason("hevc", "yuv420p10le", 10, 0.01, True) == "ALREADY_EFFICIENT"
    assert video_lossless_skip_reason("av1", "yuv420p", 8, 0.01, True) == "ALREADY_EFFICIENT"
    assert video_lossless_skip_reason("vp9", "yuv420p", 8, 0.01, True) == "ALREADY_EFFICIENT"
    assert video_lossless_skip_reason("h264", "yuv422p", 8, 0.01, True) == "LOSSLESS_UNSUPPORTED"
    assert video_lossless_skip_reason("h264", "yuv420p12le", 12, 0.01, True) == "LOSSLESS_UNSUPPORTED"
    assert video_lossless_skip_reason("h264", "yuv420p", 8, 0.15, True) == "SOURCE_ALREADY_GOOD"
    assert video_lossless_skip_reason("h264", "yuv420p", 8, 0.149, True) is None
    # Container total is an upper bound and can never prove the video stream is high quality.
    assert video_lossless_skip_reason("h264", "yuv420p", 8, 0.50, False) is None
    assert video_lossless_skip_reason("h264", "yuv420p", 8, None, True) is None

def test_x265_preset_defaults_and_explicit_override():
    assert resolve_x265_preset("lossless") == "medium"
    assert resolve_x265_preset("general") == "fast"
    assert resolve_x265_preset("low_quality") == "fast"
    assert resolve_x265_preset("custom") == "fast"
    assert resolve_x265_preset("lossless", "auto") == "medium"
    assert resolve_x265_preset("general", "auto") == "fast"
    assert resolve_x265_preset("lossless", "fast") == "fast"
    assert resolve_x265_preset("general", "medium") == "medium"
    assert resolve_x265_preset("general", "veryslow") == "veryslow"
    assert resolve_x265_preset("general", "slow") == "slow"
    assert resolve_x265_preset("general", "ultrafast") == "ultrafast"
    with pytest.raises(ValueError):
        resolve_x265_preset("general", "placebo")
