using MediaSlim.Core;
using Xunit;

namespace MediaSlim.Tests;

public class PathPolicyTests
{
    [Fact]
    public void Image_output_is_same_directory_webp_and_cleanup_target_is_original()
    {
        var p = PathPolicy.GetOutputPaths(@"C:\Pics\Sub\A.JPG", MediaMode.Image);
        Assert.Equal("C:/Pics/Sub/A.webp", p.FinalOutputPath);
        Assert.Null(p.BackupPath);
        Assert.Equal(@"C:\Pics\Sub\A.JPG", p.CleanupTargetPath);
        Assert.False(p.IsSameNameVideo);
    }

    [Fact]
    public void Same_name_video_uses_orig_backup_and_only_backup_is_cleanup_target()
    {
        var p = PathPolicy.GetOutputPaths(@"C:\Pics\A.MP4", MediaMode.Video);
        Assert.True(p.IsSameNameVideo);
        Assert.Equal("C:/Pics/A.mp4", p.FinalOutputPath);
        Assert.Equal("C:/Pics/A.orig.mp4", p.BackupPath);
        Assert.Equal(p.BackupPath, p.CleanupTargetPath);
        Assert.False(PathPolicy.PathsEqual(p.FinalOutputPath, p.CleanupTargetPath));
        Assert.True(PathPolicy.PathsEqual(p.BackupPath, PathPolicy.GetOutputPaths(@"C:\Pics\a.mp4", MediaMode.Video).BackupPath));
    }

    [Fact]
    public void Different_container_video_has_no_backup()
    {
        var p = PathPolicy.GetOutputPaths(@"C:\Pics\A.MOV", MediaMode.Video);
        Assert.False(p.IsSameNameVideo);
        Assert.Null(p.BackupPath);
        Assert.Equal(@"C:\Pics\A.MOV", p.CleanupTargetPath);
        Assert.Equal("C:/Pics/A.mp4", p.FinalOutputPath);
    }

    [Fact]
    public void Two_sources_can_map_to_the_same_target_but_never_overwrite()
    {
        var a = PathPolicy.GetFinalOutputPath(@"C:\Pics\A.jpg", MediaMode.Image);
        var b = PathPolicy.GetFinalOutputPath(@"C:\Pics\A.png", MediaMode.Image);
        Assert.Equal(a, b);
        Assert.Equal("C:/Pics/A.webp", a);
    }

