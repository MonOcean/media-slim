using System.Globalization;

namespace MediaSlim.Core;

public sealed record ImageQualitySignals
{
    public long FileSizeBytes { get; init; }
    public int Width { get; init; }
    public int Height { get; init; }
    /// <summary>True only for lossy image formats (JPEG in the MVP).</summary>
    public bool IsLossy { get; init; }
    public string Format { get; init; } = "JPEG";
}

public sealed record VideoQualitySignals
{
    public int Width { get; init; }
    public int Height { get; init; }
    public int Rotation { get; init; }
    public double? AverageFrameRate { get; init; }
    public BitrateSource BitrateSource { get; init; }
    /// <summary>Video stream bitrate: ffprobe stream.bit_rate or packet-size/duration estimate.</summary>
    public long? VideoBitrateBps { get; init; }
    /// <summary>Container total bitrate. Only an upper bound for the video stream bitrate.</summary>
    public long? TotalBitrateBps { get; init; }
}

public sealed record SourceQualityAssessment
{
    public SourceQualityTier Tier { get; init; }
    public IReadOnlyList<string> Signals { get; init; } = [];
    public IReadOnlyDictionary<string, double> Metrics { get; init; } = new Dictionary<string, double>();
    public string PolicyVersion { get; init; } = QualityPolicy.Version;
    public string Explanation { get; init; } = "";
    public bool Approximate { get; init; }
    public string BitrateSourceLabel { get; init; } = "";
    public int DisplayWidth { get; init; }
    public int DisplayHeight { get; init; }
    public double? Bppf { get; init; }
    public double? Bpp { get; init; }
}

public sealed record EffectiveQuality
{
    public MediaMode Mode { get; init; }
    public int Baseline { get; init; }
    public int Effective { get; init; }
    public bool AdaptiveEnabled { get; init; }
    public SourceQualityTier Tier { get; init; }
    public int? TierBound { get; init; }
    public string Reason { get; init; } = "";
    public string PolicyVersion { get; init; } = QualityPolicy.Version;
}

/// <summary>
/// quality-policy-v1 from the project plan. The thresholds and bounds are frozen into a
/// snapshot per job; later policy versions only apply to new or re-analysed jobs.
/// </summary>
public static class QualityPolicy
{
    public const string Version = "quality-policy-v1";

    public const int DefaultImageQuality = 82;
    public const int DefaultVideoCrf = 24;

    public const double KiB = 1024d;
    public const double MiB = 1024d * 1024d;

    // Image thresholds: a condition triggers when the value is strictly below the limit.
    public const double VeryLowMaxJpegBytes = 0.5 * MiB;
    public const double VeryLowMaxLongEdgeExclusive = 1280;
    public const double VeryLowMaxBpp = 0.25;
    public const double LowMaxJpegBytes = 1.0 * MiB;
    public const double LowMaxLongEdgeExclusive = 1920;
    public const double LowMaxBpp = 0.5;

    // Video thresholds. Pixel counts use the display orientation.
    public const double VeryLowMaxPixelsExclusive = 921_600;
    public const double LowMaxPixelsExclusive = 2_073_600;
    public const double VeryLowMaxBppf = 0.03;
    public const double LowMaxBppf = 0.06;

    public const int VeryLowImageQualityFloor = 93;
    public const int LowImageQualityFloor = 90;
    public const int VeryLowVideoCrfCap = 18;
    public const int LowVideoCrfCap = 20;

    public const double ImageLowGainThreshold = 0.15;
    public const double VideoLowGainThreshold = 0.20;

    public const string SignalSmallJpeg = "SMALL_JPEG";
    public const string SignalSmallDimension = "SMALL_IMAGE_DIMENSION";
    public const string SignalLowBpp = "LOW_BPP";
    public const string SignalSmallPixelCount = "SMALL_VIDEO_PIXEL_COUNT";
    public const string SignalLowVideoBitrate = "LOW_VIDEO_BITRATE";
    public const string SignalTotalUpperBound = "TOTAL_BITRATE_UPPER_BOUND";
    public const string SignalApproximate = "APPROXIMATE_VIDEO_BITRATE";

    private static string F(double value) => value.ToString("0.###", CultureInfo.InvariantCulture);

