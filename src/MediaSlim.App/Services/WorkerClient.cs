using System.Diagnostics;
using System.IO;
using System.Text;
using MediaSlim.Worker;

namespace MediaSlim.App.Services;

public sealed record WorkerResult(int ExitCode, string StdOut, string StdErr);

/// <summary>
/// Starts the separate worker process with an argument list (never a shell) and captures
/// UTF-8 output. The worker owns all conversions; the GUI only displays persisted state.
/// </summary>
public sealed class WorkerClient
{
    private readonly AppPaths _paths;

    public WorkerClient(AppPaths paths) => _paths = paths;

    public async Task<WorkerResult> RunAsync(IReadOnlyList<string> args, CancellationToken ct = default)
    {
        var (fileName, prefix) = ResolveWorker();
        var psi = new ProcessStartInfo
        {
            FileName = fileName,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            CreateNoWindow = true,
            StandardOutputEncoding = new UTF8Encoding(false),
            StandardErrorEncoding = new UTF8Encoding(false),
            WorkingDirectory = AppContext.BaseDirectory,
        };
        foreach (var a in prefix) psi.ArgumentList.Add(a);
        foreach (var a in args) psi.ArgumentList.Add(a);
        psi.ArgumentList.Add("--data-dir");
        psi.ArgumentList.Add(_paths.DataDir);

        var toolDir = FindToolDir();
        if (toolDir is not null) psi.Environment["MEDIASLIM_TOOL_DIR"] = toolDir;

        using var process = new Process { StartInfo = psi };
        if (!process.Start()) throw new InvalidOperationException("无法启动 MediaSlim.Worker。");
        var stdout = process.StandardOutput.ReadToEndAsync(CancellationToken.None);
        var stderr = process.StandardError.ReadToEndAsync(CancellationToken.None);
        await process.WaitForExitAsync(ct).ConfigureAwait(false);
        return new WorkerResult(process.ExitCode, await stdout.ConfigureAwait(false), await stderr.ConfigureAwait(false));
    }

    private (string FileName, List<string> Prefix) ResolveWorker()
    {
        var candidates = new List<string>();
        var env = Environment.GetEnvironmentVariable("MEDIASLIM_WORKER");
        if (!string.IsNullOrWhiteSpace(env)) candidates.Add(env);
        var baseDir = AppContext.BaseDirectory;
        candidates.Add(Path.Combine(baseDir, "MediaSlim.Worker.exe"));
        candidates.Add(Path.Combine(baseDir, "MediaSlim.Worker.dll"));
        candidates.Add(Path.Combine(baseDir, "worker", "MediaSlim.Worker.exe"));
        candidates.Add(Path.Combine(baseDir, "worker", "MediaSlim.Worker.dll"));

        var dir = new DirectoryInfo(baseDir);
        for (var i = 0; i < 8 && dir is not null; i++, dir = dir.Parent)
        {
            foreach (var config in new[] { "Debug", "Release" })
            {
                candidates.Add(Path.Combine(dir.FullName, "src", "MediaSlim.Worker", "bin", config, "net10.0", "MediaSlim.Worker.exe"));
                candidates.Add(Path.Combine(dir.FullName, "src", "MediaSlim.Worker", "bin", config, "net10.0", "MediaSlim.Worker.dll"));
            }
        }

        foreach (var candidate in candidates)
        {
            if (!File.Exists(candidate)) continue;
            if (candidate.EndsWith(".dll", StringComparison.OrdinalIgnoreCase))
                return ("dotnet", [candidate]);
            return (candidate, []);
        }
        throw new InvalidOperationException("找不到 MediaSlim.Worker（可设置 MEDIASLIM_WORKER 环境变量指向 exe 或 dll）。");
    }

    private static string? FindToolDir()
    {
        var env = Environment.GetEnvironmentVariable("MEDIASLIM_TOOL_DIR");
        if (!string.IsNullOrWhiteSpace(env) && Directory.Exists(env)) return env;
        var bundled = Path.Combine(AppContext.BaseDirectory, "tools");
        return Directory.Exists(bundled) ? bundled : null;
    }
}
