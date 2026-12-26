using MediaSlim.Core;
using MediaSlim.Worker.Jobs;
using Xunit;

namespace MediaSlim.Tests;

[Collection("integration")]
public class PreflightPermissionTests
{
    [Fact]
    public async Task Unwritable_root_fails_preflight_with_stage_path_hresult_and_returns_to_draft()
    {
        if (!TestSupport.ToolsReady(out var tools)) return;
        if (OperatingSystem.IsWindows() || Environment.IsPrivilegedProcess) return; // chmod cannot simulate Windows ACL/root
        using var area = new TempArea();
        await TestSupport.MakeJpegAsync(tools, Path.Combine(area.MediaRoot, "photo.jpg"));
        var originalMode = File.GetUnixFileMode(area.MediaRoot);
        var readOnlyMode = originalMode & ~(UnixFileMode.UserWrite | UnixFileMode.GroupWrite | UnixFileMode.OtherWrite);
        File.SetUnixFileMode(area.MediaRoot, readOnlyMode);
        try
        {
            // If the environment still allows writes (e.g. a privileged test runner), this
            // test cannot simulate the denial; leave the passing path to the other tests.
            try
            {
                var attempt = Path.Combine(area.MediaRoot, ".permission-attempt.tmp");
                await File.WriteAllTextAsync(attempt, "x");
                File.Delete(attempt);
                return;
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }

            var job = await area.Runner.CreateAndPrepareAsync(area.MediaRoot, MediaMode.Image, CleanupMode.KeepSource,
                TestSupport.ImagePreset(extract: false), concurrency: 2);
            var preflight = MediaSlimJson.FromJson<PreflightResult>(job.PreflightJson)!;
            Assert.False(preflight.Passed);
            Assert.False(preflight.ProbeSucceeded);
            Assert.Equal(JobStatus.Draft, job.Status);
            Assert.Equal(JobStatus.Draft, area.Store.GetJob(job.Id)!.Status);
            Assert.Contains(preflight.Reasons, r =>
                r.Contains("根目录写/删探针失败", StringComparison.Ordinal) &&
                r.Contains(area.MediaRoot, StringComparison.Ordinal));
            Assert.Contains(preflight.Reasons, r => r.Contains("HRESULT", StringComparison.Ordinal));
            Assert.Contains(preflight.Reasons, r => r.Contains("不是只读", StringComparison.Ordinal));
            Assert.Contains(preflight.Reasons, r => r.Contains("源目录", StringComparison.Ordinal));
            Assert.NotNull(job.ErrorMessage);
            Assert.Contains(area.MediaRoot, job.ErrorMessage!);
            Assert.False(job.PauseRequested);
        }
        finally
        {
            File.SetUnixFileMode(area.MediaRoot, originalMode);
        }
    }
}