    public static SourceQualityAssessment EvaluateImage(ImageQualitySignals s)
    {
        if (s.Width <= 0 || s.Height <= 0)
            throw new ArgumentOutOfRangeException(nameof(s), "Image dimensions must be positive.");
        if (s.FileSizeBytes < 0)
            throw new ArgumentOutOfRangeException(nameof(s), "File size must be non-negative.");

        var pixels = (double)s.Width * s.Height;
        var longEdge = Math.Max(s.Width, s.Height);
        var bpp = s.FileSizeBytes * 8.0 / pixels;

        var signals = new List<string>();
        var veryLow = false;
        var low = false;

        if (s.IsLossy)
        {
            if (s.FileSizeBytes < VeryLowMaxJpegBytes)
            {
                veryLow = true;
                signals.Add(SignalSmallJpeg);
            }
            else if (s.FileSizeBytes < LowMaxJpegBytes)
            {
                low = true;
                signals.Add(SignalSmallJpeg);
            }

            if (bpp < VeryLowMaxBpp)
            {
                veryLow = true;
                signals.Add(SignalLowBpp);
            }
            else if (bpp < LowMaxBpp)
            {
                low = true;
                signals.Add(SignalLowBpp);
            }
        }

        // Lossless sources are judged only by their resolution. Their size/bpp does not
        // indicate visual quality, so PNG/BMP/TIFF must never be tiered by those signals.
        if (longEdge < VeryLowMaxLongEdgeExclusive)
        {
            veryLow = true;
            signals.Add(SignalSmallDimension);
        }
        else if (longEdge < LowMaxLongEdgeExclusive)
        {
            low = true;
            signals.Add(SignalSmallDimension);
        }

        var tier = veryLow ? SourceQualityTier.VeryLow : low ? SourceQualityTier.Low : SourceQualityTier.Normal;
        var metrics = new Dictionary<string, double>
        {
            ["fileSizeBytes"] = s.FileSizeBytes,
            ["width"] = s.Width,
            ["height"] = s.Height,
            ["longEdge"] = longEdge,
            ["pixelCount"] = pixels,
            ["bpp"] = Math.Round(bpp, 6),
            ["isLossy"] = s.IsLossy ? 1 : 0,
        };

        var explanation = tier switch
        {
            SourceQualityTier.VeryLow => $"very_low: {string.Join(", ", signals)} ({SignalDetails(s, longEdge, bpp)})",
            SourceQualityTier.Low => $"low: {string.Join(", ", signals)} ({SignalDetails(s, longEdge, bpp)})",
            _ => $"normal: long edge {longEdge}px, {F(bpp)} bpp" + (s.IsLossy ? "" : " (lossless: size/bpp signals ignored)"),
        };

        return new SourceQualityAssessment
        {
            Tier = tier,
            Signals = signals.Distinct().ToList(),
            Metrics = metrics,
            Explanation = explanation,
            Bpp = bpp,
        };
    }

    private static string SignalDetails(ImageQualitySignals s, double longEdge, double bpp)
    {
        var parts = new List<string> { $"longEdge={longEdge}" };
        if (s.IsLossy)
        {
            parts.Add($"size={F(s.FileSizeBytes / MiB)}MiB");
            parts.Add($"bpp={F(bpp)}");
        }
        return string.Join(", ", parts);
    }

    public static int NormalizeRotation(int rotation)
    {
        var r = rotation % 360;
        if (r < 0) r += 360;
        return r;
    }

    public static (int Width, int Height) DisplayDimensions(int width, int height, int rotation)
    {
        var r = NormalizeRotation(rotation);
        return r is 90 or 270 ? (height, width) : (width, height);
    }

