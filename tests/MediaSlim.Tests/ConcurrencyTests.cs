using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker.Jobs;
using MediaSlim.Worker.Util;
using Xunit;

namespace MediaSlim.Tests;

[Collection("integration")]
public class ConcurrencyIntegrationTests
{
    private static string MakeImage(string mediaRoot, string template, string name)
    {
        var path = Path.Combine(mediaRoot, name);
        File.Copy(template, path, overwrite: true);
        return path;
    }

    [Theory]
    [InlineData(CleanupMode.AfterConversion)]
    [InlineData(CleanupMode.OnCommit)]
    public async Task Concurrent_file_workers_complete_all_cleanup_and_never_double_process(CleanupMode cleanupMode)
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var template = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.Root, "template.jpg"));
        for (var i = 0; i < 8; i++) MakeImage(area.MediaRoot, template, $"photo-{i}.jpg");
        var preset = TestSupport.ImagePreset(extract: false);
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, cleanupMode, preset, concurrency: 4);
        Assert.Equal(4, job.Concurrency);
        var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
        Assert.True(preflight.Passed, string.Join("; ", preflight.Reasons));
        Assert.Equal(8, preflight.CandidateCount);
        Assert.Equal(4, preflight.Concurrency);

        var outcome = await area.Runner.RunAsync(job.Id);
        var items = area.Store.GetFileItems(job.Id);
        Assert.Equal(JobStatus.Completed, outcome.Status);
        Assert.Equal(8, outcome.Converted);
        Assert.Equal(8, outcome.Cleaned);
        Assert.Equal(items.Sum(i => i.SourceSize), outcome.ReleasedBytes);
        Assert.All(items, i => Assert.Equal(FileState.Cleaned, i.State));
        Assert.All(items, i => Assert.Single(area.Store.GetAttempts(i.Id)));
        Assert.Equal(8, Directory.GetFiles(area.MediaRoot, "*.webp").Length);
        Assert.Empty(Directory.GetFiles(area.MediaRoot, "*.jpg"));
        Assert.Empty(Directory.GetFiles(area.MediaRoot, ".mediaslim.*.tmp"));
    }

    [Fact]
    public async Task Suspend_resume_still_only_runs_boundary_safe_files_under_concurrency()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var template = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.Root, "template.jpg"));
        for (var i = 0; i < 4; i++) MakeImage(area.MediaRoot, template, $"photo-{i}.jpg");
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.AfterConversion,
            TestSupport.ImagePreset(extract: false), concurrency: 2);
        area.Store.SetPauseRequested(job.Id, true);
        var paused = await area.Runner.RunAsync(job.Id);
        Assert.True(paused.Paused);
        var afterPause = area.Store.GetFileItems(job.Id);
        Assert.Equal(4, afterPause.Count(i => i.State == FileState.Queued));
        Assert.Equal(4, Directory.GetFiles(area.MediaRoot, "*.jpg").Length);
        Assert.Empty(Directory.GetFiles(area.MediaRoot, "*.webp"));

        area.Store.SetPauseRequested(job.Id, false);
        var resumed = await area.Runner.RunAsync(job.Id);
        Assert.Equal(JobStatus.Completed, resumed.Status);
        Assert.Equal(4, resumed.Cleaned);
        Assert.Empty(Directory.GetFiles(area.MediaRoot, "*.jpg"));
        Assert.Equal(4, Directory.GetFiles(area.MediaRoot, "*.webp").Length);
    }

    [Fact]
    public async Task Two_jobs_run_parallel_with_independent_stores_and_both_finish()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        var template = await TestSupport.MakeJpegAsync(tools, Path.Combine(area.Root, "template.jpg"));
        var rootA = Path.Combine(area.MediaRoot, "job-a");
        var rootB = Path.Combine(area.MediaRoot, "job-b");
        Directory.CreateDirectory(rootA);
        Directory.CreateDirectory(rootB);
        MakeImage(rootA, template, "a1.jpg");
        MakeImage(rootA, template, "a2.jpg");
        MakeImage(rootB, template, "b1.jpg");
        MakeImage(rootB, template, "b2.jpg");
        var preset = TestSupport.ImagePreset(extract: false);
        var jobA = await area.Runner.CreateAndPrepareAsync(rootA, MediaMode.Image, CleanupMode.AfterConversion, preset, concurrency: 2);
        var jobB = await area.Runner.CreateAndPrepareAsync(rootB, MediaMode.Image, CleanupMode.AfterConversion, preset, concurrency: 2);
        Assert.Equal(JobStatus.Ready, jobA.Status);
        Assert.Equal(JobStatus.Ready, jobB.Status);

        using var secondStore = new JobStore(area.Paths.JobsDbPath);
        var secondRunner = new JobRunner(area.Paths, secondStore, area.Tools);
        var outcomes = await Task.WhenAll(area.Runner.RunAsync(jobA.Id), secondRunner.RunAsync(jobB.Id));
        Assert.All(outcomes, o => Assert.Equal(JobStatus.Completed, o.Status));
        Assert.All(outcomes, o => Assert.Equal(2, o.Cleaned));
        Assert.Equal(2, Directory.GetFiles(rootA, "*.webp").Length);
        Assert.Equal(2, Directory.GetFiles(rootB, "*.webp").Length);
        Assert.Equal(JobStatus.Completed, area.Store.GetJob(jobA.Id)!.Status);
        Assert.Equal(JobStatus.Completed, area.Store.GetJob(jobB.Id)!.Status);
        Assert.Equal(2, area.Store.GetCounts(jobA.Id).Cleaned);
        Assert.Equal(2, area.Store.GetCounts(jobB.Id).Cleaned);
    }

    [Fact]
    public async Task Second_runner_on_the_same_job_is_rejected_by_the_job_lock()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        using var area = new TempArea();
        await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.KeepSource,
            TestSupport.ImagePreset(extract: false), concurrency: 2);
        using var held = ExclusiveFileLock.Acquire(area.Paths.LocksDir, "job:" + job.Id, TimeSpan.Zero);
        var ex = await Assert.ThrowsAsync<InvalidOperationException>(() => area.Runner.RunAsync(job.Id));
        Assert.Contains("另一个 worker", ex.Message);
        Assert.True(File.Exists(Path.Combine(area.MediaRoot, "photo.jpg")));
    }
}

