namespace MediaSlim.Core;

public enum MediaMode
{
    Image,
    Video,
}

public enum CleanupMode
{
    AfterConversion,
    OnCommit,
    KeepSource,
}

public enum JobStatus
{
    Draft,
    Scanning,
    Analyzing,
    Preflighting,
    Ready,
    Running,
    Cleaning,
    Completed,
    Partial,
    Failed,
    Cancelled,
}

public enum FileState
{
    Queued,
    Encoding,
    Verifying,
    Committing,
    Committed,
    CleanupPending,
    Cleaning,
    Cleaned,
    Failed,
    Skipped,
    CleanupFailed,
    Cancelled,
}

public enum SourceQualityTier
{
    Normal,
    Low,
    VeryLow,
}

public enum BitrateSource
{
    None,
    Stream,
    PacketEstimate,
    TotalUpperBound,
}

public enum MediaKind
{
    Unknown,
    Jpeg,
    Png,
    Tiff,
    Bmp,
    WebP,
    Gif,
    Heic,
    Avif,
    Raw,
    OtherImage,
    Mp4,
    Mov,
    Mkv,
    Avi,
    WebM,
    Flv,
    MpegTs,
    Wmv,
    OtherVideo,
    Sidecar,
}

/// <summary>Stable machine-readable reason codes used by the task database and reports.</summary>
public static class ErrorCodes
{
    public const string TargetExists = "TARGET_EXISTS";
    public const string OrigExists = "ORIG_EXISTS";
    public const string LowGain = "LOW_GAIN";
    public const string Unsupported = "UNSUPPORTED";
    public const string UnsupportedFormat = "UNSUPPORTED_FORMAT";
    public const string AlreadyEfficient = "ALREADY_EFFICIENT";
    public const string DolbyVision = "DOLBY_VISION";
    public const string HdrImageUnsupported = "HDR_IMAGE_UNSUPPORTED";
    public const string RawUnsupported = "RAW_UNSUPPORTED";
    public const string AnimatedUnsupported = "ANIMATED_UNSUPPORTED";
    public const string ZeroLength = "ZERO_LENGTH";
    public const string HiddenOrSystem = "HIDDEN_OR_SYSTEM";
    public const string ExcludedDirectory = "EXCLUDED_DIRECTORY";
    public const string ApplicationTemp = "APPLICATION_TEMP";
    public const string FingerprintDatabase = "FINGERPRINT_DATABASE";
    public const string SidecarNeedsReview = "SIDECAR_NEEDS_REVIEW";
    public const string SidecarLinked = "SIDECAR_LINKED";
    public const string MetadataUnsupported = "METADATA_UNSUPPORTED";
    public const string MetadataMismatch = "METADATA_MISMATCH";
    public const string MetadataReadFailed = "METADATA_READ_FAILED";
    public const string AudioUnsupported = "AUDIO_UNSUPPORTED";
    public const string SubtitleUnsupported = "SUBTITLE_UNSUPPORTED";
    public const string VfrUnsupported = "VFR_UNSUPPORTED";
    public const string RotationUnsupported = "ROTATION_UNSUPPORTED";
    public const string VideoStreamUnsupported = "VIDEO_STREAM_UNSUPPORTED";
    public const string AttachmentUnsupported = "ATTACHMENT_UNSUPPORTED";
    public const string DataStreamUnsupported = "DATA_STREAM_UNSUPPORTED";
    public const string SourceChanged = "SOURCE_CHANGED";
    public const string SourceMissing = "SOURCE_MISSING";
    public const string SourceUnreadable = "SOURCE_UNREADABLE";
    public const string EncodeFailed = "ENCODE_FAILED";
    public const string VerifyFailed = "VERIFY_FAILED";
    public const string DecodeFailed = "DECODE_FAILED";
    public const string OutputMissing = "OUTPUT_MISSING";
    public const string OutputMismatch = "OUTPUT_MISMATCH";
    public const string ActualParamsMismatch = "ACTUAL_PARAMS_MISMATCH";
    public const string CommitFailed = "COMMIT_FAILED";
    public const string CommitUnknown = "COMMIT_UNKNOWN";
    public const string InterruptedRolledBack = "INTERRUPTED_ROLLED_BACK";
    public const string CleanupFailed = "CLEANUP_FAILED";
    public const string CleanupVerificationFailed = "CLEANUP_VERIFICATION_FAILED";
    public const string FeatureFailed = "FEATURE_FAILED";
    public const string FileBusy = "FILE_BUSY";
    public const string Canceled = "CANCELLED";
    public const string ProbeFailed = "PROBE_FAILED";
    public const string InsufficientSpace = "INSUFFICIENT_SPACE";
    public const string ToolMissing = "TOOL_MISSING";
    public const string InvalidSourceGeometry = "INVALID_SOURCE_GEOMETRY";
}

