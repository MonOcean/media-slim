using System.Text.Json.Nodes;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Util;

namespace MediaSlim.Worker.Jobs;

public sealed record RecoveryReport(
    bool AnyAction,
    string Summary,
    int ForwardCommitted,
    int RolledBack,
    int CleanupRecovered,
    int CleanupReturnedToPending,
    int Requeued,
    int Unknown);

/// <summary>
/// Startup / resume reconciliation of the task journal. Recovery never starts a new F8
/// deletion: a CLEANING intent whose target still exists goes back to CLEANUP_PENDING.
/// Only a still-missing target with a matching output and intent is recorded as CLEANED.
/// </summary>
public sealed class RecoveryService
{
    private readonly JobStore _store;
    private readonly AppPaths _paths;

    public RecoveryService(JobStore store, AppPaths paths)
    {
        _store = store;
        _paths = paths;
    }

    public RecoveryReport RecoverJob(string jobId)
    {
        var job = _store.GetJob(jobId) ?? throw new InvalidOperationException($"job not found: {jobId}");
        int forward = 0, rollback = 0, cleaned = 0, pending = 0, requeued = 0, unknown = 0;

        foreach (var journal in _store.GetJournals(jobId))
        {
            var item = _store.GetFileItem(journal.FileItemId);
            if (item is null || item.JobId != jobId)
            {
                _store.DeleteJournal(journal.FileItemId);
                continue;
            }
            if (journal.State == JournalRecord.CleaningIntent)
            {
                RecoverCleanup(job, item, journal, ref cleaned, ref pending, ref unknown);
                continue;
            }
            if (journal.State is JournalRecord.F5Intent or JournalRecord.F5Renamed)
            {
                RecoverCommit(job, item, journal, ref forward, ref rollback, ref unknown);
            }
        }

        foreach (var item in _store.GetFileItems(jobId))
        {
            if (item.State is FileState.Encoding or FileState.Verifying)
            {
                TryDeleteRecordedTemp(item);
                item.State = FileState.Queued;
                item.ErrorCode = null;
                item.ErrorMessage = null;
                Save(item);
                requeued++;
            }
            else if (item.State == FileState.Committing && _store.GetJournal(item.Id) is null)
            {
                item.State = FileState.Failed;
                item.ErrorCode = ErrorCodes.CommitUnknown;
                item.ErrorMessage = "发现 COMMITTING 但没有提交 journal 可证明；保留现场，未清理，请人工检查";
                Save(item);
                unknown++;
            }
            else if (item.State == FileState.Cleaning && _store.GetJournal(item.Id) is null)
            {
                item.State = FileState.CleanupFailed;
                item.ErrorCode = ErrorCodes.CleanupVerificationFailed;
                item.ErrorMessage = "发现 CLEANING 但清理意图缺失；无法核对，未计释放，请人工检查";
                Save(item);
                unknown++;
            }
            else if (item.State is not (FileState.Encoding or FileState.Verifying or FileState.Committing or FileState.Cleaning))
            {
                TryDeleteRecordedTemp(item);
            }
        }

        var any = forward + rollback + cleaned + pending + requeued + unknown > 0;
        var summary = $"forward={forward}, rolledBack={rollback}, cleanedRecovered={cleaned}, backToPending={pending}, requeued={requeued}, unknown={unknown}";
        return new RecoveryReport(any, summary, forward, rollback, cleaned, pending, requeued, unknown);
    }