    public static SourceQualityAssessment EvaluateVideo(VideoQualitySignals s)
    {
        if (s.Width <= 0 || s.Height <= 0)
            throw new ArgumentOutOfRangeException(nameof(s), "Video dimensions must be positive.");

        var (displayWidth, displayHeight) = DisplayDimensions(s.Width, s.Height, s.Rotation);
        var pixels = (double)displayWidth * displayHeight;
        var fps = s.AverageFrameRate is > 0 ? s.AverageFrameRate : null;

        var signals = new List<string>();
        var veryLow = pixels < VeryLowMaxPixelsExclusive;
        var low = !veryLow && pixels < LowMaxPixelsExclusive;
        if (veryLow || low) signals.Add(SignalSmallPixelCount);

        var hasVideoRate = s.VideoBitrateBps is > 0 && fps is not null
                           && s.BitrateSource is BitrateSource.Stream or BitrateSource.PacketEstimate;
        // Whenever no usable video-stream bitrate exists, the container total bitrate is
        // still an upper bound for the video stream. It is never treated as a precise value.
        var hasTotalRate = !hasVideoRate && s.TotalBitrateBps is > 0 && fps is not null;

        double? bppf = null;
        var approximate = false;
        var bitrateSource = s.BitrateSource.ToString();

        if (hasVideoRate)
        {
            bppf = s.VideoBitrateBps!.Value / (pixels * fps!.Value);
            if (bppf < VeryLowMaxBppf)
            {
                veryLow = true;
                signals.Add(SignalLowVideoBitrate);
            }
            else if (bppf < LowMaxBppf)
            {
                low = true;
                signals.Add(SignalLowVideoBitrate);
            }

            if (s.BitrateSource == BitrateSource.PacketEstimate)
            {
                approximate = true;
                signals.Add(SignalApproximate);
            }
        }
        else if (hasTotalRate)
        {
            // The total container bitrate includes audio, subtitles and mux overhead. It is
            // only an upper bound for the video bitrate. A value below a threshold proves
            // the video stream is at most that low. A value above a threshold proves
            // nothing, so the tier is conservatively kept at least low.
            bppf = s.TotalBitrateBps!.Value / (pixels * fps!.Value);
            approximate = true;
            signals.Add(SignalTotalUpperBound);
            signals.Add(SignalApproximate);
            bitrateSource = BitrateSource.TotalUpperBound.ToString();
            if (!veryLow && bppf < VeryLowMaxBppf)
                veryLow = true;
            else if (!veryLow && bppf < LowMaxBppf)
                low = true;
            else if (!veryLow)
                low = true;
        }
        else
        {
            // Without a video-stream bitrate estimate, normal can never be proven.
            if (!veryLow) low = true;
            approximate = true;
            signals.Add(SignalApproximate);
            if (bitrateSource == BitrateSource.None.ToString())
                bitrateSource = BitrateSource.None.ToString();
        }

        var tier = veryLow ? SourceQualityTier.VeryLow : low ? SourceQualityTier.Low : SourceQualityTier.Normal;
        var metrics = new Dictionary<string, double>
        {
            ["width"] = displayWidth,
            ["height"] = displayHeight,
            ["pixelCount"] = pixels,
            ["rotation"] = NormalizeRotation(s.Rotation),
        };
        if (fps is not null) metrics["fps"] = Math.Round(fps.Value, 6);
        if (bppf is not null) metrics["bppf"] = Math.Round(bppf.Value, 6);
        if (s.VideoBitrateBps is not null) metrics["videoBitrateBps"] = s.VideoBitrateBps.Value;
        if (s.TotalBitrateBps is not null) metrics["totalBitrateBps"] = s.TotalBitrateBps.Value;

        var bppfText = bppf is null ? "n/a" : F(bppf.Value);
        var explanation = $"{TierName(tier)}: pixels={displayWidth}x{displayHeight}, fps={(fps is null ? "n/a" : F(fps.Value))}, bppf={bppfText}, bitrateSource={bitrateSource}" +
                          $"{(signals.Count > 0 ? ", signals=" + string.Join(",", signals.Distinct()) : "")}" +
                          $"{(approximate ? ", approximate" : "")}";

        return new SourceQualityAssessment
        {
            Tier = tier,
            Signals = signals.Distinct().ToList(),
            Metrics = metrics,
            Explanation = explanation,
            Approximate = approximate,
            BitrateSourceLabel = bitrateSource,
            DisplayWidth = displayWidth,
            DisplayHeight = displayHeight,
            Bppf = bppf,
        };
    }

    public static string TierName(SourceQualityTier tier) => tier switch
    {
        SourceQualityTier.VeryLow => "very_low",
        SourceQualityTier.Low => "low",
        _ => "normal",
    };

    public static EffectiveQuality ComputeEffective(MediaMode mode, int baseline, SourceQualityTier tier, bool adaptive)
    {
        if (mode == MediaMode.Image) return ComputeEffectiveImage(baseline, tier, adaptive);
        return ComputeEffectiveVideo(baseline, tier, adaptive);
    }

    public static EffectiveQuality ComputeEffectiveImage(int baseline, SourceQualityTier tier, bool adaptive)
    {
        if (baseline is < 0 or > 100) throw new ArgumentOutOfRangeException(nameof(baseline));
        var floor = tier switch
        {
            SourceQualityTier.VeryLow => VeryLowImageQualityFloor,
            SourceQualityTier.Low => LowImageQualityFloor,
            _ => (int?)null,
        };
        if (!adaptive || floor is null)
        {
            return new EffectiveQuality
            {
                Mode = MediaMode.Image,
                Baseline = baseline,
                Effective = baseline,
                AdaptiveEnabled = adaptive,
                Tier = tier,
                TierBound = null,
                Reason = adaptive
                    ? $"normal tier: quality stays at baseline {baseline}"
                    : $"adaptive off: quality stays at baseline {baseline}; tier floor is not applied",
            };
        }

        var effective = Math.Min(100, Math.Max(baseline, floor.Value));
        return new EffectiveQuality
        {
            Mode = MediaMode.Image,
            Baseline = baseline,
            Effective = effective,
            AdaptiveEnabled = adaptive,
            Tier = tier,
            TierBound = floor,
            Reason = $"baseline {baseline}, {TierName(tier)} floor {floor.Value} -> max = {effective}",
        };
    }

