using MediaSlim.Core;

namespace MediaSlim.Data;

public sealed class JobRecord
{
    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string RootPath { get; set; } = "";
    public MediaMode Mode { get; set; }
    public CleanupMode CleanupMode { get; set; } = CleanupMode.AfterConversion;
    public QualityPresetSnapshot Preset { get; set; } = QualityPresetSnapshot.Recommended(MediaMode.Image);
    public string QualityPolicyVersion { get; set; } = QualityPolicy.Version;
    public string QualityPolicySnapshotJson { get; set; } = MediaJson(QualityPolicy.CreateSnapshot());
    public JobStatus Status { get; set; } = JobStatus.Draft;
    public long CreatedAtUtcTicks { get; set; } = DateTime.UtcNow.Ticks;
    public long? StartedAtUtcTicks { get; set; }
    public long? FinishedAtUtcTicks { get; set; }
    public bool PauseRequested { get; set; }
    public bool CancelRequested { get; set; }
    public string? PreflightJson { get; set; }
    public string? ErrorMessage { get; set; }
    public string? ReportDir { get; set; }
    public int Concurrency { get; set; } = 1;

    private static string MediaJson<T>(T value) => MediaSlimJson.ToJson(value);
}

public sealed class FileRecord
{
    public long Id { get; set; }
    public string JobId { get; set; } = "";
    public string RelativePath { get; set; } = "";
    public string OriginalPath { get; set; } = "";
    public string FinalOutputPath { get; set; } = "";
    public string? BackupPath { get; set; }
    public string CleanupTargetPath { get; set; } = "";
    public MediaKind DetectedKind { get; set; }
    public long SourceSize { get; set; }
    public long SourceMtimeUtcTicks { get; set; }
    public string? SourceDigest { get; set; }
    public string? MetadataBaselineJson { get; set; }
    public string? SourceQualityJson { get; set; }
    public string? EffectiveParamsJson { get; set; }
    public FileState State { get; set; } = FileState.Queued;
    public long? OutputSize { get; set; }
    public string? OutputDigest { get; set; }
    public string? VerifyResultJson { get; set; }
    public string? LineageId { get; set; }
    public string? ErrorCode { get; set; }
    public string? ErrorMessage { get; set; }
    public long? ReleasedBytes { get; set; }
    public string? ExtraJson { get; set; }
    public long UpdatedAtUtcTicks { get; set; } = DateTime.UtcNow.Ticks;

    public SourceQualityAssessment? SourceQuality => MediaSlimJson.FromJson<SourceQualityAssessment>(SourceQualityJson);
    public EffectiveQuality? EffectiveQuality => MediaSlimJson.FromJson<EffectiveQuality>(EffectiveParamsJson);
}

public sealed class MetadataCheckRecord
{
    public long FileItemId { get; set; }
    public string RequiredFieldsJson { get; set; } = "[]";
    public string MissingFieldsJson { get; set; } = "[]";
    public string ChangedFieldsJson { get; set; } = "[]";
    public bool Passed { get; set; }
    public string? SourceDigest { get; set; }
    public string? OutputDigest { get; set; }
    public long CheckedAtUtcTicks { get; set; } = DateTime.UtcNow.Ticks;
}

public sealed class AttemptRecord
{
    public long Id { get; set; }
    public long FileItemId { get; set; }
    public long StartedAtUtcTicks { get; set; }
    public long? FinishedAtUtcTicks { get; set; }
    public int? ExitCode { get; set; }
    public string Encoder { get; set; } = "";
    public string ActualArgsJson { get; set; } = "[]";
    public string StderrTail { get; set; } = "";
    public int? ActualQuality { get; set; }
    public long? OutputSize { get; set; }
}

/// <summary>
/// Durable intent written before F5 renames and before F8 deletes. Only rows needing
/// recovery are kept; F6 success / F8 success removes them.
/// </summary>
public sealed class JournalRecord
{
    public const string F5Intent = "F5_INTENT";
    public const string F5Renamed = "F5_RENAMED";
    public const string CleaningIntent = "CLEANING_INTENT";

    public long FileItemId { get; set; }
    public string JobId { get; set; } = "";
    public string State { get; set; } = F5Intent;
    public string OriginalPath { get; set; } = "";
    public string? BackupPath { get; set; }
    public string TempPath { get; set; } = "";
    public string FinalOutputPath { get; set; } = "";
    public string CleanupTargetPath { get; set; } = "";
    public long ExpectedSourceSize { get; set; }
    public long ExpectedSourceMtimeUtcTicks { get; set; }
    public string ExpectedSourceDigest { get; set; } = "";
    public long ExpectedOutputSize { get; set; }
    public string ExpectedOutputDigest { get; set; } = "";
    public int EffectiveParam { get; set; }
    public long UpdatedAtUtcTicks { get; set; } = DateTime.UtcNow.Ticks;
}
