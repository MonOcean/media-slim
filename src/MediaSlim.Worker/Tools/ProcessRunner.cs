using System.Diagnostics;
using System.Text;

namespace MediaSlim.Worker.Tools;

public sealed record ToolCommand(string FileName, IReadOnlyList<string>? PrefixArgs = null)
{
    public IReadOnlyList<string> Compose(IEnumerable<string> args) =>
        PrefixArgs is { Count: > 0 } ? [.. PrefixArgs, .. args] : args.ToList();

    public override string ToString() => FileName;
}

public sealed record ProcessResult(
    int ExitCode,
    string StdOut,
    string StdErr,
    bool TimedOut,
    string FileName,
    IReadOnlyList<string> Args)
{
    public bool Success => ExitCode == 0 && !TimedOut;

    public string Tail(int maxChars = 4000) =>
        StdErr.Length <= maxChars ? StdErr : StdErr[^maxChars..];

    public string DescribeFailure() =>
        TimedOut ? $"{(Path.GetFileName(FileName))} timed out" :
        $"{(Path.GetFileName(FileName))} exited {ExitCode}: {Tail(600).Trim()}";
}

public sealed class ToolExecutionException : Exception
{
    public ToolExecutionException(string message) : base(message) { }
}

/// <summary>Runs external tools with an argument list; never goes through a shell.</summary>
public static class ProcessRunner
{
    public static async Task<ProcessResult> RunAsync(ToolCommand command, IEnumerable<string> args,
        TimeSpan timeout, CancellationToken cancellationToken = default)
    {
        var argList = command.Compose(args).ToArray();
        var psi = new ProcessStartInfo
        {
            FileName = command.FileName,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            RedirectStandardInput = true,
            CreateNoWindow = true,
            StandardOutputEncoding = new UTF8Encoding(false),
            StandardErrorEncoding = new UTF8Encoding(false),
        };
        foreach (var a in argList) psi.ArgumentList.Add(a);

        using var process = new Process { StartInfo = psi };
        try
        {
            if (!process.Start())
                throw new ToolExecutionException($"failed to start {command.FileName}");
        }
        catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or FileNotFoundException)
        {
            throw new ToolExecutionException($"failed to start {command.FileName}: {ex.Message}");
        }

        process.StandardInput.Close();
        var stdout = process.StandardOutput.ReadToEndAsync(CancellationToken.None);
        var stderr = process.StandardError.ReadToEndAsync(CancellationToken.None);

        var timedOut = false;
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeoutCts.CancelAfter(timeout);
        try
        {
            await process.WaitForExitAsync(timeoutCts.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            timedOut = !cancellationToken.IsCancellationRequested;
            try
            {
                if (!process.HasExited) process.Kill(entireProcessTree: true);
            }
            catch { /* the process may already be gone */ }
            try { await process.WaitForExitAsync(CancellationToken.None).ConfigureAwait(false); } catch { }
        }

        var so = await SafeRead(stdout);
        var se = await SafeRead(stderr);
        var exit = -1;
        try { if (process.HasExited) exit = process.ExitCode; } catch { }
        if (cancellationToken.IsCancellationRequested)
            throw new OperationCanceledException(cancellationToken);
        return new ProcessResult(exit, so, se, timedOut, command.FileName, argList);
    }

    public static ProcessResult Run(ToolCommand command, IEnumerable<string> args, TimeSpan timeout,
        CancellationToken cancellationToken = default) =>
        RunAsync(command, args, timeout, cancellationToken).GetAwaiter().GetResult();

    /// <summary>Binary stdout variant used to pipe a 32x32 grayscale frame from ffmpeg.</summary>
    public static async Task<(int ExitCode, byte[] StdOut, string StdErr)> RunBytesAsync(ToolCommand command,
        IEnumerable<string> args, TimeSpan timeout, CancellationToken cancellationToken = default)
    {
        var argList = command.Compose(args).ToArray();
        var psi = new ProcessStartInfo
        {
            FileName = command.FileName,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            RedirectStandardInput = true,
            CreateNoWindow = true,
            StandardErrorEncoding = new UTF8Encoding(false),
        };
        foreach (var a in argList) psi.ArgumentList.Add(a);
        using var process = new Process { StartInfo = psi };
        if (!process.Start()) return (-1, [], $"failed to start {command.FileName}");
        process.StandardInput.Close();
        using var ms = new MemoryStream();
        var copyTask = process.StandardOutput.BaseStream.CopyToAsync(ms, cancellationToken);
        var errTask = process.StandardError.ReadToEndAsync(CancellationToken.None);
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        cts.CancelAfter(timeout);
        try
        {
            await process.WaitForExitAsync(cts.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            try { if (!process.HasExited) process.Kill(entireProcessTree: true); } catch { }
            try { await process.WaitForExitAsync(CancellationToken.None).ConfigureAwait(false); } catch { }
            if (cancellationToken.IsCancellationRequested) throw;
        }
        await copyTask.ConfigureAwait(false);
        var err = await errTask.ConfigureAwait(false);
        return (process.HasExited ? process.ExitCode : -1, ms.ToArray(), err);
    }

    private static async Task<string> SafeRead(Task<string> task)
    {
        try { return await task.ConfigureAwait(false); }
        catch { return ""; }
    }
}
