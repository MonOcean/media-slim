using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker;
using MediaSlim.Worker.Jobs;
using MediaSlim.Worker.Util;
using Xunit;

namespace MediaSlim.Tests;

public class RecoveryTests : IDisposable
{
    private readonly string _root;
    private readonly string _dataDir;
    private readonly AppPaths _paths;
    private readonly JobStore _store;

    public RecoveryTests()
    {
        _root = TestSupport.NewTempRoot("recovery");
        _dataDir = Path.Combine(_root, "data");
        Directory.CreateDirectory(_dataDir);
        _paths = AppPaths.Resolve(_dataDir);
        _store = new JobStore(_paths.JobsDbPath);
    }

    public void Dispose()
    {
        _store.Dispose();
        try { Directory.Delete(_root, true); } catch { }
    }

    private JobRecord NewJob(CleanupMode cleanup = CleanupMode.AfterConversion)
    {
        var job = new JobRecord
        {
            RootPath = Path.Combine(_root, "media"), Mode = MediaMode.Image, CleanupMode = cleanup,
            Preset = QualityPresetSnapshot.Recommended(MediaMode.Image), Status = JobStatus.Running,
            StartedAtUtcTicks = DateTime.UtcNow.Ticks,
        };
        Directory.CreateDirectory(job.RootPath);
        _store.CreateJob(job);
        return job;
    }

    private (FileRecord Item, string SourceMd5, string OutputMd5) NewFileItem(JobRecord job, string name = "a.jpg",
        bool sameNameVideo = false)
    {
        var media = job.RootPath;
        string original, final, backup, cleanup;
        if (sameNameVideo)
        {
            original = Path.Combine(media, name);
            final = Path.Combine(media, Path.ChangeExtension(name, ".mp4"));
            backup = Path.Combine(media, Path.GetFileNameWithoutExtension(name) + ".orig.mp4");
            cleanup = backup;
            File.WriteAllText(backup, "SOURCE-original-video-bytes");
        }
        else
        {
            original = Path.Combine(media, name);
            final = Path.Combine(media, Path.GetFileNameWithoutExtension(name) + ".webp");
            backup = "";
            cleanup = original;
            File.WriteAllText(original, "SOURCE-original-image-bytes");
        }
        File.WriteAllText(final, "OUTPUT-new-compressed-bytes");
        var sourceMd5 = FileDigest.ComputeMd5(cleanup == original ? original : cleanup);
        var outputMd5 = FileDigest.ComputeMd5(final);
        var item = new FileRecord
        {
            JobId = job.Id, RelativePath = name, OriginalPath = original, FinalOutputPath = final,
            BackupPath = sameNameVideo ? backup : null, CleanupTargetPath = cleanup,
            DetectedKind = sameNameVideo ? MediaKind.Mp4 : MediaKind.Jpeg,
            SourceSize = new FileInfo(cleanup).Length, SourceMtimeUtcTicks = File.GetLastWriteTimeUtc(cleanup).Ticks,
            SourceDigest = sourceMd5, OutputSize = new FileInfo(final).Length, OutputDigest = outputMd5,
            State = FileState.Committing, UpdatedAtUtcTicks = DateTime.UtcNow.Ticks,
        };
        _store.AddFileItem(item);
        return (item, sourceMd5, outputMd5);
    }

    private void SavePassedMetadataCheck(FileRecord item)
    {
        _store.SaveMetadataCheck(new MetadataCheckRecord
        {
            FileItemId = item.Id, RequiredFieldsJson = "[]", MissingFieldsJson = "[]", ChangedFieldsJson = "[]",
            Passed = true, SourceDigest = item.SourceDigest, OutputDigest = item.OutputDigest,
        });
    }

    private JournalRecord NewJournal(FileRecord item, string state) => new()
    {
        FileItemId = item.Id, JobId = item.JobId, State = state, OriginalPath = item.OriginalPath,
        BackupPath = item.BackupPath, TempPath = Path.Combine(Path.GetDirectoryName(item.OriginalPath)!,
            ".mediaslim." + Guid.NewGuid() + ".tmp"),
        FinalOutputPath = item.FinalOutputPath, CleanupTargetPath = item.CleanupTargetPath,
        ExpectedSourceSize = item.SourceSize, ExpectedSourceMtimeUtcTicks = item.SourceMtimeUtcTicks,
        ExpectedSourceDigest = item.SourceDigest!, ExpectedOutputSize = item.OutputSize!.Value,
        ExpectedOutputDigest = item.OutputDigest!, EffectiveParam = 93,
    };

