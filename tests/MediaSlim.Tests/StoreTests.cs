using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Tools;
using Microsoft.Data.Sqlite;
using Xunit;

namespace MediaSlim.Tests;

public class JobStoreTests
{
    private static JobRecord NewJob(string root = "/tmp/root") => new()
    {
        RootPath = root, Mode = MediaMode.Image, CleanupMode = CleanupMode.AfterConversion,
        Preset = QualityPresetSnapshot.Recommended(MediaMode.Image), Status = JobStatus.Ready,
        CreatedAtUtcTicks = DateTime.UtcNow.Ticks,
    };

    private static FileRecord NewFile(string jobId, long id = 0) => new()
    {
        Id = id, JobId = jobId, RelativePath = "a.jpg", OriginalPath = "/tmp/root/a.jpg",
        FinalOutputPath = "/tmp/root/a.webp", CleanupTargetPath = "/tmp/root/a.jpg",
        DetectedKind = MediaKind.Jpeg, SourceSize = 1000, SourceMtimeUtcTicks = 1234, State = FileState.Queued,
    };

    [Fact]
    public void Job_crud_and_status_controls_round_trip()
    {
        var dir = TestSupport.NewTempRoot("jobstore");
        using var store = new JobStore(Path.Combine(dir, "jobs.db"));
        var job = store.CreateJob(NewJob());
        var loaded = store.GetJob(job.Id);
        Assert.NotNull(loaded);
        Assert.Equal("/tmp/root", loaded!.RootPath);
        Assert.Equal(MediaMode.Image, loaded.Mode);
        Assert.Equal(CleanupMode.AfterConversion, loaded.CleanupMode);
        Assert.Equal(JobStatus.Ready, loaded.Status);
        Assert.Equal(82, loaded.Preset.Baseline);
        Assert.Single(store.ListJobs());

        loaded.Status = JobStatus.Running;
        loaded.StartedAtUtcTicks = 999;
        store.UpdateJob(loaded);
        store.SetPauseRequested(job.Id, true);
        store.SetCancelRequested(job.Id, true);
        var again = store.GetJob(job.Id)!;
        Assert.Equal(JobStatus.Running, again.Status);
        Assert.True(again.PauseRequested);
        Assert.True(again.CancelRequested);
        Assert.Equal(999, again.StartedAtUtcTicks);
        Assert.Null(store.GetJob("missing"));

        store.UpdateStatus(job.Id, JobStatus.Cleaning, touchStarted: true, touchFinished: false);
        var cleaning = store.GetJob(job.Id)!;
        Assert.Equal(JobStatus.Cleaning, cleaning.Status);
        Assert.Null(cleaning.FinishedAtUtcTicks);
    }

