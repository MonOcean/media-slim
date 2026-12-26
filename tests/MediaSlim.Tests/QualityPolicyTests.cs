using MediaSlim.Core;
using Xunit;

namespace MediaSlim.Tests;

public class QualityPolicyTests
{
    private static SourceQualityAssessment Img(long bytes, int w, int h, bool lossy = true) =>
        QualityPolicy.EvaluateImage(new ImageQualitySignals { FileSizeBytes = bytes, Width = w, Height = h, IsLossy = lossy });

    private static SourceQualityAssessment Vid(int w, int h, double fps, long? bitrate, BitrateSource source,
        long? total = null, int rotation = 0) =>
        QualityPolicy.EvaluateVideo(new VideoQualitySignals
        {
            Width = w, Height = h, AverageFrameRate = fps, VideoBitrateBps = bitrate,
            BitrateSource = source, TotalBitrateBps = total, Rotation = rotation,
        });

    [Fact]
    public void Image_small_jpeg_is_very_low_and_gets_quality_93_floor()
    {
        var a = Img(100_000, 1600, 1200);
        Assert.Equal(SourceQualityTier.VeryLow, a.Tier);
        Assert.Contains(QualityPolicy.SignalSmallJpeg, a.Signals);
        Assert.Equal(100_000 * 8.0 / (1600 * 1200), a.Bpp!.Value, 5);
        var e = QualityPolicy.ComputeEffectiveImage(82, a.Tier, adaptive: true);
        Assert.Equal(93, e.Effective);
        Assert.Equal(82, e.Baseline);
        Assert.Equal(93, e.TierBound);
    }

    [Fact]
    public void Image_jpeg_size_boundaries_are_strict_less_than()
    {
        Assert.Equal(SourceQualityTier.VeryLow, Img(524287, 2000, 2000).Tier);
        Assert.Equal(SourceQualityTier.Low, Img(524288, 2000, 2000).Tier);
        Assert.Equal(SourceQualityTier.Low, Img(1048575, 2000, 2000).Tier);
        Assert.Equal(SourceQualityTier.Normal, Img(1048576, 2000, 2000).Tier);
    }

    [Fact]
    public void Image_bpp_signals_can_trigger_on_large_files()
    {
        Assert.Equal(SourceQualityTier.VeryLow, Img(1_999_999, 8000, 8000).Tier);
        var low = Img(2_000_000, 8000, 8000);
        Assert.Equal(SourceQualityTier.Low, low.Tier);
        Assert.Contains(QualityPolicy.SignalLowBpp, low.Signals);
        Assert.DoesNotContain(QualityPolicy.SignalSmallJpeg, low.Signals);
        // 0.5 bpp is not < 0.5; the size/low-edge signals are far above their limits here.
        Assert.Equal(SourceQualityTier.Normal, Img(4_000_000, 8000, 8000).Tier);
    }

    [Fact]
    public void Image_long_edge_boundaries()
    {
        Assert.Equal(SourceQualityTier.VeryLow, Img(4_000_000, 1279, 720).Tier);
        Assert.Equal(SourceQualityTier.Low, Img(4_000_000, 1280, 720).Tier);
        Assert.Equal(SourceQualityTier.Low, Img(8_000_000, 1919, 1080).Tier);
        Assert.Equal(SourceQualityTier.Normal, Img(8_000_000, 1920, 1080).Tier);
    }

    [Fact]
    public void Lossless_images_ignore_size_and_bpp_signals()
    {
        Assert.Equal(SourceQualityTier.Normal, Img(1, 2000, 2000, lossy: false).Tier);
        Assert.Equal(SourceQualityTier.Low, Img(1, 1600, 1200, lossy: false).Tier);
        Assert.Equal(SourceQualityTier.VeryLow, Img(1, 1279, 800, lossy: false).Tier);
        var a = Img(1024, 3000, 3000, lossy: false);
        Assert.DoesNotContain(a.Signals, s => s is QualityPolicy.SignalSmallJpeg or QualityPolicy.SignalLowBpp);
    }

