using System.Runtime.InteropServices;
using MediaSlim.Core;

namespace MediaSlim.Worker.Tools;

public sealed class Toolchain
{
    public ToolCommand? Ffmpeg { get; init; }
    public ToolCommand? Ffprobe { get; init; }
    public ToolCommand? Cwebp { get; init; }
    public ToolCommand? Exiftool { get; init; }
    public string? ExiftoolVersion { get; init; }

    public bool IsComplete => Ffmpeg is not null && Ffprobe is not null && Cwebp is not null && Exiftool is not null;

    public static Toolchain Discover(string? toolDir = null, string? extraDir = null)
    {
        toolDir ??= Environment.GetEnvironmentVariable("MEDIASLIM_TOOL_DIR");
        var ffmpegPath = ResolveExecutable("ffmpeg", "MEDIASLIM_FFMPEG", toolDir, extraDir);
        var ffprobePath = ResolveExecutable("ffprobe", "MEDIASLIM_FFPROBE", toolDir, extraDir);
        var cwebpPath = ResolveExecutable("cwebp", "MEDIASLIM_CWEBP", toolDir, extraDir);
        var exifPath = ResolveExecutable("exiftool", "MEDIASLIM_EXIFTOOL", toolDir, extraDir);

        ToolCommand? exiftool = null;
        if (exifPath is not null)
        {
            if (exifPath.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ||
                !Path.GetFileNameWithoutExtension(exifPath).Equals("exiftool", StringComparison.OrdinalIgnoreCase) ||
                RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            {
                exiftool = new ToolCommand(exifPath);
            }
            else
            {
                // Unix distribution is a Perl script; run it through the system Perl.
                var perl = Environment.GetEnvironmentVariable("MEDIASLIM_PERL") ?? ResolveExecutable("perl", null, toolDir, extraDir);
                if (perl is not null)
                    exiftool = new ToolCommand(perl, [exifPath]);
            }
        }

        return new Toolchain
        {
            Ffmpeg = ffmpegPath is null ? null : new ToolCommand(ffmpegPath),
            Ffprobe = ffprobePath is null ? null : new ToolCommand(ffprobePath),
            Cwebp = cwebpPath is null ? null : new ToolCommand(cwebpPath),
            Exiftool = exiftool,
        };
    }

    public static string? ResolveExecutable(string name, string? envVar, string? toolDir, string? extraDir)
    {
        if (envVar is not null)
        {
            var direct = Environment.GetEnvironmentVariable(envVar);
            if (!string.IsNullOrWhiteSpace(direct) && File.Exists(direct)) return Path.GetFullPath(direct);
        }

        foreach (var dir in new[] { toolDir, extraDir, Path.Combine(AppContext.BaseDirectory, "tools"), AppContext.BaseDirectory })
        {
            if (string.IsNullOrWhiteSpace(dir)) continue;
            var candidate = Path.Combine(dir, RuntimeInformation.IsOSPlatform(OSPlatform.Windows) ? name + ".exe" : name);
            if (File.Exists(candidate)) return Path.GetFullPath(candidate);
        }

        var pathVar = Environment.GetEnvironmentVariable("PATH") ?? "";
        var exts = RuntimeInformation.IsOSPlatform(OSPlatform.Windows) ? new[] { ".exe", ".cmd", ".bat", "" } : new[] { "" };
        foreach (var dir in pathVar.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries))
        {
            foreach (var ext in exts)
            {
                try
                {
                    var candidate = Path.Combine(dir, name + ext);
                    if (File.Exists(candidate)) return Path.GetFullPath(candidate);
                }
                catch (ArgumentException) { }
            }
        }
        return null;
    }

    /// <summary>Returns human-readable missing requirements. Empty list = ready.</summary>
    public async Task<IReadOnlyList<string>> ValidateAsync(MediaMode mode)
    {
        var missing = new List<string>();
        if (Ffmpeg is null) missing.Add("缺少 ffmpeg");
        if (Ffprobe is null) missing.Add("缺少 ffprobe");
        if (Cwebp is null) missing.Add("缺少 cwebp");
        if (Exiftool is null) missing.Add("缺少 ExifTool（需要 Perl 或 exiftool.exe）");
        if (mode == MediaMode.Video && Ffmpeg is not null)
        {
            try
            {
                var encoders = await ProcessRunner.RunAsync(Ffmpeg, ["-hide_banner", "-encoders"], TimeSpan.FromSeconds(30));
                if (encoders.ExitCode != 0 || !encoders.StdOut.Contains("libx265", StringComparison.Ordinal))
                    missing.Add("ffmpeg 未包含 libx265 编码器");
            }
            catch (Exception ex)
            {
                missing.Add($"无法运行 ffmpeg: {ex.Message}");
            }
        }
        // Version/feature-list checks are not enough: run tiny real capability probes.
        if (missing.Count == 0)
            missing.AddRange(await ToolSelfTests.RunAsync(this, mode).ConfigureAwait(false));
        return missing;
    }

    public async Task<Dictionary<string, string>> DescribeVersionsAsync()
    {
        var result = new Dictionary<string, string>();
        async Task<string> FirstLine(ToolCommand? command, IReadOnlyList<string> args)
        {
            if (command is null) return "";
            try
            {
                var r = await ProcessRunner.RunAsync(command, args, TimeSpan.FromSeconds(20));
                var text = (r.StdOut + "\n" + r.StdErr).Trim();
                return text.Split('\n').FirstOrDefault()?.Trim() ?? "";
            }
            catch { return ""; }
        }
        result["ffmpeg"] = await FirstLine(Ffmpeg, ["-version"]);
        result["ffprobe"] = await FirstLine(Ffprobe, ["-version"]);
        result["cwebp"] = await FirstLine(Cwebp, ["-version"]);
        result["exiftool"] = await FirstLine(Exiftool, ["-ver"]);
        return result;
    }
}
