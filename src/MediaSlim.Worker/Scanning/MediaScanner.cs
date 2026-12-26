using MediaSlim.Core;
using MediaSlim.Worker.Tools;

namespace MediaSlim.Worker.Scanning;

public sealed record ScanEntry
{
    public string FullPath { get; init; } = "";
    public string RelativePath { get; init; } = "";
    public MediaKind Kind { get; init; }
    public long SizeBytes { get; init; }
    public long MtimeUtcTicks { get; init; }
    public bool Suspicious { get; init; }
    public bool IsCandidate { get; init; }
    public string? SkipCode { get; init; }
    public string? SkipMessage { get; init; }
    public bool IsSidecar { get; init; }
    public ImageHeader? ImageHeader { get; init; }
    public VideoProbe? VideoProbe { get; init; }
    public SourceQualityAssessment? SourceQuality { get; init; }
    public EffectiveQuality? EffectiveParams { get; init; }
}

public sealed record ScanResult(
    IReadOnlyList<ScanEntry> Entries,
    int OtherModeFiles,
    long OtherModeBytes,
    IReadOnlyDictionary<string, int> SkippedCounts,
    IReadOnlyList<string> Issues,
    int FilesInspected);

/// <summary>Read-only conversion scan for the selected mode. Produces candidates and explicit skip reasons.</summary>
public sealed class MediaScanner
{
    private readonly string _root;
    private readonly QualityPresetSnapshot _preset;
    private readonly FfprobeService? _ffprobe;

    private static readonly HashSet<string> AllowedVideoCodecs = new(StringComparer.OrdinalIgnoreCase)
    {
        "h264", "mpeg4", "mpeg2video", "msmpeg4v3", "wmv3", "flv1", "vp8",
    };

    private static readonly HashSet<string> EfficientVideoCodecs = new(StringComparer.OrdinalIgnoreCase)
    {
        "hevc", "av1", "vp9",
    };

    private static readonly HashSet<string> Mp4CopyAudioCodecs = new(StringComparer.OrdinalIgnoreCase)
    {
        "aac", "mp3", "alac", "ac3", "eac3",
    };

    public MediaScanner(string root, QualityPresetSnapshot preset, Toolchain tools)
    {
        _root = Path.GetFullPath(root);
        _preset = preset;
        if (tools.Ffprobe is not null) _ffprobe = new FfprobeService(tools.Ffprobe);
    }

    public async Task<ScanResult> ScanConversionAsync(MediaMode mode, CancellationToken ct = default)
    {
        var inventory = FileInventory.Enumerate(_root);
        var entries = new List<ScanEntry>();
        var skippedCounts = new Dictionary<string, int>(inventory.SkipCounts, StringComparer.Ordinal);
        var issues = new List<string>(inventory.Issues);
        var otherCount = 0;
        long otherBytes = 0;
        var sidecars = new List<InventoryFile>();
        var mediaEntries = new List<ScanEntry>();

        foreach (var f in inventory.Files)
        {
            ct.ThrowIfCancellationRequested();
            var kind = f.SniffedKind;
            if (kind == MediaKind.Sidecar)
            {
                sidecars.Add(f);
                continue;
            }
            if (kind == MediaKind.Unknown)
            {
                if (f.SizeBytes == 0 && MediaSniffer.IsImage(f.InitialKind) || f.SizeBytes == 0 && MediaSniffer.IsVideo(f.InitialKind))
                {
                    var zero = Skip(f, f.InitialKind, ErrorCodes.ZeroLength, "file is zero bytes; skipped");
                    mediaEntries.Add(zero);
                }
                continue;
            }
            var isImage = MediaSniffer.IsImage(kind);
            var isVideo = MediaSniffer.IsVideo(kind);
            if (mode == MediaMode.Image && isVideo || mode == MediaMode.Video && isImage)
            {
                otherCount++;
                otherBytes += f.SizeBytes;
                continue;
            }
            if (mode == MediaMode.Image && !isImage || mode == MediaMode.Video && !isVideo) continue;

            if (f.SizeBytes == 0)
            {
                mediaEntries.Add(Skip(f, kind, ErrorCodes.ZeroLength, "file is zero bytes; skipped"));
                continue;
            }

            if (mode == MediaMode.Image)
                mediaEntries.Add(AnalyzeImage(f, kind));
            else
                mediaEntries.Add(await AnalyzeVideoAsync(f, kind, ct).ConfigureAwait(false));
        }

        // Sidecar handling: link only when exactly one selected-mode media entry has the same
        // base name in the same directory. Otherwise it is kept (never converted or deleted)
        // and flagged for manual review.
        foreach (var sc in sidecars)
        {
            var dir = Path.GetDirectoryName(sc.FullPath) ?? "";
            var stem = Path.GetFileNameWithoutExtension(sc.FileName);
            var matches = mediaEntries.Where(e =>
                string.Equals(Path.GetDirectoryName(e.FullPath), dir, StringComparison.OrdinalIgnoreCase) &&
                string.Equals(Path.GetFileNameWithoutExtension(e.FullPath), stem, StringComparison.OrdinalIgnoreCase)).ToList();
            var linked = matches.Count == 1;
            entries.Add(new ScanEntry
            {
                FullPath = sc.FullPath,
                RelativePath = sc.RelativePath,
                Kind = MediaKind.Sidecar,
                SizeBytes = sc.SizeBytes,
                MtimeUtcTicks = sc.MtimeUtcTicks,
                IsSidecar = true,
                SkipCode = linked ? ErrorCodes.SidecarLinked : ErrorCodes.SidecarNeedsReview,
                SkipMessage = linked
                    ? $"sidecar for {matches[0].RelativePath}; listed only, never converted or deleted"
                    : "cannot confirm which output this sidecar belongs to; pending manual review; never converted or deleted",
            });
        }

        entries.AddRange(mediaEntries);
        entries.Sort((a, b) => string.CompareOrdinal(a.RelativePath, b.RelativePath));

        foreach (var e in entries.Where(e => !e.IsCandidate && !e.IsSidecar && e.SkipCode is not null))
            skippedCounts[e.SkipCode!] = skippedCounts.GetValueOrDefault(e.SkipCode!) + 1;

        return new ScanResult(entries, otherCount, otherBytes, skippedCounts, issues, inventory.Files.Count);
    }

