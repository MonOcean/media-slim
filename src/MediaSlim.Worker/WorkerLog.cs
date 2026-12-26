using System.Globalization;

namespace MediaSlim.Worker;

/// <summary>Small append-only local log; never written into the media directory.</summary>
public static class WorkerLog
{
    private static readonly object Gate = new();

    public static void Info(AppPaths paths, string message) => Write(paths, "INFO", message);
    public static void Warn(AppPaths paths, string message) => Write(paths, "WARN", message);
    public static void Error(AppPaths paths, string message) => Write(paths, "ERROR", message);

    private static void Write(AppPaths paths, string level, string message)
    {
        try
        {
            var file = Path.Combine(paths.LogsDir, $"worker-{DateTime.Now:yyyyMMdd}.log");
            var line = $"{DateTime.Now.ToString("O", CultureInfo.InvariantCulture)} [{level}] {message}{Environment.NewLine}";
            lock (Gate) File.AppendAllText(file, line);
        }
        catch
        {
            // A logging failure must never fail a conversion or cleanup operation.
        }
    }
}