    [Fact]
    public void File_items_attempts_metadata_checks_and_journal_round_trip()
    {
        var dir = TestSupport.NewTempRoot("jobstore");
        using var store = new JobStore(Path.Combine(dir, "jobs.db"));
        var job = store.CreateJob(NewJob());
        var f1 = NewFile(job.Id);
        var second = NewFile(job.Id);
        second.RelativePath = "b.png"; second.OriginalPath = "/tmp/root/b.png";
        store.AddFileItems([f1, second]);
        Assert.True(f1.Id > 0);
        Assert.Equal(2, store.GetFileItems(job.Id).Count);
        Assert.Equal(2, store.GetFileItems(job.Id, FileState.Queued).Count);

        f1.State = FileState.Encoding;
        f1.SourceDigest = "abc";
        f1.ExtraJson = "{\"x\":1}";
        store.UpdateFileItem(f1);
        Assert.Equal(FileState.Encoding, store.GetFileItem(f1.Id)!.State);
        Assert.Equal("abc", store.GetFileItem(f1.Id)!.SourceDigest);

        store.AddAttempt(new AttemptRecord
        {
            FileItemId = f1.Id, StartedAtUtcTicks = 1, FinishedAtUtcTicks = 2, ExitCode = 0,
            Encoder = "cwebp", ActualQuality = 93, ActualArgsJson = "[\"-q\",\"93\"]", StderrTail = "",
        });
        var attempts = store.GetAttempts(f1.Id);
        Assert.Single(attempts);
        Assert.Equal(93, attempts[0].ActualQuality);

        var check = new MetadataCheckRecord
        {
            FileItemId = f1.Id, RequiredFieldsJson = "[\"IFD0:Make\"]", MissingFieldsJson = "[]",
            ChangedFieldsJson = "[]", Passed = true, SourceDigest = "abc", OutputDigest = "def",
        };
        store.SaveMetadataCheck(check);
        var loadedCheck = store.GetMetadataCheck(f1.Id)!;
        Assert.True(loadedCheck.Passed);
        Assert.Equal("def", loadedCheck.OutputDigest);

        var journal = new JournalRecord
        {
            FileItemId = f1.Id, JobId = job.Id, State = JournalRecord.F5Renamed,
            OriginalPath = f1.OriginalPath, FinalOutputPath = f1.FinalOutputPath,
            CleanupTargetPath = f1.CleanupTargetPath, TempPath = "/tmp/root/.mediaslim.x.tmp",
            ExpectedSourceSize = 1000, ExpectedSourceMtimeUtcTicks = 1234, ExpectedSourceDigest = "abc",
            ExpectedOutputSize = 800, ExpectedOutputDigest = "def", EffectiveParam = 93,
        };
        store.UpsertJournal(journal);
        Assert.Equal(JournalRecord.F5Renamed, store.GetJournal(f1.Id)!.State);
        Assert.Single(store.GetJournals(job.Id));
        var journal2 = store.GetJournal(f1.Id)!;
        journal2.State = JournalRecord.F5Intent;
        store.UpsertJournal(journal2);
        Assert.Equal(JournalRecord.F5Intent, store.GetJournal(f1.Id)!.State);
        store.DeleteJournal(f1.Id);
        Assert.Null(store.GetJournal(f1.Id));

        store.SetSetting("default", "{\"quality\":82}");
        Assert.Equal("{\"quality\":82}", store.GetSetting("default"));
    }

    [Fact]
    public void Commit_success_is_one_transaction_that_clears_journal_and_saves_metadata_check()
    {
        var dir = TestSupport.NewTempRoot("jobstore");
        using var store = new JobStore(Path.Combine(dir, "jobs.db"));
        var job = store.CreateJob(NewJob());
        var f = NewFile(job.Id);
        store.AddFileItem(f);
        f.State = FileState.Committing;
        f.OutputSize = 800; f.OutputDigest = "def"; f.SourceDigest = "abc"; f.LineageId = "lin1";
        store.UpdateFileItem(f);
        store.UpsertJournal(new JournalRecord
        {
            FileItemId = f.Id, JobId = job.Id, State = JournalRecord.F5Renamed,
            OriginalPath = f.OriginalPath, FinalOutputPath = f.FinalOutputPath,
            CleanupTargetPath = f.CleanupTargetPath, TempPath = "/tmp/x.tmp",
            ExpectedSourceSize = 1000, ExpectedSourceMtimeUtcTicks = 1234, ExpectedSourceDigest = "abc",
            ExpectedOutputSize = 800, ExpectedOutputDigest = "def", EffectiveParam = 93,
        });
        var check = new MetadataCheckRecord
        {
            FileItemId = f.Id, RequiredFieldsJson = "[]", MissingFieldsJson = "[]",
            ChangedFieldsJson = "[]", Passed = true, SourceDigest = "abc", OutputDigest = "def",
        };
        f.State = FileState.Committed;
        store.CommitSuccess(f, check);
        var loaded = store.GetFileItem(f.Id)!;
        Assert.Equal(FileState.Committed, loaded.State);
        Assert.Equal("lin1", loaded.LineageId);
        Assert.Null(store.GetJournal(f.Id));
        Assert.True(store.GetMetadataCheck(f.Id)!.Passed);
        var counts = store.GetCounts(job.Id);
        Assert.Equal(1, counts.Converted);
        Assert.Equal(0, counts.ReleasedBytes);

        loaded.State = FileState.Cleaned;
        loaded.ReleasedBytes = loaded.SourceSize;
        store.UpdateFileItem(loaded);
        counts = store.GetCounts(job.Id);
        Assert.Equal(1, counts.Cleaned);
        Assert.Equal(1000, counts.ReleasedBytes);
    }