    [Fact]
    public void Comparison_respects_separator_boundaries_and_windows_case_rules()
    {
        Assert.True(PathPolicy.IsWithinOrEqual("/A", "/A"));
        Assert.True(PathPolicy.IsWithinOrEqual("/A", "/A/B/C.jpg"));
        Assert.False(PathPolicy.IsWithinOrEqual("/A", "/AB/C.jpg"));
        Assert.True(PathPolicy.IsWithinOrEqual(@"\\server\share\photos", @"\\SERVER\SHARE\Photos\2024\a.jpg"));
        Assert.False(PathPolicy.IsWithinOrEqual(@"C:\A\", @"C:\AB"));
        Assert.True(PathPolicy.PathsEqual(@"C:\Pics\A.MP4", "c:/pics/a.mp4"));
        Assert.False(PathPolicy.PathsEqual(@"C:\Pics\A", @"C:\Pics\B"));
    }

    [Fact]
    public void Excluded_names_and_application_files()
    {
        foreach (var n in new[] { "@eaDir", "#recycle", "$RECYCLE.BIN", "System Volume Information", ".Trash-1000" })
            Assert.True(PathPolicy.IsExcludedDirectoryName(n));
        Assert.False(PathPolicy.IsExcludedDirectoryName("Photos"));
        Assert.True(PathPolicy.IsTempFileName(".mediaslim.1234abcd-1234-1234-1234-1234abcd1234.tmp"));
        Assert.False(PathPolicy.IsTempFileName("normal.tmp"));
        Assert.True(PathPolicy.IsFingerprintDatabaseFileName("file-fp.db"));
        Assert.True(PathPolicy.IsFingerprintDatabaseFileName("file-fp.db-wal"));
        Assert.False(PathPolicy.IsApplicationFileName("photo.jpg"));
        Assert.True(PathPolicy.IsSidecarFileName("a.XMP"));
        Assert.True(PathPolicy.IsSidecarFileName("a.aae"));
    }

    [Fact]
    public void Temp_path_is_in_same_directory_and_has_unique_uuid_pattern()
    {
        var a = PathPolicy.CreateTempPath(@"C:\Pics\A.JPG");
        var b = PathPolicy.CreateTempPath(@"C:\Pics\A.JPG");
        Assert.NotEqual(a, b);
        Assert.StartsWith("C:/Pics/", a);
        Assert.True(PathPolicy.IsTempFileName(Path.GetFileName(a.Replace('/', Path.DirectorySeparatorChar))));
    }

    [Fact]
    public void Start_button_text_changes_with_cleanup_policy()
    {
        Assert.Equal("开始转换（保留源文件）", PathPolicy.StartButtonText(CleanupMode.KeepSource));
        Assert.Equal("开始转换并清理", PathPolicy.StartButtonText(CleanupMode.AfterConversion));
        Assert.Equal("开始转换并清理", PathPolicy.StartButtonText(CleanupMode.OnCommit));
        Assert.NotEqual(PathPolicy.StartButtonText(CleanupMode.KeepSource), PathPolicy.StartButtonText(CleanupMode.AfterConversion));
        Assert.Contains("不可恢复", PathPolicy.CleanupModeDescription(CleanupMode.AfterConversion));
    }

    [Fact]
    public void Space_estimates_depend_on_policy_and_quality()
    {
        var items = new[]
        {
            new SpaceEstimateItem(1_000_000, 82, MediaMode.Image),
            new SpaceEstimateItem(2_000_000, 24, MediaMode.Video),
        };
        var after = SpaceEstimator.Estimate(items, CleanupMode.AfterConversion);
        var immediate = SpaceEstimator.Estimate(items, CleanupMode.OnCommit);
        var keep = SpaceEstimator.Estimate(items, CleanupMode.KeepSource);
        Assert.Equal(after.SourceBytes + after.EstimatedOutputBytes, after.PeakBytes);
        Assert.Equal(after.EstimatedOutputBytes, keep.PeakBytes);
        Assert.True(immediate.PeakBytes <= after.PeakBytes);
        Assert.True(immediate.PeakBytes >= keep.PeakBytes);
        Assert.True(SpaceEstimator.EstimateOutputBytes(MediaMode.Image, 1000, 90) >
                    SpaceEstimator.EstimateOutputBytes(MediaMode.Image, 1000, 75));
        Assert.True(SpaceEstimator.EstimateOutputBytes(MediaMode.Video, 1000, 18) >
                    SpaceEstimator.EstimateOutputBytes(MediaMode.Video, 1000, 27));
    }
}

public class JobStateRulesTests
{
    [Fact]
    public void All_skipped_is_completed_with_zero_converted()
    {
        Assert.Equal(JobStatus.Completed,
            JobStateRules.DetermineTerminal([FileState.Skipped, FileState.Skipped], false, true));
    }

    [Fact]
    public void Success_plus_failure_is_partial()
    {
        Assert.Equal(JobStatus.Partial,
            JobStateRules.DetermineTerminal([FileState.Committed, FileState.Failed], false, true));
        Assert.Equal(JobStatus.Partial,
            JobStateRules.DetermineTerminal([FileState.Cleaned, FileState.CleanupFailed], false, true));
        Assert.Equal(JobStatus.Partial,
            JobStateRules.DetermineTerminal([FileState.Cleaned, FileState.Failed, FileState.Failed], false, true));
    }

    [Fact]
    public void Failure_only_is_failed_but_success_only_is_completed()
    {
        Assert.Equal(JobStatus.Failed,
            JobStateRules.DetermineTerminal([FileState.Failed, FileState.Skipped], false, true));
        Assert.Equal(JobStatus.Completed,
            JobStateRules.DetermineTerminal([FileState.Cleaned], false, true));
        Assert.Equal(JobStatus.Completed,
            JobStateRules.DetermineTerminal([FileState.Committed], false, true));
        Assert.Equal(JobStatus.Completed,
            JobStateRules.DetermineTerminal([FileState.Cleaned, FileState.Skipped], false, true));
    }

    [Fact]
    public void Terminal_is_not_decided_while_unresolved_or_queue_not_drained()
    {
        Assert.Null(JobStateRules.DetermineTerminal([FileState.CleanupPending], false, true));
        Assert.Null(JobStateRules.DetermineTerminal([FileState.Cleaning], false, true));
        Assert.Null(JobStateRules.DetermineTerminal([FileState.Committing], false, true));
        Assert.Null(JobStateRules.DetermineTerminal([FileState.Queued], false, true));
        Assert.Null(JobStateRules.DetermineTerminal([FileState.Cleaned], false, false));
    }

    [Fact]
    public void Cancelled_always_wins()
    {
        Assert.Equal(JobStatus.Cancelled,
            JobStateRules.DetermineTerminal([FileState.Cleaned, FileState.Failed], true, true));
        Assert.Equal(JobStatus.Cancelled, JobStateRules.DetermineTerminal([], true, false));
    }

    [Fact]
    public void Only_f6_committed_files_may_enter_cleanup_queue()
    {
        foreach (var s in new[]
                 {
                     FileState.Queued, FileState.Encoding, FileState.Verifying, FileState.Committing,
                     FileState.CleanupPending, FileState.Cleaned, FileState.Failed, FileState.Skipped,
                     FileState.CleanupFailed, FileState.Cancelled,
                 })
            Assert.False(JobStateRules.MayScheduleCleanup(s, CleanupMode.AfterConversion));
        Assert.True(JobStateRules.MayScheduleCleanup(FileState.Committed, CleanupMode.AfterConversion));
        Assert.True(JobStateRules.MayScheduleCleanup(FileState.Committed, CleanupMode.OnCommit));
        Assert.False(JobStateRules.MayScheduleCleanup(FileState.Committed, CleanupMode.KeepSource));
        Assert.False(JobStateRules.MayScheduleCleanup(FileState.CleanupFailed, CleanupMode.OnCommit));
    }

    [Fact]
    public void Converted_success_includes_cleanup_failed_but_not_failed()
    {
        Assert.True(JobStateRules.IsConvertedSuccess(FileState.CleanupFailed));
        Assert.True(JobStateRules.IsConvertedSuccess(FileState.Cleaned));
        Assert.False(JobStateRules.IsConvertedSuccess(FileState.Failed));
        Assert.False(JobStateRules.IsConvertedSuccess(FileState.Skipped));
        Assert.False(JobStateRules.IsConvertedSuccess(FileState.Cancelled));
        Assert.True(JobStateRules.IsConvertedSuccess(FileState.Committed));
    }

    [Fact]
    public void Counts_reflect_states_and_released_bytes_only_from_cleaned()
    {
        var states = new[]
        {
            FileState.Cleaned, FileState.CleanupPending, FileState.Failed, FileState.Skipped,
            FileState.CleanupFailed, FileState.Cancelled, FileState.Committed,
        };
        var c = JobStateRules.ComputeCounts(states, releasedBytes: 42, pendingCleanupBytes: 7);
        Assert.Equal(4, c.Converted); // Cleaned, CleanupPending, CleanupFailed, Committed
        Assert.Equal(1, c.Cleaned);
        Assert.Equal(1, c.Failed);
        Assert.Equal(1, c.Skipped);
        Assert.Equal(1, c.CleanupFailed);
        Assert.Equal(1, c.Cancelled);
        Assert.Equal(1, c.PendingCleanup);
        Assert.Equal(42, c.ReleasedBytes);
    }
}
