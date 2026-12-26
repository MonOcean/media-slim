using System.Collections.Concurrent;
using MediaSlim.Core;

namespace MediaSlim.Worker.Tools;

/// <summary>
/// Functional preflight self-tests for toolchain capability differences that version
/// numbers cannot detect:
///  * Windows libwebp default builds (WIC) silently extract only ICC, dropping EXIF/XMP
///    even when -metadata all is passed. We round-trip an EXIF+XMP JPEG and require the
///    same metadata hard-gate comparison to succeed.
///  * Some ffmpeg snapshots contain libx265 but have a broken 10-bit HEVC decoder. We
///    encode a tiny HDR10 10-bit sample and decode it with errors treated as fatal.
/// Results are cached per process for the same tool paths.
/// </summary>
public static class ToolSelfTests
{
    private static readonly ConcurrentDictionary<string, IReadOnlyList<string>> Cache = new();

    public static async Task<IReadOnlyList<string>> RunAsync(Toolchain tools, MediaMode mode)
    {
        var key = string.Join("|",
            mode,
            tools.Ffmpeg?.FileName, string.Join(" ", tools.Ffmpeg?.PrefixArgs ?? []),
            tools.Ffprobe?.FileName, tools.Cwebp?.FileName,
            tools.Exiftool?.FileName, string.Join(" ", tools.Exiftool?.PrefixArgs ?? []));
        if (Cache.TryGetValue(key, out var cached)) return cached;

        var failures = new List<string>();
        if (mode == MediaMode.Image)
            await CheckCwebpMetadataAsync(tools, failures).ConfigureAwait(false);
        else
            await CheckFfmpegHdrDecodeAsync(tools, failures).ConfigureAwait(false);
        // Only cache success: a transient temp/SMB/AV problem should be retryable in the same
        // worker process instead of sticking a failed preflight forever.
        if (failures.Count == 0) Cache[key] = failures;
        return failures;
    }

    private static string? TryCreateWorkDir(out string error)
    {
        var candidateDirs = new List<string>();
        try { candidateDirs.Add(Path.Combine(Path.GetTempPath(), "mediaslim-toolcheck-" + Guid.NewGuid().ToString("N"))); }
        catch { /* GetTempPath may fail in an unusual environment; other candidates still try */ }
        var envDataDir = Environment.GetEnvironmentVariable("MEDIASLIM_DATA_DIR");
        if (!string.IsNullOrWhiteSpace(envDataDir))
            candidateDirs.Add(Path.Combine(envDataDir, "selftest", Guid.NewGuid().ToString("N")));
        var localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (!string.IsNullOrWhiteSpace(localAppData))
            candidateDirs.Add(Path.Combine(localAppData, "MediaSlim", "selftest", Guid.NewGuid().ToString("N")));
        var tried = new List<string>();
        foreach (var dir in candidateDirs)
        {
            try
            {
                Directory.CreateDirectory(dir);
                error = "";
                return dir;
            }
            catch (Exception ex)
            {
                tried.Add($"{dir}（{ex.GetType().Name}: {ex.Message}）");
            }
        }
        error = "工具能力自检无法创建临时目录（这不是源目录写权限问题）：" + string.Join("；", tried) +
                "。请检查系统 TEMP / %LOCALAPPDATA% 是否可写，或设置 MEDIASLIM_DATA_DIR 指向可写目录后重试。";
        return null;
    }