/// <summary>Result of reading the basic header fields of an image.</summary>
public sealed record ImageHeader(
    int Width,
    int Height,
    int BitDepth,
    bool HasAlpha,
    bool IsHdr,
    bool IsAnimated)
{
    public long PixelCount => (long)Math.Max(0, Width) * Math.Max(0, Height);
}

public sealed record VideoStreamInfo
{
    public int Index { get; init; }
    public string CodecName { get; init; } = "";
    public string CodecTag { get; init; } = "";
    public string Profile { get; init; } = "";
    public int Width { get; init; }
    public int Height { get; init; }
    public string PixelFormat { get; init; } = "";
    public double? AverageFrameRate { get; init; }
    public double? RealFrameRate { get; init; }
    public double? DurationSeconds { get; init; }
    public long? BitRate { get; init; }
    public int BitDepth { get; init; }
    public int Rotation { get; init; }
    public string ColorPrimaries { get; init; } = "";
    public string ColorTransfer { get; init; } = "";
    public string ColorSpace { get; init; } = "";
    public string ColorRange { get; init; } = "";
    public bool HasMasteringDisplayMetadata { get; init; }
    public bool HasContentLightLevel { get; init; }
    /// <summary>Canonical frame-side-data values for HDR SEI verification (empty when absent).</summary>
    public string MasteringDisplayMetadata { get; init; } = "";
    public string ContentLightLevel { get; init; } = "";
    public bool IsDolbyVision { get; init; }
    public IReadOnlyDictionary<string, string> Tags { get; init; } = new Dictionary<string, string>();

    public bool IsHdr => ColorTransfer is "smpte2084" or "arib-std-b67"
                        || HasMasteringDisplayMetadata || HasContentLightLevel;
}

public sealed record AudioStreamInfo
{
    public int Index { get; init; }
    public string CodecName { get; init; } = "";
    public string InfoTag { get; init; } = "";
    public int Channels { get; init; }
    public int SampleRate { get; init; }
    public double? DurationSeconds { get; init; }
    public IReadOnlyDictionary<string, string> Tags { get; init; } = new Dictionary<string, string>();
}

public sealed record SubtitleStreamInfo
{
    public int Index { get; init; }
    public string CodecName { get; init; } = "";
    public IReadOnlyDictionary<string, string> Tags { get; init; } = new Dictionary<string, string>();
}

public sealed record ChapterInfo
{
    public double StartSeconds { get; init; }
    public double EndSeconds { get; init; }
    public string Title { get; init; } = "";
}

/// <summary>Everything verified for a video file. Produced from ffprobe -print_format json.</summary>
public sealed record VideoProbe
{
    public string FormatName { get; init; } = "";
    public long SizeBytes { get; init; }
    public double DurationSeconds { get; init; }
    public long? TotalBitRate { get; init; }
    public IReadOnlyList<VideoStreamInfo> VideoStreams { get; init; } = [];
    public IReadOnlyList<AudioStreamInfo> AudioStreams { get; init; } = [];
    public IReadOnlyList<SubtitleStreamInfo> SubtitleStreams { get; init; } = [];
    public IReadOnlyList<ChapterInfo> Chapters { get; init; } = [];
    public int AttachmentStreamCount { get; init; }
    public int DataStreamCount { get; init; }
    public IReadOnlyDictionary<string, string> Tags { get; init; } = new Dictionary<string, string>();

    public VideoStreamInfo? PrimaryVideo => VideoStreams.Count > 0 ? VideoStreams[0] : null;
    public bool IsHdr => PrimaryVideo?.IsHdr == true;
    public bool IsDolbyVision => VideoStreams.Any(v => v.IsDolbyVision);
}

public sealed record OutputPaths(
    string OriginalPath,
    string FinalOutputPath,
    string? BackupPath,
    string CleanupTargetPath,
    bool IsSameNameVideo);

public sealed record MetadataComparisonResult(
    bool Passed,
    IReadOnlyList<string> MissingFields,
    IReadOnlyList<string> ChangedFields)
{
    public static MetadataComparisonResult Ok { get; } = new(true, [], []);

    public string Summary => Passed
        ? "metadata ok"
        : $"metadata check failed: missing=[{string.Join(", ", MissingFields)}] changed=[{string.Join(", ", ChangedFields)}]";
}

public sealed record QualityPolicySnapshot
{
    public string Version { get; init; } = "";
    public Dictionary<string, double> Thresholds { get; init; } = new();
    public Dictionary<string, int> ImageFloors { get; init; } = new();
    public Dictionary<string, int> VideoCaps { get; init; } = new();
    public string Notes { get; init; } = "";
}

public sealed record JobCounts
{
    public int Converted { get; init; }
    public int Cleaned { get; init; }
    public int Failed { get; init; }
    public int Skipped { get; init; }
    public int CleanupFailed { get; init; }
    public int Cancelled { get; init; }
    public int PendingCleanup { get; init; }
    public long ReleasedBytes { get; init; }
    public long ConvertedSourceBytes { get; init; }
    public long PendingCleanupBytes { get; init; }
}
