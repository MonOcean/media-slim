namespace MediaSlim.Worker;

/// <summary>Raised when no usable local data directory exists. The message is safe to show to a user.</summary>
public sealed class DataDirectoryException : Exception
{
    public DataDirectoryException(string message, Exception? inner = null) : base(message, inner) { }
}

/// <summary>Locates local application state. Media directories never store job state or logs.</summary>
public sealed class AppPaths
{
    public string DataDir { get; }
    public string JobsDbPath => Path.Combine(DataDir, "jobs.db");
    public string ReportsDir => Path.Combine(DataDir, "reports");
    public string LogsDir => Path.Combine(DataDir, "logs");
    public string LocksDir => Path.Combine(DataDir, "locks");
    public string SettingsPath => Path.Combine(DataDir, "settings.json");

    /// <summary>True when the default data directory was unusable and a writable fallback was used.</summary>
    public bool IsFallback { get; private set; }
    public string? FallbackFrom { get; private set; }
    public string? FallbackReason { get; private set; }

    /// <summary>User-facing notice after falling back; null when the default directory worked.</summary>
    public string? FallbackNotice
    {
        get
        {
            if (!IsFallback) return null;
            var tempNotice = IsUnderTemp(DataDir)
                ? "\n\n注意：这是系统临时目录中的数据，Windows 清理临时文件后可能被删除。建议设置 MEDIASLIM_DATA_DIR 指向一个固定可写目录。"
                : "";
            return $"无法写入默认数据目录：\n{FallbackFrom}\n\n原因：{FallbackReason}\n\n" +
                   $"已改用备用数据目录：\n{DataDir}\n\n任务库、日志和报告会保存在这个目录。{tempNotice}";
        }
    }

    private AppPaths(string dataDir)
    {
        DataDir = Path.GetFullPath(dataDir);
    }

    /// <summary>
    /// Resolve the data directory. An explicit override / MEDIASLIM_DATA_DIR is never silently
    /// replaced. The default <c>%LOCALAPPDATA%\MediaSlim</c> falls back to other per-user
    /// writable locations when its directory cannot be created or written.
    /// </summary>
    public static AppPaths Resolve(string? overrideDir = null)
    {
        var explicitDir = overrideDir;
        if (string.IsNullOrWhiteSpace(explicitDir))
            explicitDir = Environment.GetEnvironmentVariable("MEDIASLIM_DATA_DIR");
        if (!string.IsNullOrWhiteSpace(explicitDir))
            return CreateExplicit(explicitDir);

        return ResolveWithFallback(GetDefaultCandidates());
    }

    /// <summary>Resolve from an explicit candidate list (the default list is built by <see cref="Resolve"/>).</summary>
    public static AppPaths ResolveWithFallback(IReadOnlyList<string> candidates)
    {
        if (candidates is null || candidates.Count == 0)
            throw new DataDirectoryException("没有可用的 MediaSlim 数据目录候选。请设置环境变量 MEDIASLIM_DATA_DIR 到一个当前用户可写的目录。");

        var failures = new List<string>();
        var seen = new HashSet<string>(OperatingSystem.IsWindows() ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal);
        string? firstCandidate = null;
        string? firstFailure = null;
        foreach (var candidate in candidates)
        {
            if (string.IsNullOrWhiteSpace(candidate)) continue;
            string fullPath;
            try { fullPath = Path.GetFullPath(candidate); }
            catch (Exception ex)
            {
                firstCandidate ??= candidate;
                firstFailure ??= $"{candidate}: {ex.GetType().Name}: {ex.Message}";
                failures.Add($"{candidate}: {ex.GetType().Name}: {ex.Message}");
                continue;
            }
            if (!seen.Add(fullPath)) continue;
            firstCandidate ??= fullPath;
            try
            {
                var paths = new AppPaths(fullPath);
                paths.EnsureCreated();
                if (failures.Count > 0)
                {
                    paths.IsFallback = true;
                    paths.FallbackFrom = firstCandidate;
                    paths.FallbackReason = firstFailure;
                }
                return paths;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or System.Security.SecurityException
                                           or NotSupportedException or ArgumentException)
            {
                firstFailure ??= $"{fullPath}: {ex.GetType().Name}: {ex.Message}";
                failures.Add($"{fullPath}: {ex.GetType().Name}: {ex.Message}");
            }
        }

        var detail = failures.Count == 0 ? "所有候选路径均为空。" : string.Join("\n", failures);
        throw new DataDirectoryException(
            "MediaSlim 无法创建或写入本地数据目录。已尝试：\n" + detail +
            "\n\n请检查当前 Windows 用户对这些目录的写权限；也可以把环境变量 MEDIASLIM_DATA_DIR 设置为一个当前用户可写的固定目录后重启 MediaSlim。");
    }

    private static AppPaths CreateExplicit(string dir)
    {
        AppPaths paths;
        try
        {
            paths = new AppPaths(dir);
        }
        catch (Exception ex)
        {
            throw new DataDirectoryException(
                $"数据目录无效：{dir}\n{ex.GetType().Name}: {ex.Message}\n\n" +
                "请把环境变量 MEDIASLIM_DATA_DIR（或 --data-dir）设置为一个当前用户可写的目录。", ex);
        }
        try
        {
            paths.EnsureCreated();
            return paths;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or System.Security.SecurityException
                                       or NotSupportedException or ArgumentException)
        {
            throw new DataDirectoryException(
                $"无法创建或写入指定的数据目录：\n{paths.DataDir}\n\n{ex.GetType().Name}: {ex.Message}\n\n" +
                "请把环境变量 MEDIASLIM_DATA_DIR（或 --data-dir）设置为一个当前用户可写的目录。", ex);
        }
    }

    private static IReadOnlyList<string> GetDefaultCandidates()
    {
        var candidates = new List<string>();
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (string.IsNullOrWhiteSpace(local))
            local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".mediaslim");
        candidates.Add(Path.Combine(local, "MediaSlim"));

        var roaming = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
        if (!string.IsNullOrWhiteSpace(roaming)) candidates.Add(Path.Combine(roaming, "MediaSlim"));

        if (!string.IsNullOrWhiteSpace(AppContext.BaseDirectory))
            candidates.Add(Path.Combine(AppContext.BaseDirectory, "MediaSlimData"));

        try
        {
            var temp = Path.GetTempPath();
            if (!string.IsNullOrWhiteSpace(temp)) candidates.Add(Path.Combine(temp, "MediaSlim"));
        }
        catch { }

        return candidates;
    }

    private static bool IsUnderTemp(string path)
    {
        try
        {
            var temp = Path.GetFullPath(Path.GetTempPath());
            var full = Path.GetFullPath(path);
            return full.StartsWith(temp.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar,
                OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);
        }
        catch { return false; }
    }

    public void EnsureCreated()
    {
        Directory.CreateDirectory(DataDir);
        Directory.CreateDirectory(ReportsDir);
        Directory.CreateDirectory(LogsDir);
        Directory.CreateDirectory(LocksDir);
    }

    public string ReportDirFor(string jobId)
    {
        var safe = new string(jobId.Where(c => char.IsLetterOrDigit(c) || c is '-' or '_').ToArray());
        if (safe.Length == 0) safe = "job";
        return Path.Combine(ReportsDir, safe);
    }
}