    private ScanEntry AnalyzeImage(InventoryFile f, MediaKind kind)
    {
        if (kind is MediaKind.WebP or MediaKind.Heic or MediaKind.Avif)
            return Skip(f, kind, ErrorCodes.AlreadyEfficient, "already uses an efficient image codec; skipped before quality tiering");
        if (kind == MediaKind.Gif)
            return Skip(f, kind, ErrorCodes.AnimatedUnsupported, "GIF/animated images are not supported in the MVP");
        if (kind == MediaKind.Raw)
            return Skip(f, kind, ErrorCodes.RawUnsupported, "RAW images are not supported in the MVP");
        if (kind == MediaKind.OtherImage)
            return Skip(f, kind, ErrorCodes.UnsupportedFormat, $"image format {kind} is not supported");
        if (kind is not (MediaKind.Jpeg or MediaKind.Png or MediaKind.Tiff or MediaKind.Bmp))
            return Skip(f, kind, ErrorCodes.UnsupportedFormat, $"image format {kind} is not supported");

        if (!ImageHeaderReader.TryReadHeader(f.FullPath, out var header))
            return Skip(f, kind, ErrorCodes.SourceUnreadable, "could not read image header; treated as corrupt or unreadable");
        if (header.Width <= 0 || header.Height <= 0)
            return Skip(f, kind, ErrorCodes.InvalidSourceGeometry, "invalid image dimensions");
        if (header.IsHdr)
            return Skip(f, kind, ErrorCodes.HdrImageUnsupported, $"image bit depth {header.BitDepth} / HDR is not supported");
        if (header.IsAnimated)
            return Skip(f, kind, ErrorCodes.AnimatedUnsupported, "animated image is not supported");

        var quality = QualityPolicy.EvaluateImage(new ImageQualitySignals
        {
            FileSizeBytes = f.SizeBytes,
            Width = header.Width,
            Height = header.Height,
            IsLossy = kind == MediaKind.Jpeg,
            Format = kind.ToString(),
        });
        var effective = QualityPolicy.ComputeEffective(MediaMode.Image, _preset.Baseline, quality.Tier, _preset.Adaptive);
        return new ScanEntry
        {
            FullPath = f.FullPath, RelativePath = f.RelativePath, Kind = kind, SizeBytes = f.SizeBytes,
            MtimeUtcTicks = f.MtimeUtcTicks, Suspicious = f.Suspicious, IsCandidate = true,
            ImageHeader = header, SourceQuality = quality, EffectiveParams = effective,
        };
    }