    [Fact]
    public void Lineage_lookup_finds_only_converted_records()
    {
        var dir = TestSupport.NewTempRoot("jobstore");
        using var store = new JobStore(Path.Combine(dir, "jobs.db"));
        var job = store.CreateJob(NewJob());
        var f = NewFile(job.Id);
        f.State = FileState.Failed;
        store.AddFileItem(f);
        f.SourceDigest = "sdig'; DROP TABLE x;--";
        f.OutputDigest = "odig";
        store.UpdateFileItem(f);
        Assert.Null(store.FindCommittedOutputLineage(f.FinalOutputPath, "odig"));
        Assert.Null(store.FindCommittedSourceLineage(f.OriginalPath, f.SourceDigest));
        f.State = FileState.Cleaned;
        f.LineageId = "lineage-1";
        store.UpdateFileItem(f);
        var output = store.FindCommittedOutputLineage(f.FinalOutputPath, "odig");
        Assert.Equal("lineage-1", output!.Value.LineageId);
        Assert.Equal(CatalogRoles.Output, output.Value.Role);
        var source = store.FindCommittedSourceLineage(f.OriginalPath, f.SourceDigest);
        Assert.Equal("lineage-1", source!.Value.LineageId);
        Assert.Equal(CatalogRoles.Source, source.Value.Role);
        Assert.Equal("lineage-1", store.FindLatestSourceItem(f.OriginalPath, f.SourceDigest)!.Value.LineageId);
    }
}

public class FingerprintStoreTests
{
    private static string Hash(ulong value) => value.ToString("x16");

    [Fact]
    public void Initialize_sets_meta_and_uses_rollback_journal_not_wal()
    {
        var root = TestSupport.NewTempRoot("fpstore");
        var db = Path.Combine(root, "file-fp.db");
        using (var store = new FingerprintStore(db))
        {
            store.Initialize(root);
            var meta = store.ReadMeta();
            Assert.Equal("mediaslim", meta["app_id"]);
            Assert.Equal(FingerprintStore.PhashAlgorithmVersion, meta["phash_algo_version"]);
            Assert.Equal(FingerprintStore.KeyframeAlgorithmVersion, meta["keyframe_algo_version"]);
            Assert.Equal("empty", meta["index_state"]);
            using var cmd = store.Connection.CreateCommand();
            cmd.CommandText = "PRAGMA journal_mode";
            Assert.Equal("delete", (cmd.ExecuteScalar() as string)!.ToLowerInvariant());
        }
        using var reopened = new FingerprintStore(db);
        Assert.True(reopened.IsInitialized());
        reopened.Initialize(root);
        Assert.True(reopened.ReadMeta().Count >= 8);
    }

    [Fact]
    public void Catalog_snapshot_unique_key_and_supersede_behaviour()
    {
        var root = TestSupport.NewTempRoot("fpstore");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        var path = Path.Combine(root, "a.jpg");
        var first = store.InsertCatalog(new CatalogFileRecord
        {
            FullPath = path, ContentMd5 = "md5a", Size = 100, MtimeTicks = 1, MediaType = MediaMode.Image,
            State = CatalogStates.Active, FeatureState = FeatureStates.Ok, CreatedAtTicks = 1, UpdatedAtTicks = 1,
        });
        Assert.NotNull(store.GetActiveAtPath(path));
        Assert.NotNull(store.FindSnapshot(path, "md5a"));

        var second = store.UpsertActiveSnapshot(new CatalogFileRecord
        {
            FullPath = path, ContentMd5 = "md5b", Size = 200, MtimeTicks = 2, MediaType = MediaMode.Image,
            State = CatalogStates.Active, FeatureState = FeatureStates.Pending,
        });
        Assert.NotEqual(first, second.Id);
        Assert.Equal(CatalogStates.Superseded, store.GetCatalogRow(first)!.State);
        Assert.Equal("md5b", store.GetActiveAtPath(path)!.ContentMd5);
        // Re-inserting an existing snapshot must not create a second row.
        var again = store.UpsertActiveSnapshot(new CatalogFileRecord
        {
            FullPath = path, ContentMd5 = "md5b", Size = 200, MtimeTicks = 2, MediaType = MediaMode.Image,
            State = CatalogStates.Active, FeatureState = FeatureStates.Ok,
        });
        Assert.Equal(second.Id, again.Id);
        Assert.Equal(2, store.GetAllCatalogRows().Count);
        store.SetCatalogState(second.Id, CatalogStates.Missing);
        Assert.Null(store.GetActiveAtPath(path));
        Assert.Empty(store.GetActiveRows());
    }