    private void RecoverCommit(JobRecord job, FileRecord item, JournalRecord j, ref int forward, ref int rollback, ref int unknown)
    {
        var finalOk = File.Exists(j.FinalOutputPath) &&
                      FileDigest.MatchesFile(j.FinalOutputPath, j.ExpectedOutputSize, j.ExpectedOutputDigest);
        var sourceOk = j.BackupPath is not null
            ? File.Exists(j.BackupPath) && FileDigest.MatchesFile(j.BackupPath, j.ExpectedSourceSize, j.ExpectedSourceDigest)
            : File.Exists(j.OriginalPath) && FileDigest.MatchesFile(j.OriginalPath, j.ExpectedSourceSize, j.ExpectedSourceDigest);
        var metadataPassed = _store.GetMetadataCheck(item.Id)?.Passed == true;

        if (finalOk && sourceOk && metadataPassed)
        {
            // Forward recovery: F5 happened and F4/F5 evidence still verifies, so idempotently
            // complete F6 once.
            item.State = FileState.Committed;
            item.OutputSize = j.ExpectedOutputSize;
            item.OutputDigest = j.ExpectedOutputDigest;
            item.SourceDigest = j.ExpectedSourceDigest;
            item.ErrorCode = null;
            item.ErrorMessage = null;
            item.ReleasedBytes = null;
            item.LineageId = string.IsNullOrWhiteSpace(item.LineageId) ? Guid.NewGuid().ToString("N") : item.LineageId;
            Save(item);
            _store.CommitSuccess(item, _store.GetMetadataCheck(item.Id)); // removes journal + sets COMMITTED
            if (job.CleanupMode != CleanupMode.KeepSource)
            {
                item.State = FileState.CleanupPending;
                Save(item);
            }
            forward++;
            return;
        }

        // Roll back to the state before F5. Only delete an output that matches the exact
        // output recorded by this job; never delete a file that does not match that evidence.
        try
        {
            var sameName = j.BackupPath is not null;
            if (sameName)
            {
                if (File.Exists(j.OriginalPath))
                {
                    if (FileDigest.MatchesFile(j.OriginalPath, j.ExpectedOutputSize, j.ExpectedOutputDigest))
                        File.Delete(j.OriginalPath);
                    else if (!FileDigest.MatchesFile(j.OriginalPath, j.ExpectedSourceSize, j.ExpectedSourceDigest))
                    {
                        unknown++;
                        MarkUnknown(item, "恢复回滚时 originalPath 既不是记录的新输出也不是原快照；未删除、未清理，请人工检查");
                        return;
                    }
                }
                if (File.Exists(j.BackupPath))
                {
                    if (!FileDigest.MatchesFile(j.BackupPath, j.ExpectedSourceSize, j.ExpectedSourceDigest))
                    {
                        unknown++;
                        MarkUnknown(item, "恢复回滚时 .orig 备份内容与源快照不一致；未删除、未清理，请人工检查");
                        return;
                    }
                    if (!File.Exists(j.OriginalPath)) File.Move(j.BackupPath, j.OriginalPath, overwrite: false);
                    else { unknown++; MarkUnknown(item, "恢复回滚时 originalPath 仍被占用，无法恢复 .orig；请人工检查"); return; }
                }
            }
            else
            {
                if (File.Exists(j.FinalOutputPath))
                {
                    if (!FileDigest.MatchesFile(j.FinalOutputPath, j.ExpectedOutputSize, j.ExpectedOutputDigest))
                    {
                        unknown++;
                        MarkUnknown(item, "恢复回滚时目标输出已改变，无法确认是本任务未提交输出；未删除、未清理，请人工检查");
                        return;
                    }
                    File.Delete(j.FinalOutputPath);
                }
            }
            if (File.Exists(j.TempPath)) File.Delete(j.TempPath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            unknown++;
            MarkUnknown(item, $"恢复回滚失败，无法确认文件状态；未清理，请人工检查: {ex.Message}");
            return;
        }

        item.State = FileState.Failed;
        item.ErrorCode = ErrorCodes.InterruptedRolledBack;
        item.ErrorMessage = "上次运行在 F5/F6 中断，已回滚到 F5 前；原件保留，未清理";
        item.OutputSize = null;
        item.OutputDigest = null;
        item.LineageId = null;
        item.ReleasedBytes = null;
        Save(item);
        _store.DeleteJournal(item.Id);
        rollback++;
    }

    private void RecoverCleanup(JobRecord job, FileRecord item, JournalRecord j, ref int cleaned, ref int pending, ref int unknown)
    {
        var finalOk = File.Exists(j.FinalOutputPath) &&
                      FileDigest.MatchesFile(j.FinalOutputPath, j.ExpectedOutputSize, j.ExpectedOutputDigest);
        var metadataPassed = _store.GetMetadataCheck(item.Id)?.Passed == true;
        var target = j.CleanupTargetPath;
        if (!File.Exists(target))
        {
            // The intent was persisted before deletion; target missing + output still valid +
            // source snapshot recorded means deletion already happened. Record CLEANED once.
            if (finalOk && metadataPassed && item.State != FileState.Cleaned)
            {
                item.State = FileState.Cleaned;
                item.ReleasedBytes = item.ReleasedBytes ?? j.ExpectedSourceSize;
                item.ErrorCode = null;
                item.ErrorMessage = null;
                Save(item);
                cleaned++;
            }
            else if (item.State == FileState.Cleaned && item.ReleasedBytes is null)
            {
                item.ReleasedBytes = j.ExpectedSourceSize;
                Save(item);
                cleaned++;
            }
            else if (!finalOk || !metadataPassed)
            {
                item.State = FileState.CleanupFailed;
                item.ErrorCode = ErrorCodes.CleanupVerificationFailed;
                item.ErrorMessage = "清理恢复时无法验证已生成的输出或元数据；不计释放，请人工确认";
                Save(item);
                unknown++;
            }
            _store.DeleteJournal(item.Id);
            return;
        }

        // Target still exists: do NOT automatically delete. Return to pending; an explicit
        // resume will re-run F8 with all checks.
        if (FileDigest.MatchesFile(target, j.ExpectedSourceSize, j.ExpectedSourceDigest))
        {
            item.State = FileState.CleanupPending;
            Save(item);
            _store.DeleteJournal(item.Id);
            pending++;
        }
        else
        {
            item.State = FileState.CleanupFailed;
            item.ErrorCode = ErrorCodes.CleanupVerificationFailed;
            item.ErrorMessage = "清理恢复时目标仍在但内容与源快照不一致；未删除、不计释放，请人工确认";
            Save(item);
            _store.DeleteJournal(item.Id);
            unknown++;
        }
    }

    private void MarkUnknown(FileRecord item, string message)
    {
        item.State = FileState.Failed;
        item.ErrorCode = ErrorCodes.CommitUnknown;
        item.ErrorMessage = message;
        Save(item);
        // Keep the journal for manual inspection.
    }

    private void Save(FileRecord item)
    {
        item.UpdatedAtUtcTicks = DateTime.UtcNow.Ticks;
        _store.UpdateFileItem(item);
    }

    private static void TryDeleteRecordedTemp(FileRecord item)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(item.ExtraJson)) return;
            var obj = JsonNode.Parse(item.ExtraJson) as JsonObject;
            var temp = obj?["tempPath"]?.GetValue<string>();
            if (!string.IsNullOrWhiteSpace(temp) && PathPolicy.IsTempFileName(Path.GetFileName(temp)) && File.Exists(temp))
                File.Delete(temp);
        }
        catch { /* best effort */ }
    }
}
