using System.Text.Json;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Features;
using MediaSlim.Worker.Jobs;
using MediaSlim.Worker.Scanning;
using MediaSlim.Worker.Tools;
using Xunit;

namespace MediaSlim.Tests;

[Collection("integration")]
public class PipelineIntegrationTests
{
    [Fact]
    public async Task Image_keep_source_roundtrip_with_metadata_quality_and_features()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.KeepSource,
            TestSupport.ImagePreset());
        Assert.Equal(JobStatus.Ready, job.Status);
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed, string.Join("; ", preflight.Reasons));
        Assert.Equal(1, preflight.CandidateCount);
        Assert.Equal(0, preflight.EstimatedCleanupCount);
        Assert.Equal("开始转换（保留源文件）", preflight.StartButtonText);
        Assert.Contains(preflight.TierSummary, t => t.Tier == "very_low" && t.Count == 1 && t.MinEffective == 93 && t.MaxEffective == 93);
        Assert.Contains("估算", preflight.Warnings.Last());

        var before = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(FileState.Queued, before.State);
        Assert.Equal(93, before.EffectiveQuality!.Effective);
        Assert.Equal(82, before.EffectiveQuality.Baseline);
        Assert.Equal(82, job.Preset.Baseline);
        Assert.True(job.Preset.Adaptive);
        Assert.Equal(SourceQualityTier.VeryLow, before.SourceQuality!.Tier);

        var outcome = await area.Runner.RunAsync(job.Id);
        job = area.Store.GetJob(job.Id)!;
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(1, outcome.Converted);
        Assert.Equal(0, outcome.Cleaned);
        Assert.Equal(0, outcome.ReleasedBytes);
        var item = area.Store.GetFileItem(before.Id)!;
        Assert.Equal(FileState.Committed, item.State);
        Assert.True(File.Exists(item.OriginalPath));
        Assert.True(File.Exists(item.FinalOutputPath));
        Assert.Null(item.ReleasedBytes);
        Assert.NotNull(item.SourceDigest);
        Assert.NotNull(item.OutputDigest);
        Assert.True(new FileInfo(item.OriginalPath).Length > 0);
        var check = area.Store.GetMetadataCheck(item.Id)!;
        Assert.True(check.Passed);
        Assert.Equal("[]", check.MissingFieldsJson);
        Assert.Equal("[]", check.ChangedFieldsJson);
        var attempt = Assert.Single(area.Store.GetAttempts(item.Id));
        Assert.Equal("cwebp", attempt.Encoder);
        Assert.Equal(0, attempt.ExitCode);
        Assert.Equal(93, attempt.ActualQuality);
        using (var verify = JsonDocument.Parse(item.VerifyResultJson!))
        {
            Assert.True(verify.RootElement.GetProperty("passed").GetBoolean());
            Assert.Equal(93, verify.RootElement.GetProperty("actualParam").GetInt32());
            Assert.Equal("VERY_LOW", verify.RootElement.GetProperty("tier").GetString());
        }

        Assert.True(Directory.Exists(job.ReportDir!));
        var manifestPath = Path.Combine(job.ReportDir!, "manifest.json");
        var csvPath = Path.Combine(job.ReportDir!, "manifest.csv");
        Assert.True(File.Exists(manifestPath));
        Assert.True(File.Exists(csvPath));
        using (var manifest = JsonDocument.Parse(await File.ReadAllTextAsync(manifestPath)))
        {
            var root = manifest.RootElement;
            Assert.Equal("quality-policy-v1", root.GetProperty("job").GetProperty("qualityPolicyVersion").GetString());
            Assert.Equal(1, root.GetProperty("summary").GetProperty("converted").GetInt32());
            Assert.Equal(0, root.GetProperty("summary").GetProperty("releasedBytes").GetInt64());
            Assert.Equal(1, root.GetProperty("summary").GetProperty("sourceQualityTiers").GetProperty("very_low").GetInt32());
            Assert.Equal("COMMITTED", root.GetProperty("files")[0].GetProperty("state").GetString());
            Assert.Equal(93, root.GetProperty("files")[0].GetProperty("effectiveQuality").GetProperty("effective").GetInt32());
        }
        Assert.Contains("COMMITTED", await File.ReadAllTextAsync(csvPath));

        Assert.True(File.Exists(Path.Combine(area.MediaRoot, "file-fp.db")));
        using (var fpStore = new FingerprintStore(Path.Combine(area.MediaRoot, "file-fp.db"), readOnly: true))
        {
            var row = fpStore.GetActiveAtPath(photo);
            Assert.NotNull(row);
            Assert.Equal(FeatureStates.Ok, row!.FeatureState);
            Assert.Equal(CatalogRoles.Source, row.Role);
            Assert.Equal(item.LineageId, row.LineageId);
            Assert.False(row.NeedsReconciliation);
            Assert.NotNull(fpStore.GetImageFingerprint(row.Id));
        }
        // Only sources remain in the final outcome; the old JPG is excluded from the current pairing set.
        var duplicates = DuplicateAnalyzer.Analyze(area.MediaRoot);
        Assert.Empty(duplicates.ExactGroups);
        Assert.Empty(duplicates.ImageSimilar);
    }

    [Theory]
    [InlineData(CleanupMode.AfterConversion)]
    [InlineData(CleanupMode.OnCommit)]
    public async Task Cleanup_policies_delete_only_after_commit_and_mark_fingerprint_cleaned(CleanupMode cleanupMode)
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, cleanupMode,
            TestSupport.ImagePreset());
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed);
        Assert.Equal("开始转换并清理", preflight.StartButtonText);
        Assert.Equal(1, preflight.EstimatedCleanupCount);
        Assert.Equal(FileState.Queued, Assert.Single(area.Store.GetFileItems(job.Id)).State);
        Assert.True(File.Exists(photo));

        var outcome = await area.Runner.RunAsync(job.Id);
        job = area.Store.GetJob(job.Id)!;
        var item = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(1, outcome.Converted);
        Assert.Equal(1, outcome.Cleaned);
        Assert.Equal(item.SourceSize, outcome.ReleasedBytes);
        Assert.Equal(FileState.Cleaned, item.State);
        Assert.Equal(item.SourceSize, item.ReleasedBytes);
        Assert.False(File.Exists(item.OriginalPath));
        Assert.True(File.Exists(item.FinalOutputPath));
        Assert.Empty(Directory.GetFiles(area.MediaRoot, ".mediaslim.*.tmp"));

        using var fpStore = new FingerprintStore(Path.Combine(area.MediaRoot, "file-fp.db"), readOnly: true);
        var row = fpStore.GetAllCatalogRows().Single(r => r.ContentMd5 == item.SourceDigest);
        Assert.Equal(CatalogStates.Cleaned, row.State);
        Assert.Equal(item.LineageId, row.LineageId);
        Assert.False(row.NeedsReconciliation);
        Assert.Empty(fpStore.GetActiveRows());

        using var manifest = JsonDocument.Parse(await File.ReadAllTextAsync(
            Path.Combine(job.ReportDir!, "manifest.json")));
        Assert.Equal(item.SourceSize, manifest.RootElement.GetProperty("summary").GetProperty("releasedBytes").GetInt64());
        Assert.Equal(1, manifest.RootElement.GetProperty("summary").GetProperty("cleaned").GetInt32());
        Assert.Equal("CLEANED", manifest.RootElement.GetProperty("files")[0].GetProperty("state").GetString());
    }

    [Fact]
    public async Task Low_gain_is_skipped_keeps_source_and_does_not_lower_the_effective_parameter()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"), 800, 600,
            withMetadata: true, quality: 1);
        var preset = new QualityPresetSnapshot
        {
            Mode = MediaMode.Image, PresetName = "custom", Baseline = 100, Adaptive = false,
            ExtractSourceFeatures = true, ImageMethod = 4,
        };
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.AfterConversion,
            preset);
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed);
        Assert.Contains(preflight.Warnings, w => w.Contains("低质量原档不会获得更高画质下限"));
        var item = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(100, item.EffectiveQuality!.Effective);
        Assert.False(item.EffectiveQuality.AdaptiveEnabled);

        var outcome = await area.Runner.RunAsync(job.Id);
        item = area.Store.GetFileItem(item.Id)!;
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(0, outcome.Converted);
        Assert.Equal(0, outcome.ReleasedBytes);
        Assert.Equal(FileState.Skipped, item.State);
        Assert.Equal(ErrorCodes.LowGain, item.ErrorCode);
        Assert.True(File.Exists(photo));
        Assert.False(File.Exists(item.FinalOutputPath));
        Assert.Empty(Directory.GetFiles(area.MediaRoot, ".mediaslim.*.tmp"));
        Assert.Equal(100, item.EffectiveQuality!.Effective);
        Assert.Equal(100, Assert.Single(area.Store.GetAttempts(item.Id)).ActualQuality);
        using var verify = JsonDocument.Parse(item.VerifyResultJson!);
        Assert.True(verify.RootElement.GetProperty("savingRatio").GetDouble() < QualityPolicy.ImageLowGainThreshold);
        Assert.Null(item.ReleasedBytes);
    }

    [Fact]
    public async Task Iptc_metadata_is_skipped_before_encoding_and_source_is_preserved()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var addIptc = await ProcessRunner.RunAsync(tools.Exiftool!,
            ["-overwrite_original", "-IPTC:Keywords=travel", photo], TimeSpan.FromMinutes(1));
        Assert.Equal(0, addIptc.ExitCode);
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.AfterConversion,
            TestSupport.ImagePreset());
        Assert.Equal(JobStatus.Ready, job.Status);
        var outcome = await area.Runner.RunAsync(job.Id);
        var item = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(FileState.Skipped, item.State);
        Assert.Equal(ErrorCodes.MetadataUnsupported, item.ErrorCode);
        Assert.Empty(area.Store.GetAttempts(item.Id));
        Assert.True(File.Exists(photo));
        Assert.False(File.Exists(item.FinalOutputPath));
        Assert.NotNull(item.MetadataBaselineJson);
        Assert.Contains("IPTC", item.ErrorMessage!);
    }

    [Fact]
    public async Task Existing_target_is_skipped_at_preflight_and_never_overwritten()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var target = Path.ChangeExtension(photo, ".webp");
        await File.WriteAllTextAsync(target, "EXISTING-OUTPUT-DO-NOT-OVERWRITE");
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.KeepSource,
            TestSupport.ImagePreset());
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed);
        Assert.Equal(0, preflight.CandidateCount);
        Assert.Equal(1, preflight.ConflictsSkipped);
        var items = area.Store.GetFileItems(job.Id);
        var jpg = items.Single(i => i.OriginalPath == photo);
        Assert.Equal(FileState.Skipped, jpg.State);
        Assert.Equal(ErrorCodes.TargetExists, jpg.ErrorCode);
        var outcome = await area.Runner.RunAsync(job.Id);
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(0, outcome.Converted);
        Assert.Equal("EXISTING-OUTPUT-DO-NOT-OVERWRITE", await File.ReadAllTextAsync(target));
        Assert.True(File.Exists(photo));
        Assert.NotNull(area.Store.GetJob(job.Id)!.ReportDir);
    }

    [Fact]
    public async Task Source_changed_after_preflight_fails_only_that_file_and_cleans_the_other_with_partial()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var a = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "a.jpg"));
        var b = Path.Combine(area.MediaRoot, "b.jpg");
        File.Copy(a, b);
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.AfterConversion,
            TestSupport.ImagePreset());
        Assert.Equal(JobStatus.Ready, job.Status);
        var bItem = area.Store.GetFileItems(job.Id).Single(i => i.OriginalPath == b);
        // Change only the mtime snapshot after scan.
        File.SetLastWriteTimeUtc(b, new DateTime(bItem.SourceMtimeUtcTicks, DateTimeKind.Utc).AddSeconds(5));

        var outcome = await area.Runner.RunAsync(job.Id);
        job = area.Store.GetJob(job.Id)!;
        Assert.Equal(JobStatus.Partial, outcome.Status);
        var items = area.Store.GetFileItems(job.Id);
        var succeeded = items.Single(i => i.OriginalPath == a);
        var failed = items.Single(i => i.OriginalPath == b);
        Assert.Equal(FileState.Cleaned, succeeded.State);
        Assert.True(File.Exists(succeeded.FinalOutputPath));
        Assert.False(File.Exists(succeeded.OriginalPath));
        Assert.Equal(FileState.Failed, failed.State);
        Assert.Equal(ErrorCodes.SourceChanged, failed.ErrorCode);
        Assert.True(File.Exists(b));
        Assert.False(File.Exists(failed.FinalOutputPath));
        Assert.Equal(succeeded.SourceSize, outcome.ReleasedBytes);
        Assert.Equal(1, outcome.Failed);
        Assert.Equal(1, outcome.Converted);
        using var manifest = JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(job.ReportDir!, "manifest.json")));
        Assert.Equal(1, manifest.RootElement.GetProperty("summary").GetProperty("failed").GetInt32());
        Assert.Equal(succeeded.SourceSize, manifest.RootElement.GetProperty("summary").GetProperty("releasedBytes").GetInt64());
        Assert.Contains("原件保留", failed.ErrorMessage!);
    }

    [Fact]
    public async Task Pause_at_safe_boundary_then_resume_finishes_without_data_loss()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.AfterConversion,
            TestSupport.ImagePreset());
        area.Store.SetPauseRequested(job.Id, true);
        var paused = await area.Runner.RunAsync(job.Id);
        Assert.True(paused.Paused);
        Assert.Equal(JobStatus.Running, area.Store.GetJob(job.Id)!.Status);
        var item = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(FileState.Queued, item.State);
        Assert.True(File.Exists(photo));
        Assert.False(File.Exists(item.FinalOutputPath));
        Assert.Null(area.Store.GetJob(job.Id)!.FinishedAtUtcTicks);

        area.Store.SetPauseRequested(job.Id, false);
        var resumed = await area.Runner.RunAsync(job.Id);
        Assert.Equal(JobStatus.Completed, resumed.Status);
        Assert.Equal(1, resumed.Cleaned);
        Assert.Equal(FileState.Cleaned, area.Store.GetFileItem(item.Id)!.State);
        Assert.False(File.Exists(photo));
        Assert.True(File.Exists(item.FinalOutputPath));
    }

    [Fact]
    public async Task Cancel_before_start_leaves_every_source_untouched_and_records_cancelled()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var photo = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.AfterConversion,
            TestSupport.ImagePreset());
        area.Store.SetCancelRequested(job.Id, true);
        var outcome = await area.Runner.RunAsync(job.Id);
        Assert.Equal(JobStatus.Cancelled, outcome.Status);
        Assert.True(outcome.Cancelled);
        var item = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(FileState.Cancelled, item.State);
        Assert.Equal(ErrorCodes.Canceled, item.ErrorCode);
        Assert.True(File.Exists(photo));
        Assert.False(File.Exists(item.FinalOutputPath));
        Assert.Equal(0, outcome.ReleasedBytes);
        var cancelledJob = area.Store.GetJob(job.Id)!;
        Assert.NotNull(cancelledJob.FinishedAtUtcTicks);
        Assert.True(File.Exists(Path.Combine(cancelledJob.ReportDir!, "manifest.json")));
        Assert.Equal(0, area.Store.GetCounts(job.Id).ReleasedBytes);
        await Assert.ThrowsAsync<InvalidOperationException>(() => area.Runner.RetryCleanupAsync(job.Id));
    }

    [Fact]
    public async Task Video_same_name_rotation_metadata_and_cleanup_keep_only_the_final_hevc_output()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var path = await TestSupport.MakeVideoAsync(tools, Path.Combine(area.MediaRoot, "clip.mp4"), rotate: true);
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Video, CleanupMode.AfterConversion,
            TestSupport.VideoPreset());
        Assert.Equal(JobStatus.Ready, job.Status);
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed, string.Join("; ", preflight.Reasons));
        var before = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.Equal(SourceQualityTier.Normal, before.SourceQuality!.Tier);
        Assert.Equal(1080, before.SourceQuality.DisplayWidth);
        Assert.Equal(1920, before.SourceQuality.DisplayHeight);
        Assert.Equal(24, before.EffectiveQuality!.Effective);
        Assert.NotNull(before.BackupPath);
        Assert.EndsWith(".orig.mp4", before.BackupPath);
        Assert.Equal(before.BackupPath, before.CleanupTargetPath);
        Assert.NotEqual(before.FinalOutputPath, before.CleanupTargetPath);

        var outcome = await area.Runner.RunAsync(job.Id);
        var item = area.Store.GetFileItem(before.Id)!;
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(1, outcome.Converted);
        Assert.Equal(1, outcome.Cleaned);
        Assert.Equal(FileState.Cleaned, item.State);
        Assert.True(File.Exists(item.FinalOutputPath));
        Assert.False(File.Exists(item.BackupPath!));
        Assert.Equal(item.SourceSize, outcome.ReleasedBytes);
        Assert.Empty(Directory.GetFiles(area.MediaRoot, ".mediaslim.*.tmp"));
        var probe = await new FfprobeService(tools.Ffprobe!).ProbeVideoAsync(item.FinalOutputPath);
        var v = probe.PrimaryVideo!;
        Assert.Equal("hevc", v.CodecName);
        Assert.Equal("hvc1", v.CodecTag);
        Assert.Equal(90, QualityPolicy.NormalizeRotation(v.Rotation));
        Assert.Equal(1080, QualityPolicy.DisplayDimensions(v.Width, v.Height, v.Rotation).Width);
        Assert.Equal(1920, QualityPolicy.DisplayDimensions(v.Width, v.Height, v.Rotation).Height);
        Assert.Equal("Video Title", probe.Tags["title"]);
        Assert.True(probe.Tags.ContainsKey("creation_time"));
        Assert.Equal("+31.2304+121.4737/", probe.Tags["location"]);
        Assert.Single(probe.AudioStreams);
        Assert.Equal("aac", probe.AudioStreams[0].CodecName);
        Assert.True(area.Store.GetMetadataCheck(item.Id)!.Passed);
        var attempt = Assert.Single(area.Store.GetAttempts(item.Id));
        Assert.Equal("libx265", attempt.Encoder);
        Assert.Equal(24, attempt.ActualQuality);
    }

    [Fact]
    public async Task Feature_extraction_is_incremental_idempotent_and_duplicate_analysis_is_read_only()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var a = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "a.jpg"));
        var b = Path.Combine(area.MediaRoot, "b.jpg");
        File.Copy(a, b);
        var service = new FeatureExtractionService(area.Paths, area.Tools, area.Store);
        var first = await service.ExtractAsync(area.MediaRoot, FeatureScope.Images);
        Assert.Equal(2, first.FilesScanned);
        Assert.Equal(2, first.Computed);
        Assert.Equal(0, first.Failed);
        Assert.Equal("complete", first.IndexState);
        Assert.NotEmpty(first.LastCompleteAt);
        var db = Path.Combine(area.MediaRoot, "file-fp.db");
        Assert.True(File.Exists(db));

        using (var fp = new FingerprintStore(db, readOnly: true))
        {
            var coverage = fp.GetCoverage();
            Assert.Equal(2, coverage.ActiveRows);
            Assert.Equal(2, coverage.ActiveOk);
            Assert.Equal("complete", fp.GetMeta("index_state"));
            Assert.NotNull(fp.GetImageFingerprint(fp.GetActiveAtPath(a)!.Id));
        }

        var report = DuplicateAnalyzer.Analyze(area.MediaRoot);
        Assert.Single(report.ExactGroups);
        Assert.Equal(2, report.ExactGroups[0].Count);
        Assert.Equal(new FileInfo(a).Length, report.ExactGroups[0].ReclaimableBytes);
        Assert.True(File.Exists(a) && File.Exists(b));
        using (var fp = new FingerprintStore(db, readOnly: true))
        {
            var lastScan = fp.GetMeta("last_scan_at");
            _ = DuplicateAnalyzer.Analyze(area.MediaRoot);
            using var after = new FingerprintStore(db, readOnly: true);
            Assert.Equal(lastScan, after.GetMeta("last_scan_at"));
        }

        var second = await service.ExtractAsync(area.MediaRoot, FeatureScope.Images);
        Assert.Equal(2, second.Unchanged);
        Assert.Equal(0, second.Computed);
        Assert.Equal("complete", second.IndexState);

        await TestSupport.MakeJpegAsync(tools, b, 1000, 800, withMetadata: false);
        var third = await service.ExtractAsync(area.MediaRoot, FeatureScope.Images);
        Assert.Equal(1, third.Changed);
        Assert.Equal(1, third.Computed);
        Assert.Equal(1, third.Unchanged);
        using (var fp = new FingerprintStore(db, readOnly: true))
        {
            var rows = fp.GetAllCatalogRows().Where(r => r.FullPath == b).ToList();
            Assert.Equal(2, rows.Count);
            Assert.Single(rows, r => r.State == CatalogStates.Active);
            Assert.Single(rows, r => r.State == CatalogStates.Superseded);
        }

        File.Delete(b);
        var fourth = await service.ExtractAsync(area.MediaRoot, FeatureScope.Images);
        Assert.Equal(1, fourth.Missing);
        using (var fp = new FingerprintStore(db, readOnly: true))
        {
            Assert.Single(fp.GetActiveRows());
            Assert.Contains(fp.GetAllCatalogRows(), r => r.FullPath == b && r.State == CatalogStates.Missing);
        }
        Assert.Empty(DuplicateAnalyzer.Analyze(area.MediaRoot).ExactGroups);
    }

    [Fact]
    public async Task Hdr10_hevc_source_is_the_efficiency_exception_and_keeps_10bit_hdr_metadata()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var path = Path.Combine(area.MediaRoot, "hdr.mp4");
        if (!await TestSupport.TryMakeHdrAsync(tools, path)) return; // ffmpeg build lacks 10-bit x265
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Video, CleanupMode.KeepSource,
            TestSupport.VideoPreset(adaptive: false, baseline: 30));
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed, string.Join("; ", preflight.Reasons));
        var before = Assert.Single(area.Store.GetFileItems(job.Id));
        Assert.True(before.State == FileState.Queued,
            $"HDR source was not queued: state={before.State} code={before.ErrorCode} message={before.ErrorMessage} " +
            $"quality={before.SourceQualityJson}");
        Assert.Equal(30, before.EffectiveQuality!.Effective);
        Assert.Equal(SourceQualityTier.VeryLow, before.SourceQuality!.Tier);

        var outcome = await area.Runner.RunAsync(job.Id);
        var item = area.Store.GetFileItem(before.Id)!;
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(FileState.Committed, item.State);
        Assert.True(area.Store.GetMetadataCheck(item.Id)!.Passed);
        var sourceProbe = MediaSlimJson.FromJson<VideoProbe>(item.MetadataBaselineJson)!;
        var output = await new FfprobeService(tools.Ffprobe!).ProbeVideoAsync(item.FinalOutputPath);
        Assert.Equal("hevc", output.PrimaryVideo!.CodecName);
        Assert.Equal("hvc1", output.PrimaryVideo.CodecTag);
        Assert.Equal("yuv420p10le", output.PrimaryVideo.PixelFormat);
        // ffprobe builds differ in whether they expose stream-level colour fields; when the
        // source exposes them the metadata gate must preserve them. Mastering-display frame
        // side data is the portable HDR10 evidence checked below on every build.
        if (!string.IsNullOrWhiteSpace(sourceProbe.PrimaryVideo!.ColorTransfer) && sourceProbe.PrimaryVideo.ColorTransfer != "unknown")
            Assert.Equal(sourceProbe.PrimaryVideo.ColorTransfer, output.PrimaryVideo.ColorTransfer);
        if (!string.IsNullOrWhiteSpace(sourceProbe.PrimaryVideo.ColorPrimaries) && sourceProbe.PrimaryVideo.ColorPrimaries != "unknown")
            Assert.Equal(sourceProbe.PrimaryVideo.ColorPrimaries, output.PrimaryVideo.ColorPrimaries);
        Assert.True(output.PrimaryVideo.IsHdr);
        Assert.True(output.PrimaryVideo.HasMasteringDisplayMetadata);
        Assert.True(output.PrimaryVideo.HasContentLightLevel);
        Assert.True(File.Exists(item.BackupPath!)); // KeepSource still keeps the original .orig backup
    }

    [Fact]
    public async Task Child_database_reuses_admitted_rows_from_parent_database()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var childDir = Path.Combine(area.MediaRoot, "child");
        Directory.CreateDirectory(childDir);
        await TestSupport.MakeJpegAsync(tools, Path.Combine(childDir, "photo.jpg"));
        var service = new FeatureExtractionService(area.Paths, area.Tools, area.Store);
        var parent = await service.ExtractAsync(area.MediaRoot, FeatureScope.Images);
        Assert.Equal(1, parent.FilesScanned);
        Assert.Equal(1, parent.Computed);
        var parentDb = Path.Combine(area.MediaRoot, "file-fp.db");
        Assert.True(File.Exists(parentDb));

        var child = await service.ExtractAsync(childDir, FeatureScope.Images);
        Assert.Equal(1, child.FilesScanned);
        Assert.True(child.ReusedFromDonor >= 1);
        Assert.Equal(0, child.Computed);
        Assert.Equal("complete", child.IndexState);
        Assert.Contains(parentDb, child.DonorDatabases);
        var childDb = Path.Combine(childDir, "file-fp.db");
        Assert.True(File.Exists(childDb));
        using var fp = new FingerprintStore(childDb, readOnly: true);
        var row = Assert.Single(fp.GetActiveRows());
        Assert.Equal(CatalogStates.Active, row.State);
        Assert.Equal(FeatureStates.Ok, row.FeatureState);
        Assert.Equal(FeatureOrigins.Reused, row.FeatureOrigin);
        Assert.Equal(parentDb, row.FeatureSourceDb);
        Assert.NotNull(fp.GetImageFingerprint(row.Id));
    }

    [Fact]
    public async Task Scanner_uses_magic_bytes_marks_mismatch_and_excludes_application_files_and_links_sidecars()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var jpegBytes = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "tmphelp.jpg"));
        // JPEG content under a wrong .png extension: content wins, flagged suspicious.
        File.Move(jpegBytes, Path.Combine(area.MediaRoot, "misleading.png"));
        await File.WriteAllTextAsync(Path.Combine(area.MediaRoot, ".mediaslim.test.tmp"), "temp");
        await File.WriteAllTextAsync(Path.Combine(area.MediaRoot, "file-fp.db"), "not a db");
        await File.WriteAllTextAsync(Path.Combine(area.MediaRoot, "misleading.xmp"), "xmp sidecar");
        await File.WriteAllTextAsync(Path.Combine(area.MediaRoot, "orphan.xmp"), "orphan sidecar");
        var scanner = new MediaScanner(area.MediaRoot, TestSupport.ImagePreset(), tools);
        var result = await scanner.ScanConversionAsync(MediaMode.Image);
        var candidate = result.Entries.Single(e => e.IsCandidate);
        Assert.Equal(MediaKind.Jpeg, candidate.Kind);
        Assert.True(candidate.Suspicious);
        var linked = result.Entries.Single(e => e.IsSidecar && e.SkipCode == ErrorCodes.SidecarLinked);
        Assert.Equal("misleading.xmp", Path.GetFileName(linked.FullPath));
        var orphan = result.Entries.Single(e => e.IsSidecar && e.SkipCode == ErrorCodes.SidecarNeedsReview);
        Assert.Equal("orphan.xmp", Path.GetFileName(orphan.FullPath));
        Assert.True(result.SkippedCounts.ContainsKey(ErrorCodes.ApplicationTemp));
        Assert.True(result.SkippedCounts.ContainsKey(ErrorCodes.FingerprintDatabase));
    }
}
