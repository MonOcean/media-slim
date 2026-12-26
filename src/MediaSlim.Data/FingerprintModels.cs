using MediaSlim.Core;

namespace MediaSlim.Data;

public static class FeatureStates
{
    public const string Pending = "pending";
    public const string Ok = "ok";
    public const string Failed = "failed";
    public const string Unsupported = "unsupported";
}

public static class CatalogStates
{
    public const string Active = "active";
    public const string Cleaned = "cleaned";
    public const string Missing = "missing";
    public const string Superseded = "superseded";
}

public static class FeatureOrigins
{
    public const string Computed = "computed";
    public const string Reused = "reused";
}

public static class CatalogRoles
{
    public const string Source = "source";
    public const string Output = "output";
}

public sealed class CatalogFileRecord
{
    public long Id { get; set; }
    public string FullPath { get; set; } = "";
    public string ContentMd5 { get; set; } = "";
    public long Size { get; set; }
    public long MtimeTicks { get; set; }
    public MediaMode MediaType { get; set; }
    public string Role { get; set; } = CatalogRoles.Source;
    public string? LineageId { get; set; }
    public string State { get; set; } = CatalogStates.Active;
    public string FeatureState { get; set; } = FeatureStates.Pending;
    public string FeatureOrigin { get; set; } = FeatureOrigins.Computed;
    public string? FeatureSourceDb { get; set; }
    public bool NeedsReconciliation { get; set; }
    public long CreatedAtTicks { get; set; }
    public long UpdatedAtTicks { get; set; }
}

public sealed record ImageFingerprintRecord
{
    public long FileId { get; init; }
    public ulong PHash { get; init; }
    public int Width { get; init; }
    public int Height { get; init; }
    public bool LowInformation { get; init; }
    public string AlgoVersion { get; init; } = "";
    public long ComputedAtTicks { get; init; }
}

public sealed record VideoFingerprintRecord
{
    public long FileId { get; init; }
    public long DurationMs { get; init; }
    public int KeyframeCount { get; init; }
    public int Width { get; init; }
    public int Height { get; init; }
    public string AlgoVersion { get; init; } = "";
    public long ComputedAtTicks { get; init; }
}

public sealed record VideoKeyframeRecord
{
    public long FileId { get; init; }
    public int Seq { get; init; }
    public long TimestampMs { get; init; }
    public ulong PHash { get; init; }
    public double SceneScore { get; init; }
    public bool LowInformation { get; init; }
    public byte[]? Thumb { get; init; }
}

public sealed record FeatureCoverage
{
    public int TotalRows { get; init; }
    public int ActiveRows { get; init; }
    public int ActiveOk { get; init; }
    public int ActivePending { get; init; }
    public int ActiveFailed { get; init; }
    public int ActiveUnsupported { get; init; }
    public int ActiveImages { get; init; }
    public int ActiveVideos { get; init; }
    public int NeedsReconciliation { get; init; }
    public string IndexState { get; init; } = "empty";
    public string LastCompleteAt { get; init; } = "";
    public string LastScanAt { get; init; } = "";
}
