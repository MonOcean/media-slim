namespace MediaSlim.Worker;

/// <summary>Locates local application state. Media directories never store job state or logs.</summary>
public sealed class AppPaths
{
    public string DataDir { get; }
    public string JobsDbPath => Path.Combine(DataDir, "jobs.db");
    public string ReportsDir => Path.Combine(DataDir, "reports");
    public string LogsDir => Path.Combine(DataDir, "logs");
    public string LocksDir => Path.Combine(DataDir, "locks");
    public string SettingsPath => Path.Combine(DataDir, "settings.json");

    private AppPaths(string dataDir)
    {
        DataDir = Path.GetFullPath(dataDir);
    }

    public static AppPaths Resolve(string? overrideDir = null)
    {
        var dir = overrideDir;
        if (string.IsNullOrWhiteSpace(dir)) dir = Environment.GetEnvironmentVariable("MEDIASLIM_DATA_DIR");
        if (string.IsNullOrWhiteSpace(dir))
        {
            var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrWhiteSpace(local)) local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".mediaslim");
            dir = Path.Combine(local, "MediaSlim");
        }
        var paths = new AppPaths(dir);
        paths.EnsureCreated();
        return paths;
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
