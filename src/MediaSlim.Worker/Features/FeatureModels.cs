using MediaSlim.Core;
using MediaSlim.Data;

namespace MediaSlim.Worker.Features;

public enum FeatureScope
{
    Images,
    Videos,
    Both,
}

public sealed record ImageFeatureComputation(ulong PHash, int Width, int Height, bool LowInformation);

public sealed record KeyframeComputation(int Seq, long TimestampMs, ulong PHash, double SceneScore, bool LowInformation);

public sealed record VideoFeatureComputation(long DurationMs, int Width, int Height, IReadOnlyList<KeyframeComputation> Keyframes);

public sealed class FeatureExtractionSummary
{
    public string RootPath { get; set; } = "";
    public string DatabasePath { get; set; } = "";
    public string Scope { get; set; } = "";
    public int FilesScanned { get; set; }
    public int Unchanged { get; set; }
    public int Computed { get; set; }
    public int Reused { get; set; }
    public int Changed { get; set; }
    public int Added { get; set; }
    public int Missing { get; set; }
    public int Failed { get; set; }
    public int Unsupported { get; set; }
    public int Reconciled { get; set; }
    public int ReusedFromDonor { get; set; }
    public List<string> DonorDatabases { get; set; } = [];
    public long RunId { get; set; }
    public string IndexState { get; set; } = "empty";
    public string LastCompleteAt { get; set; } = "";
    public string LastScanAt { get; set; } = "";
    public FeatureCoverage? Coverage { get; set; }
    public string? Error { get; set; }
}

public sealed record DuplicateOptions
{
    public int HammingThreshold { get; init; } = 8;
    public double MaxAspectRatioDifference { get; init; } = 0.05;
    public int MinImageResolution { get; init; } = 64;
    public double VideoDurationTolerance { get; init; } = 0.10;
    public int MinVideoFrameMatches { get; init; } = 3;
    public bool IncludeExactDuplicates { get; init; } = true;
    public bool IncludeImageSimilar { get; init; } = true;
    public bool IncludeVideoSimilar { get; init; } = true;
}

public sealed class DuplicateReport
{
    public string RootPath { get; set; } = "";
    public string DatabasePath { get; set; } = "";
    public string GeneratedAt { get; set; } = DateTime.UtcNow.ToString("O");
    public string IndexState { get; set; } = "";
    public string LastCompleteAt { get; set; } = "";
    public string LastScanAt { get; set; } = "";
    public int ActiveRows { get; set; }
    public int ExtractedOk { get; set; }
    public int MissingFeatures { get; set; }
    public int NeedsReconciliation { get; set; }
    public int ExcludedSameLineagePairs { get; set; }
    public int ExcludedLowInformation { get; set; }
    public string PhashAlgorithmVersion { get; set; } = "";
    public string KeyframeAlgorithmVersion { get; set; } = "";
    public DuplicateOptions Thresholds { get; set; } = new();
    public List<ExactDuplicateGroup> ExactGroups { get; set; } = [];
    public List<ImageSimilarPair> ImageSimilar { get; set; } = [];
    public List<VideoSimilarPair> VideoSimilar { get; set; } = [];
    public List<DuplicateFileInfo> Files { get; set; } = [];
}

public sealed class DuplicateFileInfo
{
    public long FileId { get; set; }
    public string FullPath { get; set; } = "";
    public string ContentMd5 { get; set; } = "";
    public long Size { get; set; }
    public string MtimeUtc { get; set; } = "";
    public string MediaType { get; set; } = "";
    public string State { get; set; } = "";
    public string FeatureState { get; set; } = "";
    public string FeatureOrigin { get; set; } = "";
    public string? FeatureSourceDb { get; set; }
    public string Role { get; set; } = "";
    public string? LineageId { get; set; }
    public bool NeedsReconciliation { get; set; }
    public int? Width { get; set; }
    public int? Height { get; set; }
    public long? DurationMs { get; set; }
    public string? PHash { get; set; }
    public int? KeyframeCount { get; set; }
    public string ConvertedCleanupState { get; set; } = "";
}

public sealed class ExactDuplicateGroup
{
    public string ContentMd5 { get; set; } = "";
    public long Size { get; set; }
    public int Count { get; set; }
    public long ReclaimableBytes { get; set; }
    public List<DuplicateFileInfo> Files { get; set; } = [];
}

public sealed class ImageSimilarPair
{
    public DuplicateFileInfo A { get; set; } = new();
    public DuplicateFileInfo B { get; set; } = new();
    public int HammingDistance { get; set; }
    public double AspectRatioDifference { get; set; }
    public string AlgorithmVersion { get; set; } = "";
    public string Confidence { get; set; } = "candidate";
}

public sealed class VideoSimilarPair
{
    public DuplicateFileInfo A { get; set; } = new();
    public DuplicateFileInfo B { get; set; } = new();
    public int MatchedKeyframes { get; set; }
    public int ComparedFrames { get; set; }
    public double DurationDifferenceRatio { get; set; }
    public string AlgorithmVersion { get; set; } = "";
    public string Confidence { get; set; } = "candidate";
}