    private static async Task CheckCwebpMetadataAsync(Toolchain tools, List<string> failures)
    {
        if (tools.Ffmpeg is null || tools.Cwebp is null || tools.Exiftool is null) return;
        string? dir = null;
        try
        {
            dir = TryCreateWorkDir(out var dirError);
            if (dir is null) { failures.Add(dirError); return; }
            var source = Path.Combine(dir, "source.jpg");
            var output = Path.Combine(dir, "output.webp");
            var generated = await ProcessRunner.RunAsync(tools.Ffmpeg,
                ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=1",
                 "-frames:v", "1", "-q:v", "2", source], TimeSpan.FromSeconds(60)).ConfigureAwait(false);
            if (generated.ExitCode != 0 || !File.Exists(source))
            {
                failures.Add("cwebp 元数据自检失败：无法生成测试 JPEG（ffmpeg: " + generated.Tail(300).Trim() + "）");
                return;
            }
            var tagged = await ProcessRunner.RunAsync(tools.Exiftool,
                ["-overwrite_original", "-Make=MediaSlimSelfTest", "-Model=Probe",
                 "-XMP:Creator=MediaSlimSelfTest", "-Description=selftest", source], TimeSpan.FromSeconds(60))
                .ConfigureAwait(false);
            if (tagged.ExitCode != 0)
            {
                failures.Add("cwebp 元数据自检失败：ExifTool 无法写入测试元数据（" + tagged.Tail(300).Trim() + "）");
                return;
            }
            var encoded = await ProcessRunner.RunAsync(tools.Cwebp,
                ["-quiet", "-q", "80", "-m", "4", "-metadata", "all", source, "-o", output], TimeSpan.FromSeconds(120))
                .ConfigureAwait(false);
            if (encoded.ExitCode != 0 || !File.Exists(output))
            {
                failures.Add("cwebp 自检编码失败（" + encoded.Tail(300).Trim() + "）");
                return;
            }
            var exif = new ExifToolService(tools.Exiftool);
            var sourceJson = await exif.ReadImageMetadataJsonAsync(source).ConfigureAwait(false);
            var outputJson = await exif.ReadImageMetadataJsonAsync(output).ConfigureAwait(false);
            var comparison = ImageMetadataComparer.Compare(sourceJson, outputJson);
            if (!comparison.Passed || encoded.StdErr.Contains("only ICC profile extraction", StringComparison.OrdinalIgnoreCase))
            {
                failures.Add(
                    "cwebp 不能保留 EXIF/XMP（检测到 Windows WIC 构建或元数据被丢弃）。请改用官方 " +
                    "libwebp-1.6.0-windows-x64-no-wic 构建；缺失字段: " +
                    string.Join(", ", comparison.MissingFields.Take(8)) +
                    (comparison.ChangedFields.Count > 0 ? "；被改写: " + string.Join(", ", comparison.ChangedFields.Take(5)) : ""));
            }
        }
        catch (Exception ex)
        {
            failures.Add($"cwebp 元数据自检异常（临时目录 {dir}，这不是源目录权限问题）：{ex.Message}");
        }
        finally
        {
            if (dir is not null) { try { Directory.Delete(dir, recursive: true); } catch { } }
        }
    }

    private static async Task CheckFfmpegHdrDecodeAsync(Toolchain tools, List<string> failures)
    {
        if (tools.Ffmpeg is null) return;
        string? dir = null;
        try
        {
            dir = TryCreateWorkDir(out var dirError);
            if (dir is null) { failures.Add(dirError); return; }
            var sample = Path.Combine(dir, "hdr10_10bit.mp4");
            var generated = await ProcessRunner.RunAsync(tools.Ffmpeg,
                ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10",
                 "-t", "0.4", "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                 "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                 "-x265-params", "hdr10=1:repeat-headers=1:log-level=error", sample],
                TimeSpan.FromSeconds(120)).ConfigureAwait(false);
            if (generated.ExitCode != 0 || !File.Exists(sample))
            {
                failures.Add("ffmpeg HDR10 10-bit HEVC 编码自检失败（请使用已验证的发行版，例如 Gyan 9.1 essentials_build）：" +
                             generated.Tail(400).Trim());
                return;
            }
            var decoded = await ProcessRunner.RunAsync(tools.Ffmpeg,
                ["-v", "error", "-xerror", "-nostdin", "-i", sample, "-map", "0:v:0", "-f", "null", "-"],
                TimeSpan.FromSeconds(120)).ConfigureAwait(false);
            if (decoded.ExitCode != 0 || !string.IsNullOrWhiteSpace(decoded.StdErr))
            {
                failures.Add("ffmpeg 10-bit HEVC 解码自检失败：该构建虽有 libx265，但解码器异常；请更换已验证的 ffmpeg 发行版（Gyan 9.1 essentials_build）：" +
                             decoded.Tail(400).Trim());
            }
        }
        catch (Exception ex)
        {
            failures.Add($"ffmpeg HDR10 解码自检异常（临时目录 {dir}，这不是源目录权限问题）：{ex.Message}");
        }
        finally
        {
            if (dir is not null) { try { Directory.Delete(dir, recursive: true); } catch { } }
        }
    }
}