public class RegressionGuardTests
{
    private static string RepoRoot()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir is not null)
        {
            if (File.Exists(Path.Combine(dir.FullName, "MediaSlim.slnx"))) return dir.FullName;
            dir = dir.Parent;
        }
        throw new InvalidOperationException("repository root not found from test output directory");
    }

    [Fact]
    public void ProgressBar_value_binding_is_explicitly_one_way()
    {
        // Regression: ProgressBar.Value defaults to TwoWay and throws at window load when
        // bound to the read-only MainViewModel.ProgressPercent.
        var xaml = File.ReadAllText(Path.Combine(RepoRoot(), "src", "MediaSlim.App", "MainWindow.xaml"));
        Assert.Contains("Value=\"{Binding ProgressPercent, Mode=OneWay}\"", xaml);
        Assert.DoesNotContain("Value=\"{Binding ProgressPercent}\"", xaml);
    }

    [Fact]
    public void Packaging_script_never_copies_the_worker_publish_tree_over_the_app()
    {
        var script = File.ReadAllText(Path.Combine(RepoRoot(), "scripts", "package-windows.ps1"));
        Assert.DoesNotContain("MediaSlim.Worker.csproj", script, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("Copy-Item \"publish\\worker\\*\"", script);
        Assert.Contains("MediaSlim.Worker.exe", script);
        Assert.Contains("WindowsBase", script);
        Assert.Contains("tools --self-test", script);
        Assert.True(File.Exists(Path.Combine(RepoRoot(), "scripts", "smoke-windows.ps1")));
    }

    [Fact]
    public void Toolchain_manifest_pins_no_wic_cwebp_and_verified_ffmpeg()
    {
        var manifest = File.ReadAllText(Path.Combine(RepoRoot(), "toolchain.lock.json"));
        Assert.Contains("no-wic", manifest);
        Assert.Contains("00356ae0ad7c466ff2e0e7db2233233c2165563ff08d03827c1a05b4f47606af", manifest);
        Assert.Contains("9.1-essentials_build", manifest);
        Assert.Contains("b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd", manifest);
    }
}