    [Fact]
    public void Image_effective_quality_never_lowers_baseline()
    {
        Assert.Equal(95, QualityPolicy.ComputeEffectiveImage(95, SourceQualityTier.VeryLow, true).Effective);
        Assert.Equal(100, Math.Min(100, QualityPolicy.ComputeEffectiveImage(100, SourceQualityTier.VeryLow, true).Effective));
        Assert.Equal(82, QualityPolicy.ComputeEffectiveImage(82, SourceQualityTier.Normal, true).Effective);
        Assert.Equal(90, QualityPolicy.ComputeEffectiveImage(82, SourceQualityTier.Low, true).Effective);
        Assert.Equal(82, QualityPolicy.ComputeEffectiveImage(82, SourceQualityTier.VeryLow, false).Effective);
        Assert.Null(QualityPolicy.ComputeEffectiveImage(82, SourceQualityTier.VeryLow, false).TierBound);
        Assert.Equal(93, QualityPolicy.ComputeEffectiveImage(70, SourceQualityTier.VeryLow, true).Effective);
    }

    [Fact]
    public void Video_pixels_use_display_dimensions_and_low_tier_cap()
    {
        var normal = Vid(1920, 1080, 30, 20_000_000, BitrateSource.Stream);
        Assert.Equal(SourceQualityTier.Normal, normal.Tier);
        Assert.Equal(24, QualityPolicy.ComputeEffectiveVideo(24, normal.Tier, true).Effective);
        var low = Vid(1280, 720, 25, 5_000_000, BitrateSource.Stream);
        Assert.Equal(SourceQualityTier.Low, low.Tier);
        Assert.Equal(20, QualityPolicy.ComputeEffectiveVideo(24, low.Tier, true).Effective);
        var veryLow = Vid(1279, 720, 25, 5_000_000, BitrateSource.Stream);
        Assert.Equal(SourceQualityTier.VeryLow, veryLow.Tier);
        Assert.Equal(18, QualityPolicy.ComputeEffectiveVideo(24, veryLow.Tier, true).Effective);
        Assert.Equal(SourceQualityTier.Low, Vid(1919, 1080, 30, 50_000_000, BitrateSource.Stream).Tier);
    }

    [Fact]
    public void Video_bppf_boundaries()
    {
        const long lowThresholdRate = 1_866_240; // 0.03 bppf at 1920x1080, 30 fps
        Assert.Equal(SourceQualityTier.VeryLow, Vid(1920, 1080, 30, lowThresholdRate - 1, BitrateSource.Stream).Tier);
        Assert.Equal(SourceQualityTier.Low, Vid(1920, 1080, 30, lowThresholdRate, BitrateSource.Stream).Tier);
        Assert.Equal(SourceQualityTier.Low, Vid(1920, 1080, 30, 3_732_479, BitrateSource.Stream).Tier);
        Assert.Equal(SourceQualityTier.Normal, Vid(1920, 1080, 30, 3_732_480, BitrateSource.Stream).Tier);
        Assert.Equal(SourceQualityTier.Normal, Vid(1920, 1080, 30, 20_000_000, BitrateSource.Stream).Tier);
    }

    [Fact]
    public void Total_bitrate_is_only_an_upper_bound_and_never_proves_normal()
    {
        // total bppf 0.02 -> very_low; 0.05 -> low; 0.2 (above threshold) -> still low, approximate
        var total = 2_073_600L * 30;
        var vl = Vid(1920, 1080, 30, null, BitrateSource.TotalUpperBound, (long)(total * 0.02));
        Assert.Equal(SourceQualityTier.VeryLow, vl.Tier);
        Assert.True(vl.Approximate);
        Assert.Contains(QualityPolicy.SignalTotalUpperBound, vl.Signals);
        var low = Vid(1920, 1080, 30, null, BitrateSource.TotalUpperBound, (long)(total * 0.05));
        Assert.Equal(SourceQualityTier.Low, low.Tier);
        var highTotal = Vid(1920, 1080, 30, null, BitrateSource.TotalUpperBound, (long)(total * 0.2));
        Assert.Equal(SourceQualityTier.Low, highTotal.Tier);
        Assert.True(highTotal.Approximate);
        Assert.Contains("TotalUpperBound", highTotal.BitrateSourceLabel);
        Assert.Equal(QualityPolicy.NormalizeRotation(-90), QualityPolicy.NormalizeRotation(270));
    }