    public static EffectiveQuality ComputeEffectiveVideo(int baselineCrf, SourceQualityTier tier, bool adaptive)
    {
        if (baselineCrf is < 0 or > 51) throw new ArgumentOutOfRangeException(nameof(baselineCrf));
        var cap = tier switch
        {
            SourceQualityTier.VeryLow => VeryLowVideoCrfCap,
            SourceQualityTier.Low => LowVideoCrfCap,
            _ => (int?)null,
        };
        if (!adaptive || cap is null)
        {
            return new EffectiveQuality
            {
                Mode = MediaMode.Video,
                Baseline = baselineCrf,
                Effective = baselineCrf,
                AdaptiveEnabled = adaptive,
                Tier = tier,
                TierBound = null,
                Reason = adaptive
                    ? $"normal tier: CRF stays at baseline {baselineCrf}"
                    : $"adaptive off: CRF stays at baseline {baselineCrf}; tier cap is not applied",
            };
        }

        var effective = Math.Max(0, Math.Min(baselineCrf, cap.Value));
        return new EffectiveQuality
        {
            Mode = MediaMode.Video,
            Baseline = baselineCrf,
            Effective = effective,
            AdaptiveEnabled = adaptive,
            Tier = tier,
            TierBound = cap,
            Reason = $"baseline CRF {baselineCrf}, {TierName(tier)} cap {cap.Value} -> min = {effective} (lower CRF = higher quality)",
        };
    }

    public static double LowGainThreshold(MediaMode mode) =>
        mode == MediaMode.Image ? ImageLowGainThreshold : VideoLowGainThreshold;

    /// <summary>Actual saving ratio relative to the source file. Negative when output is larger.</summary>
    public static double SavingRatio(long sourceBytes, long outputBytes) =>
        sourceBytes <= 0 ? 0 : (sourceBytes - outputBytes) / (double)sourceBytes;

    public static bool MeetsLowGainThreshold(MediaMode mode, long sourceBytes, long outputBytes) =>
        outputBytes < sourceBytes && SavingRatio(sourceBytes, outputBytes) >= LowGainThreshold(mode);

    public static QualityPolicySnapshot CreateSnapshot() => new()
    {
        Version = Version,
        Thresholds = new Dictionary<string, double>
        {
            ["image.veryLowMaxJpegBytesExclusive"] = VeryLowMaxJpegBytes,
            ["image.veryLowMaxLongEdgeExclusive"] = VeryLowMaxLongEdgeExclusive,
            ["image.veryLowMaxBpp"] = VeryLowMaxBpp,
            ["image.lowMaxJpegBytesExclusive"] = LowMaxJpegBytes,
            ["image.lowMaxLongEdgeExclusive"] = LowMaxLongEdgeExclusive,
            ["image.lowMaxBpp"] = LowMaxBpp,
            ["image.lowGainMinSavingRatio"] = ImageLowGainThreshold,
            ["video.veryLowMaxPixelsExclusive"] = VeryLowMaxPixelsExclusive,
            ["video.lowMaxPixelsExclusive"] = LowMaxPixelsExclusive,
            ["video.veryLowMaxBppf"] = VeryLowMaxBppf,
            ["video.lowMaxBppf"] = LowMaxBppf,
            ["video.lowGainMinSavingRatio"] = VideoLowGainThreshold,
        },
        ImageFloors = new Dictionary<string, int>
        {
            ["very_low"] = VeryLowImageQualityFloor,
            ["low"] = LowImageQualityFloor,
        },
        VideoCaps = new Dictionary<string, int>
        {
            ["very_low"] = VeryLowVideoCrfCap,
            ["low"] = LowVideoCrfCap,
        },
        Notes = "Threshold conditions are strict less-than comparisons. Image size/bpp signals apply only to lossy JPEG sources; " +
                "PNG/BMP/TIFF are tiered by resolution only. Video bitrate is taken from the stream, then packet estimate; " +
                "the container total bitrate is only an upper bound and can never prove tier=normal.",
    };
}