    [Fact]
    public void Image_video_fingerprints_and_keyframes_round_trip()
    {
        var root = TestSupport.NewTempRoot("fpstore");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        var image = store.InsertCatalog(new CatalogFileRecord
        {
            FullPath = Path.Combine(root, "a.png"), ContentMd5 = "i", Size = 10, MtimeTicks = 1, MediaType = MediaMode.Image,
            State = CatalogStates.Active, FeatureState = FeatureStates.Ok,
        });
        store.SaveImageFingerprint(new ImageFingerprintRecord
        {
            FileId = image, PHash = 0x0123456789abcdef, Width = 100, Height = 50, LowInformation = false,
            AlgoVersion = FingerprintStore.PhashAlgorithmVersion, ComputedAtTicks = 5,
        });
        var fp = store.GetImageFingerprint(image)!;
        Assert.Equal(0x0123456789abcdefUL, fp.PHash);
        Assert.Equal("0123456789abcdef", PerceptualHash.Hex(fp.PHash));
        Assert.Equal(100, fp.Width);
        Assert.Equal(50, fp.Height);

        var video = store.InsertCatalog(new CatalogFileRecord
        {
            FullPath = Path.Combine(root, "a.mp4"), ContentMd5 = "v", Size = 20, MtimeTicks = 2, MediaType = MediaMode.Video,
            State = CatalogStates.Active, FeatureState = FeatureStates.Ok,
        });
        store.SaveVideoFingerprint(new VideoFingerprintRecord
        {
            FileId = video, DurationMs = 10000, KeyframeCount = 2, Width = 320, Height = 240,
            AlgoVersion = FingerprintStore.KeyframeAlgorithmVersion, ComputedAtTicks = 6,
        });
        store.ReplaceKeyframes(video, [
            new VideoKeyframeRecord { FileId = video, Seq = 0, TimestampMs = 100, PHash = 1, SceneScore = .5, LowInformation = false },
            new VideoKeyframeRecord { FileId = video, Seq = 1, TimestampMs = 5000, PHash = 2, SceneScore = .8, LowInformation = false },
        ]);
        Assert.Equal(2, store.GetVideoFingerprint(video)!.KeyframeCount);
        Assert.Equal(2, store.GetKeyframes(video).Count);
        Assert.Equal(2ul, store.GetKeyframes(video)[1].PHash);
        store.ReplaceKeyframes(video, [
            new VideoKeyframeRecord { FileId = video, Seq = 0, TimestampMs = 200, PHash = 3, SceneScore = 1, LowInformation = false },
        ]);
        Assert.Single(store.GetKeyframes(video));

        Assert.Equal(1, store.ReconcileLineage(image, "lineage", CatalogRoles.Source));
        Assert.Equal(0, store.ReconcileLineage(image, "other", CatalogRoles.Output));
    }

    [Fact]
    public void Read_only_store_rejects_writes_and_does_not_create_missing_database()
    {
        var root = TestSupport.NewTempRoot("fpstore");
        var missing = Path.Combine(root, "file-fp.db");
        Assert.Throws<FileNotFoundException>(() => new FingerprintStore(missing, readOnly: true));
        Assert.False(File.Exists(missing));
        using var store = new FingerprintStore(missing);
        store.Initialize(root);
        using var ro = new FingerprintStore(missing, readOnly: true);
        Assert.True(ro.IsInitialized());
        Assert.Throws<SqliteException>(() => ro.Change("UPDATE meta SET value='x' WHERE key='app_id'"));
        Assert.Equal("mediaslim", ro.ReadMeta()["app_id"]);
    }