    private async Task<ScanEntry> AnalyzeVideoAsync(InventoryFile f, MediaKind kind, CancellationToken ct)
    {
        if (_ffprobe is null)
            return Skip(f, kind, ErrorCodes.ToolMissing, "ffprobe is not available");
        VideoProbe probe;
        try
        {
            probe = await _ffprobe.ProbeVideoAsync(f.FullPath, ct).ConfigureAwait(false);
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            return Skip(f, kind, ErrorCodes.SourceUnreadable, $"ffprobe could not read this file: {Truncate(ex.Message, 400)}");
        }
        var v = probe.PrimaryVideo;
        if (v is null) return Skip(f, kind, ErrorCodes.VideoStreamUnsupported, "no video stream");
        if (probe.VideoStreams.Count > 1)
            return Skip(f, kind, ErrorCodes.VideoStreamUnsupported, "multiple video streams are not supported");
        if (probe.IsDolbyVision) return Skip(f, kind, ErrorCodes.DolbyVision, "Dolby Vision is not supported; skipped");

        var codec = v.CodecName.ToLowerInvariant();
        var efficient = EfficientVideoCodecs.Contains(codec);
        if (!v.IsHdr && efficient)
            return Skip(f, kind, ErrorCodes.AlreadyEfficient, $"video codec {codec} (SDR) is already efficient; skipped before quality tiering");

        if (!v.IsHdr && !AllowedVideoCodecs.Contains(codec))
            return Skip(f, kind, ErrorCodes.VideoStreamUnsupported, $"video codec {codec} is not supported for transcoding");
        if (v.IsHdr && !efficient)
            return Skip(f, kind, ErrorCodes.VideoStreamUnsupported, $"HDR with video codec {codec} is not supported");
        if (probe.AttachmentStreamCount > 0)
            return Skip(f, kind, ErrorCodes.AttachmentUnsupported, "contains attachment streams that cannot be preserved in MP4");
        if (probe.DataStreamCount > 0)
            return Skip(f, kind, ErrorCodes.DataStreamUnsupported, "contains data streams that cannot be preserved in MP4");
        var badAudio = probe.AudioStreams.FirstOrDefault(a => !Mp4CopyAudioCodecs.Contains(a.CodecName));
        if (badAudio is not null)
            return Skip(f, kind, ErrorCodes.AudioUnsupported, $"audio codec {badAudio.CodecName} cannot be copied losslessly into MP4");
        var badSub = probe.SubtitleStreams.FirstOrDefault(s => !s.CodecName.Equals("mov_text", StringComparison.OrdinalIgnoreCase));
        if (badSub is not null)
            return Skip(f, kind, ErrorCodes.SubtitleUnsupported, $"subtitle codec {badSub.CodecName} cannot be preserved losslessly in MP4");
        if (FfprobeService.LooksVariableFrameRate(probe))
            return Skip(f, kind, ErrorCodes.VfrUnsupported, "variable frame rate timestamps cannot be preserved reliably; skipped");
        if (probe.DurationSeconds <= 0 || v.Width <= 0 || v.Height <= 0)
            return Skip(f, kind, ErrorCodes.InvalidSourceGeometry, "invalid video duration or dimensions");

        // Bitrate source order: stream bit_rate, packet-size/duration estimate, total bitrate as upper bound.
        BitrateSource source;
        long? videoBitrate;
        if (v.BitRate is > 0)
        {
            source = BitrateSource.Stream;
            videoBitrate = v.BitRate;
        }
        else
        {
            long? packetRate = null;
            try { packetRate = await _ffprobe.EstimateVideoBitrateFromPacketsAsync(f.FullPath, probe.DurationSeconds, ct).ConfigureAwait(false); }
            catch (OperationCanceledException) { throw; }
            catch { /* fall through to a conservative bucket */ }
            if (packetRate is > 0)
            {
                source = BitrateSource.PacketEstimate;
                videoBitrate = packetRate;
            }
            else if (probe.TotalBitRate is > 0 || probe.DurationSeconds > 0 && f.SizeBytes > 0)
            {
                source = BitrateSource.TotalUpperBound;
                videoBitrate = null;
            }
            else
            {
                source = BitrateSource.None;
                videoBitrate = null;
            }
        }
        long? totalBitrate = probe.TotalBitRate;
        if (totalBitrate is null or 0 && probe.DurationSeconds > 0)
            totalBitrate = (long)(f.SizeBytes * 8.0 / probe.DurationSeconds);
        var fps = v.AverageFrameRate ?? v.RealFrameRate;
        var quality = QualityPolicy.EvaluateVideo(new VideoQualitySignals
        {
            Width = v.Width,
            Height = v.Height,
            Rotation = v.Rotation,
            AverageFrameRate = fps,
            BitrateSource = source,
            VideoBitrateBps = videoBitrate,
            TotalBitrateBps = totalBitrate,
        });
        var effective = QualityPolicy.ComputeEffective(MediaMode.Video, _preset.Baseline, quality.Tier, _preset.Adaptive);
        return new ScanEntry
        {
            FullPath = f.FullPath, RelativePath = f.RelativePath, Kind = kind, SizeBytes = f.SizeBytes,
            MtimeUtcTicks = f.MtimeUtcTicks, Suspicious = f.Suspicious, IsCandidate = true,
            VideoProbe = probe, SourceQuality = quality, EffectiveParams = effective,
        };
    }

    private static ScanEntry Skip(InventoryFile f, MediaKind kind, string code, string message) => new()
    {
        FullPath = f.FullPath, RelativePath = f.RelativePath, Kind = kind, SizeBytes = f.SizeBytes,
        MtimeUtcTicks = f.MtimeUtcTicks, Suspicious = f.Suspicious, IsCandidate = false,
        SkipCode = code, SkipMessage = message,
    };

    private static string Truncate(string s, int max) => s.Length <= max ? s : s[..max];
}
