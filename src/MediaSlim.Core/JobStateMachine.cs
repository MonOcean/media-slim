namespace MediaSlim.Core;

/// <summary>
/// Pure rules for file outcomes, cleanup eligibility and task terminal states.
/// All file-system safety decisions are still re-verified at F4/F5/F8 by the runner.
/// </summary>
public static class JobStateRules
{
    public static bool IsConvertedSuccess(FileState state) => state is
        FileState.Committed or FileState.CleanupPending or FileState.Cleaning or FileState.Cleaned or FileState.CleanupFailed;

    public static bool IsUnresolved(FileState state) => state is
        FileState.Queued or FileState.Encoding or FileState.Verifying or FileState.Committing or FileState.CleanupPending or FileState.Cleaning;

    public static bool IsCleanupPendingOrActive(FileState state) =>
        state is FileState.CleanupPending or FileState.Cleaning;

    public static bool IsTerminalJobStatus(JobStatus status) => status is
        JobStatus.Completed or JobStatus.Partial or JobStatus.Failed or JobStatus.Cancelled;

    /// <summary>
    /// A file may enter the cleanup queue only after F6 has durably committed it and the
    /// cleanup policy allows deletion. This predicate is the single gate for F7.
    /// </summary>
    public static bool MayScheduleCleanup(FileState state, CleanupMode mode) =>
        state == FileState.Committed && mode != CleanupMode.KeepSource;

    /// <summary>
    /// Determines the task outcome only after all queues are drained and no file is in a
    /// non-terminal state. Cancellation always wins over the outcome rules.
    /// </summary>
    public static JobStatus? DetermineTerminal(IReadOnlyCollection<FileState> states, bool cancelled, bool queuesDrained)
    {
        if (cancelled) return JobStatus.Cancelled;
        if (!queuesDrained) return null;
        if (states.Any(IsUnresolved)) return null;

        var converted = states.Count(IsConvertedSuccess);
        var failed = states.Count(s => s == FileState.Failed);
        var cleanupFailed = states.Count(s => s == FileState.CleanupFailed);

        if (converted == 0 && failed > 0) return JobStatus.Failed;
        if (converted > 0 && (failed > 0 || cleanupFailed > 0)) return JobStatus.Partial;
        return JobStatus.Completed;
    }

    /// <summary>After a cancellation request, queued (not started) files become CANCELLED.</summary>
    public static bool ShouldCancelOnCancelRequest(FileState state) => state is FileState.Queued or FileState.CleanupPending;

    public static JobCounts ComputeCounts(IReadOnlyCollection<FileState> states, long releasedBytes = 0,
        long pendingCleanupBytes = 0, long convertedSourceBytes = 0, long convertedOutputBytes = 0) => new()
    {
        Converted = states.Count(IsConvertedSuccess),
        Cleaned = states.Count(s => s == FileState.Cleaned),
        Failed = states.Count(s => s == FileState.Failed),
        Skipped = states.Count(s => s == FileState.Skipped),
        CleanupFailed = states.Count(s => s == FileState.CleanupFailed),
        Cancelled = states.Count(s => s == FileState.Cancelled),
        PendingCleanup = states.Count(IsCleanupPendingOrActive),
        ReleasedBytes = releasedBytes,
        PendingCleanupBytes = pendingCleanupBytes,
        ConvertedSourceBytes = convertedSourceBytes,
    };

    public static string FileStateLabel(FileState state) => state switch
    {
        FileState.Queued => "排队中",
        FileState.Encoding => "转换中",
        FileState.Verifying => "校验中",
        FileState.Committing => "提交中",
        FileState.Committed => "转换成功",
        FileState.CleanupPending => "待清理",
        FileState.Cleaning => "清理中",
        FileState.Cleaned => "已清理",
        FileState.Failed => "转换失败",
        FileState.Skipped => "已跳过",
        FileState.CleanupFailed => "清理失败（原件保留）",
        FileState.Cancelled => "已取消",
        _ => state.ToString(),
    };

    public static string JobStatusLabel(JobStatus status) => status switch
    {
        JobStatus.Draft => "草稿",
        JobStatus.Scanning => "扫描中",
        JobStatus.Analyzing => "分析中",
        JobStatus.Preflighting => "预检中",
        JobStatus.Ready => "待开始",
        JobStatus.Running => "转换与校验中",
        JobStatus.Cleaning => "清理中",
        JobStatus.Completed => "已完成",
        JobStatus.Partial => "部分完成",
        JobStatus.Failed => "失败",
        JobStatus.Cancelled => "已取消",
        _ => status.ToString(),
    };
}
