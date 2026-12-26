using MediaSlim.Worker;
using Xunit;

namespace MediaSlim.Tests;

public class AppPathsTests
{
    [Fact]
    public void A_file_blocking_the_default_data_path_falls_back_to_a_writable_directory()
    {
        var root = Path.Combine(Path.GetTempPath(), "mediaslim-apppaths-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            var blocked = Path.Combine(root, "MediaSlim"); // cannot be a data directory: it is a file
            File.WriteAllText(blocked, "not a directory");
            var fallback = Path.Combine(root, "fallback");

            var paths = AppPaths.ResolveWithFallback([blocked, fallback]);

            Assert.True(paths.IsFallback);
            Assert.Equal(Path.GetFullPath(fallback), paths.DataDir);
            Assert.Equal(Path.GetFullPath(blocked), paths.FallbackFrom);
            Assert.False(string.IsNullOrWhiteSpace(paths.FallbackReason));
            Assert.True(Directory.Exists(paths.ReportsDir));
            Assert.True(Directory.Exists(paths.LogsDir));
            Assert.True(Directory.Exists(paths.LocksDir));
            Assert.Contains("备用数据目录", paths.FallbackNotice);
            Assert.Contains(paths.DataDir, paths.FallbackNotice);
        }
        finally
        {
            try { Directory.Delete(root, recursive: true); } catch { }
        }
    }

    [Fact]
    public void When_all_candidates_fail_the_error_lists_them_and_names_the_override_variable()
    {
        var root = Path.Combine(Path.GetTempPath(), "mediaslim-apppaths-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            var blocked = Path.Combine(root, "MediaSlim");
            File.WriteAllText(blocked, "not a directory");
            var ex = Assert.Throws<DataDirectoryException>(() => AppPaths.ResolveWithFallback([blocked]));
            Assert.Contains(blocked, ex.Message);
            Assert.Contains("MEDIASLIM_DATA_DIR", ex.Message);
        }
        finally
        {
            try { Directory.Delete(root, recursive: true); } catch { }
        }
    }

    [Fact]
    public void An_explicit_unwritable_data_directory_is_not_silently_replaced()
    {
        var root = Path.Combine(Path.GetTempPath(), "mediaslim-apppaths-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            var blocked = Path.Combine(root, "MediaSlim");
            File.WriteAllText(blocked, "not a directory");
            var ex = Assert.Throws<DataDirectoryException>(() => AppPaths.Resolve(overrideDir: blocked));
            Assert.Contains(blocked, ex.Message);
            Assert.Contains("MEDIASLIM_DATA_DIR", ex.Message);
            Assert.False(Directory.Exists(Path.Combine(root, "MediaSlimData")));
        }
        finally
        {
            try { Directory.Delete(root, recursive: true); } catch { }
        }
    }

    [Fact]
    public void Unix_permission_denied_on_the_first_candidate_also_falls_back()
    {
        if (OperatingSystem.IsWindows() || Environment.IsPrivilegedProcess) return;
        var root = Path.Combine(Path.GetTempPath(), "mediaslim-apppaths-" + Guid.NewGuid().ToString("N"));
        var blocked = Path.Combine(root, "MediaSlim");
        Directory.CreateDirectory(blocked);
        var originalMode = File.GetUnixFileMode(blocked);
        File.SetUnixFileMode(blocked, originalMode & ~(UnixFileMode.UserWrite | UnixFileMode.GroupWrite | UnixFileMode.OtherWrite));
        try
        {
            var fallback = Path.Combine(root, "fallback");
            var paths = AppPaths.ResolveWithFallback([blocked, fallback]);
            Assert.True(paths.IsFallback);
            Assert.Equal(Path.GetFullPath(fallback), paths.DataDir);
            Assert.Contains("UnauthorizedAccessException", paths.FallbackReason ?? "");
            Assert.True(Directory.Exists(paths.ReportsDir));
        }
        finally
        {
            File.SetUnixFileMode(blocked, originalMode);
            try { Directory.Delete(root, recursive: true); } catch { }
        }
    }
}