    [Fact]
    public void F5_renamed_journal_forward_recovers_committed_and_schedules_pending_cleanup()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        SavePassedMetadataCheck(item);
        _store.UpsertJournal(NewJournal(item, JournalRecord.F5Renamed));
        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.ForwardCommitted);
        Assert.Equal(0, report.RolledBack);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.CleanupPending, recovered.State);
        Assert.NotNull(recovered.LineageId);
        Assert.Null(_store.GetJournal(item.Id));
        Assert.True(File.Exists(recovered.OriginalPath));
        Assert.True(File.Exists(recovered.FinalOutputPath));
        Assert.Null(recovered.ReleasedBytes);
    }

    [Fact]
    public void F5_renamed_forward_with_keep_source_stays_committed()
    {
        var job = NewJob(CleanupMode.KeepSource);
        var (item, _, _) = NewFileItem(job);
        SavePassedMetadataCheck(item);
        _store.UpsertJournal(NewJournal(item, JournalRecord.F5Renamed));
        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.ForwardCommitted);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.Committed, recovered.State);
        Assert.NotNull(recovered.LineageId);
        Assert.Null(_store.GetJournal(item.Id));
    }

    [Fact]
    public void F5_intent_without_rename_rolls_back_and_marks_failed_preserving_source()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        // Simulate the state before F5: remove final, recreate source, place temp.
        File.Delete(item.FinalOutputPath);
        File.WriteAllText(item.OriginalPath, "SOURCE-original-image-bytes");
        File.SetLastWriteTimeUtc(item.OriginalPath, new DateTime(item.SourceMtimeUtcTicks, DateTimeKind.Utc));
        item.SourceSize = new FileInfo(item.OriginalPath).Length;
        item.SourceDigest = FileDigest.ComputeMd5(item.OriginalPath);
        item.State = FileState.Encoding;
        _store.UpdateFileItem(item);
        var journal = NewJournal(item, JournalRecord.F5Intent);
        File.WriteAllText(journal.TempPath, "TMP-encoded-output");
        _store.UpsertJournal(journal);

        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.RolledBack);
        Assert.Equal(0, report.ForwardCommitted);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.Failed, recovered.State);
        Assert.Equal(ErrorCodes.InterruptedRolledBack, recovered.ErrorCode);
        Assert.True(File.Exists(recovered.OriginalPath));
        Assert.False(File.Exists(journal.TempPath));
        Assert.False(File.Exists(recovered.FinalOutputPath));
        Assert.Null(_store.GetJournal(item.Id));
    }

    [Fact]
    public void F5_intent_after_completed_rename_also_forward_recovers_idempotently()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        SavePassedMetadataCheck(item);
        _store.UpsertJournal(NewJournal(item, JournalRecord.F5Intent));
        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.ForwardCommitted);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.CleanupPending, recovered.State);
        Assert.NotNull(recovered.LineageId);
        var reportAgain = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.False(reportAgain.AnyAction);
        Assert.Equal(recovered.LineageId, _store.GetFileItem(item.Id)!.LineageId);
    }

    [Fact]
    public void Same_name_video_partial_rename_without_metadata_proof_rolls_back_and_restores_backup()
    {
        var job = NewJob();
        job.Mode = MediaMode.Video;
        _store.UpdateJob(job);
        var (item, sourceMd5, _) = NewFileItem(job, "clip.mp4", sameNameVideo: true);
        // New output sits at originalPath, the actual source was moved to backupPath.
        File.WriteAllText(item.OriginalPath, "OUTPUT-new-compressed-bytes");
        File.WriteAllText(item.BackupPath!, "SOURCE-original-video-bytes");
        File.SetLastWriteTimeUtc(item.BackupPath!, new DateTime(item.SourceMtimeUtcTicks, DateTimeKind.Utc));
        var journal = NewJournal(item, JournalRecord.F5Intent);
        _store.UpsertJournal(journal);
        // No passed metadata check -> forward must be refused.
        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.RolledBack);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.Failed, recovered.State);
        Assert.Equal(sourceMd5, FileDigest.ComputeMd5(item.OriginalPath));
        Assert.Equal("SOURCE-original-video-bytes", File.ReadAllText(item.OriginalPath));
        Assert.False(File.Exists(item.BackupPath));
        Assert.Null(_store.GetJournal(item.Id));
    }

    [Fact]
    public void Cleaning_intent_with_missing_target_is_recorded_cleaned_once_without_duplicate_release()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        SavePassedMetadataCheck(item);
        item.State = FileState.Cleaning;
        item.LineageId = "lin-clean";
        _store.UpdateFileItem(item);
        _store.UpsertJournal(NewJournal(item, JournalRecord.CleaningIntent));
        File.Delete(item.CleanupTargetPath); // deletion happened before crash, state not persisted
        Assert.False(File.Exists(item.CleanupTargetPath));

        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.CleanupRecovered);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.Cleaned, recovered.State);
        Assert.Equal(recovered.SourceSize, recovered.ReleasedBytes);
        Assert.Null(_store.GetJournal(item.Id));
        Assert.Equal(recovered.SourceSize, _store.GetCounts(job.Id).ReleasedBytes);

        var again = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.False(again.AnyAction);
        Assert.Equal(recovered.SourceSize, _store.GetCounts(job.Id).ReleasedBytes);
        Assert.Equal(recovered.SourceSize, _store.GetFileItem(item.Id)!.ReleasedBytes);
    }

    [Fact]
    public void Cleaning_intent_with_existing_target_returns_to_pending_and_does_not_delete()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        SavePassedMetadataCheck(item);
        item.State = FileState.Cleaning;
        item.LineageId = "lin-pending";
        _store.UpdateFileItem(item);
        _store.UpsertJournal(NewJournal(item, JournalRecord.CleaningIntent));
        var contentBefore = File.ReadAllText(item.CleanupTargetPath);

        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.CleanupReturnedToPending);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.CleanupPending, recovered.State);
        Assert.Null(recovered.ReleasedBytes);
        Assert.Equal(contentBefore, File.ReadAllText(item.CleanupTargetPath));
        Assert.True(File.Exists(item.FinalOutputPath));
        Assert.Null(_store.GetJournal(item.Id));
        Assert.Equal(0, _store.GetCounts(job.Id).ReleasedBytes);
        Assert.False(new RecoveryService(_store, _paths).RecoverJob(job.Id).AnyAction);
        Assert.True(File.Exists(item.CleanupTargetPath));
    }

    [Fact]
    public void Encoding_without_journal_requeues_and_deletes_recorded_temp_only()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        item.State = FileState.Encoding;
        var temp = PathPolicy.CreateTempPath(item.OriginalPath);
        File.WriteAllText(temp, "orphan temp from crashed encode");
        item.ExtraJson = "{\"tempPath\":" + System.Text.Json.JsonSerializer.Serialize(temp) + "}";
        _store.UpdateFileItem(item);
        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.Requeued);
        Assert.Equal(FileState.Queued, _store.GetFileItem(item.Id)!.State);
        Assert.False(File.Exists(temp));
        Assert.True(File.Exists(item.OriginalPath));
    }

    [Fact]
    public void Committing_without_journal_fails_commit_unknown_and_preserves_scene()
    {
        var job = NewJob();
        var (item, _, _) = NewFileItem(job);
        var report = new RecoveryService(_store, _paths).RecoverJob(job.Id);
        Assert.Equal(1, report.Unknown);
        var recovered = _store.GetFileItem(item.Id)!;
        Assert.Equal(FileState.Failed, recovered.State);
        Assert.Equal(ErrorCodes.CommitUnknown, recovered.ErrorCode);
        Assert.True(File.Exists(item.OriginalPath));
        Assert.True(File.Exists(item.FinalOutputPath));
        Assert.Null(_store.GetMetadataCheck(item.Id));
    }
}