    [Fact]
    public void Coverage_reports_states_and_needs_reconciliation()
    {
        var root = TestSupport.NewTempRoot("fpstore");
        using var store = new FingerprintStore(Path.Combine(root, "file-fp.db"));
        store.Initialize(root);
        store.InsertCatalog(new CatalogFileRecord { FullPath = "a", ContentMd5 = "1", Size = 1, MtimeTicks = 1, MediaType = MediaMode.Image, State = CatalogStates.Active, FeatureState = FeatureStates.Ok });
        store.InsertCatalog(new CatalogFileRecord { FullPath = "b", ContentMd5 = "2", Size = 1, MtimeTicks = 1, MediaType = MediaMode.Video, State = CatalogStates.Active, FeatureState = FeatureStates.Pending, NeedsReconciliation = true });
        store.InsertCatalog(new CatalogFileRecord { FullPath = "c", ContentMd5 = "3", Size = 1, MtimeTicks = 1, MediaType = MediaMode.Video, State = CatalogStates.Cleaned, FeatureState = FeatureStates.Ok });
        var c = store.GetCoverage();
        Assert.Equal(3, c.TotalRows);
        Assert.Equal(2, c.ActiveRows);
        Assert.Equal(1, c.ActiveOk);
        Assert.Equal(1, c.ActivePending);
        Assert.Equal(1, c.ActiveImages);
        Assert.Equal(1, c.ActiveVideos);
        Assert.Equal(1, c.NeedsReconciliation);
    }
}

public class PerceptualHashTests
{
    private static byte[] Gray(Func<int, int, int> f)
    {
        var a = new byte[32 * 32];
        for (var y = 0; y < 32; y++)
            for (var x = 0; x < 32; x++)
                a[y * 32 + x] = (byte)Math.Clamp(f(x, y), 0, 255);
        return a;
    }

    [Fact]
    public void Identical_frames_have_equal_hash_and_zero_hamming_distance()
    {
        var a = Gray((x, y) => (x * 7 + y * 13) % 256);
        var b = a.ToArray();
        var ha = PerceptualHash.Compute(a);
        var hb = PerceptualHash.Compute(b);
        Assert.Equal(ha, hb);
        Assert.Equal(0, PerceptualHash.Hamming(ha, hb));
        Assert.False(PerceptualHash.IsLowInformation(a));
    }

    [Fact]
    public void Different_frames_differ_and_hamming_is_symmetric()
    {
        var a = Gray((x, y) => x * 7 + y * 3);
        var b = Gray((x, y) => (x & 4) != 0 ? 200 - x * 3 : y * 6);
        var ha = PerceptualHash.Compute(a);
        var hb = PerceptualHash.Compute(b);
        Assert.NotEqual(ha, hb);
        Assert.Equal(PerceptualHash.Hamming(ha, hb), PerceptualHash.Hamming(hb, ha));
        Assert.InRange(PerceptualHash.Hamming(ha, hb), 1, 64);
    }

    [Fact]
    public void Small_brightness_changes_keep_hash_close()
    {
        var a = Gray((x, y) => (x * 7 + y * 13) % 256);
        var b = Gray((x, y) => (x * 7 + y * 13 + 1) % 256);
        Assert.True(PerceptualHash.Hamming(PerceptualHash.Compute(a), PerceptualHash.Compute(b)) <= 8);
    }

    [Fact]
    public void Flat_black_white_and_flat_colour_frames_are_low_information()
    {
        Assert.True(PerceptualHash.IsLowInformation(Gray((_, _) => 0)));
        Assert.True(PerceptualHash.IsLowInformation(Gray((_, _) => 255)));
        Assert.True(PerceptualHash.IsLowInformation(Gray((_, _) => 128)));
        Assert.True(PerceptualHash.IsLowInformation([]));
        Assert.Throws<ArgumentException>(() => PerceptualHash.Compute(new byte[10]));
        var constantHash = PerceptualHash.Compute(Gray((_, _) => 128));
        Assert.Equal(constantHash, PerceptualHash.Compute(Gray((_, _) => 128)));
        Assert.Equal(16, PerceptualHash.Hex(constantHash).Length);
    }
}