    [Fact]
    public void Missing_video_bitrate_or_fps_never_yields_normal()
    {
        var none = Vid(1920, 1080, 30, null, BitrateSource.None);
        Assert.Equal(SourceQualityTier.Low, none.Tier);
        Assert.True(none.Approximate);
        var noFps = Vid(1920, 1080, 0, 50_000_000, BitrateSource.Stream, 50_000_000);
        Assert.Equal(SourceQualityTier.Low, noFps.Tier);
        Assert.True(noFps.Approximate);

        // Packet estimate is an estimate but may still prove normal above both thresholds.
        var packet = Vid(1920, 1080, 30, 20_000_000, BitrateSource.PacketEstimate);
        Assert.Equal(SourceQualityTier.Normal, packet.Tier);
        Assert.True(packet.Approximate);
        Assert.Contains(QualityPolicy.SignalApproximate, packet.Signals);
    }

    [Fact]
    public void Video_rotation_swaps_display_dimensions_but_not_pixel_count()
    {
        var a = Vid(1920, 1080, 30, 20_000_000, BitrateSource.Stream, rotation: 90);
        Assert.Equal(1080, a.DisplayWidth);
        Assert.Equal(1920, a.DisplayHeight);
        Assert.Equal(1920.0 * 1080, a.Metrics["pixelCount"]);
        Assert.Equal(1080, Vid(1920, 1080, 30, 20_000_000, BitrateSource.Stream, rotation: -90).DisplayWidth);
    }

    [Fact]
    public void Adaptive_can_only_improve_video_quality_and_disabling_keeps_baseline()
    {
        Assert.Equal(16, QualityPolicy.ComputeEffectiveVideo(16, SourceQualityTier.Low, true).Effective);
        Assert.Equal(24, QualityPolicy.ComputeEffectiveVideo(24, SourceQualityTier.Normal, true).Effective);
        Assert.Equal(30, QualityPolicy.ComputeEffectiveVideo(30, SourceQualityTier.VeryLow, false).Effective);
        Assert.Equal(20, QualityPolicy.ComputeEffectiveVideo(24, SourceQualityTier.Low, true).Effective);
        Assert.Equal(18, QualityPolicy.ComputeEffectiveVideo(24, SourceQualityTier.VeryLow, true).Effective);
        var off = QualityPolicy.ComputeEffectiveVideo(24, SourceQualityTier.VeryLow, false);
        Assert.Null(off.TierBound);
        Assert.Contains("adaptive off", off.Reason);
    }

    [Fact]
    public void Low_gain_thresholds_are_fixed_and_not_relaxed_by_adaptive()
    {
        Assert.True(QualityPolicy.MeetsLowGainThreshold(MediaMode.Image, 100, 85));
        Assert.False(QualityPolicy.MeetsLowGainThreshold(MediaMode.Image, 100, 86));
        Assert.False(QualityPolicy.MeetsLowGainThreshold(MediaMode.Image, 100, 100));
        Assert.False(QualityPolicy.MeetsLowGainThreshold(MediaMode.Image, 100, 120));
        Assert.True(QualityPolicy.MeetsLowGainThreshold(MediaMode.Video, 100, 80));
        Assert.False(QualityPolicy.MeetsLowGainThreshold(MediaMode.Video, 100, 81));
        Assert.Equal(0.15, QualityPolicy.LowGainThreshold(MediaMode.Image));
        Assert.Equal(0.20, QualityPolicy.LowGainThreshold(MediaMode.Video));
    }

    [Fact]
    public void Quality_policy_snapshot_contains_version_thresholds_and_bounds()
    {
        var snap = QualityPolicy.CreateSnapshot();
        Assert.Equal("quality-policy-v1", snap.Version);
        Assert.Equal(93, snap.ImageFloors["very_low"]);
        Assert.Equal(90, snap.ImageFloors["low"]);
        Assert.Equal(18, snap.VideoCaps["very_low"]);
        Assert.Equal(20, snap.VideoCaps["low"]);
        Assert.Equal(921_600, snap.Thresholds["video.veryLowMaxPixelsExclusive"]);
        Assert.Equal(2_073_600, snap.Thresholds["video.lowMaxPixelsExclusive"]);
        Assert.Equal(0.5 * 1024 * 1024, snap.Thresholds["image.veryLowMaxJpegBytesExclusive"]);
        Assert.Equal(0.06, snap.Thresholds["video.lowMaxBppf"]);
    }
}
