using MediaSlim.Core;

namespace MediaSlim.Worker.Jobs;

public sealed record TierSummary(
    string Tier,
    int Count,
    int MinEffective,
    int MaxEffective);

public sealed record PreflightResult
{
    public bool Passed { get; init; }
    public List<string> Reasons { get; init; } = [];
    public List<string> Warnings { get; init; } = [];
    public List<string> MissingTools { get; init; } = [];
    public bool ProbeSucceeded { get; init; }
    public string ProbeMessage { get; init; } = "";
    public long? AvailableFreeBytes { get; init; }
    public long PeakRequiredBytes { get; init; }
    public long SpaceShortfallBytes { get; init; }
    public long SourceBytes { get; init; }
    public long EstimatedOutputBytes { get; init; }
    public int CandidateCount { get; init; }
    public int SkippedCount { get; init; }
    public int EstimatedCleanupCount { get; init; }
    public long EstimatedCleanupBytes { get; init; }
    public int EstimatedRetainedCount { get; init; }
    public string CleanupMode { get; init; } = "";
    public string CleanupDescription { get; init; } = "";
    public string StartButtonText { get; init; } = "";
    public bool Adaptive { get; init; }
    public int Baseline { get; init; }
    public string BaselineLabel { get; init; } = "";
    public int Concurrency { get; init; } = 1;
    public List<TierSummary> TierSummary { get; init; } = [];
    public Dictionary<string, int> SkippedByReason { get; init; } = new();
    public Dictionary<string, string> ToolVersions { get; init; } = new();
    public string SpaceExplanation { get; init; } = "";
    public int ConflictsSkipped { get; init; }
    public string GeneratedAt { get; init; } = DateTime.UtcNow.ToString("O");
}

public sealed record RunOutcome
{
    public JobStatus Status { get; init; }
    public bool Paused { get; init; }
    public bool Cancelled { get; init; }
    public bool NeedsAttention { get; init; }
    public int Converted { get; init; }
    public int Cleaned { get; init; }
    public int Failed { get; init; }
    public int Skipped { get; init; }
    public long ReleasedBytes { get; init; }
    public string? ReportJsonPath { get; init; }
}
