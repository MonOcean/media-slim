using System.Globalization;
using MediaSlim.Core;
using MediaSlim.Data;
using MediaSlim.Worker;
using MediaSlim.Worker.Jobs;
using MediaSlim.Worker.Tools;
using Xunit;

namespace MediaSlim.Tests;

[CollectionDefinition("integration", DisableParallelization = true)]
public sealed class IntegrationCollection { }

public sealed class TempArea : IDisposable
{
    public string Root { get; }
    public string MediaRoot { get; }
    public string DataRoot { get; }
    public AppPaths Paths { get; }
    public JobStore Store { get; }
    public Toolchain Tools { get; }
    public JobRunner Runner { get; }

    public TempArea()
    {
        Root = Path.Combine(Path.GetTempPath(), "mediaslim-tests", Guid.NewGuid().ToString("N"));
        MediaRoot = Path.Combine(Root, "media");
        DataRoot = Path.Combine(Root, "data");
        Directory.CreateDirectory(MediaRoot);
        Directory.CreateDirectory(DataRoot);
        Paths = AppPaths.Resolve(DataRoot);
        Store = new JobStore(Paths.JobsDbPath);
        Tools = Toolchain.Discover()!;
        Runner = new JobRunner(Paths, Store, Tools);
    }

    public void Dispose()
    {
        try { Store.Dispose(); } catch { }
        try { Directory.Delete(Root, recursive: true); } catch { }
    }
}

public static class TestSupport
{
    public static bool ToolsReady(out Toolchain tools)
    {
        tools = Toolchain.Discover();
        return tools.Ffmpeg is not null && tools.Ffprobe is not null && tools.Cwebp is not null && tools.Exiftool is not null;
    }

    public static QualityPresetSnapshot ImagePreset(bool adaptive = true, int baseline = 82, bool extract = true) => new()
    {
        Mode = MediaMode.Image, PresetName = baseline == 82 ? "recommended" : "custom", Baseline = baseline,
        Adaptive = adaptive, ExtractSourceFeatures = extract, ImageMethod = 4,
    };

    public static QualityPresetSnapshot VideoPreset(bool adaptive = true, int baseline = 24, bool extract = false) => new()
    {
        Mode = MediaMode.Video, PresetName = baseline == 24 ? "recommended" : "custom", Baseline = baseline,
        Adaptive = adaptive, ExtractSourceFeatures = extract, VideoPreset = "medium",
    };

    public static async Task<string> MakeJpegAsync(Toolchain tools, string path, int width = 1600, int height = 1200,
        bool withMetadata = true, int quality = 2)
    {
        var r = await ProcessRunner.RunAsync(tools.Ffmpeg!,
            ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", $"testsrc2=size={width}x{height}:rate=1",
             "-frames:v", "1", "-q:v", quality.ToString(CultureInfo.InvariantCulture), path], TimeSpan.FromMinutes(2));
        Assert.True(r.ExitCode == 0, r.DescribeFailure());
        if (withMetadata)
        {
            var e = await ProcessRunner.RunAsync(tools.Exiftool!,
                ["-overwrite_original", "-Make=TestCam", "-Model=Model X", "-LensModel=TestLens",
                 "-DateTimeOriginal=2024:01:02 03:04:05", "-GPSLatitude=31.2304", "-GPSLatitudeRef=N",
                 "-GPSLongitude=121.4737", "-GPSLongitudeRef=E", "-XMP:Creator=tester", "-XMP:Rating=4",
                 "-Description=hello", "-Comment=", path], TimeSpan.FromMinutes(1));
            Assert.True(e.ExitCode == 0, e.DescribeFailure());
        }
        return path;
    }

    public static async Task<string> MakeJpegBytesAsync(Toolchain tools, string path, int width, int height, int quality)
    {
        var r = await ProcessRunner.RunAsync(tools.Ffmpeg!,
            ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", $"testsrc2=size={width}x{height}:rate=1",
             "-frames:v", "1", "-q:v", quality.ToString(CultureInfo.InvariantCulture), path], TimeSpan.FromMinutes(2));
        Assert.True(r.ExitCode == 0, r.DescribeFailure());
        return path;
    }

    public static async Task<string> MakeVideoAsync(Toolchain tools, string path, int width = 1920, int height = 1080,
        double seconds = 2, bool rotate = false)
    {
        var args = new List<string>
        {
            "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", $"testsrc2=size={width}x{height}:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", seconds.ToString(CultureInfo.InvariantCulture),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-metadata", "title=Video Title",
            "-metadata", "creation_time=2024-01-02T03:04:05Z",
            "-metadata", "location=+31.2304+121.4737/",
            "-movflags", "+faststart", path,
        };
        var r = await ProcessRunner.RunAsync(tools.Ffmpeg!, args, TimeSpan.FromMinutes(5));
        Assert.True(r.ExitCode == 0, r.DescribeFailure());
        if (rotate)
        {
            var rotated = path + ".rot.mp4";
            var rr = await ProcessRunner.RunAsync(tools.Ffmpeg!,
                ["-hide_banner", "-loglevel", "error", "-y", "-display_rotation", "90", "-i", path,
                 "-map_metadata", "0", "-c", "copy", "-metadata", "creation_time=2024-01-02T03:04:05Z", rotated],
                TimeSpan.FromMinutes(2));
            Assert.True(rr.ExitCode == 0, rr.DescribeFailure());
            File.Move(rotated, path, overwrite: true);
        }
        return path;
    }

    /// <summary>Produces a tiny synthetic HDR10 HEVC source. Returns false when this ffmpeg lacks 10-bit x265.</summary>
    public static async Task<bool> TryMakeHdrAsync(Toolchain tools, string path)
    {
        var r = await ProcessRunner.RunAsync(tools.Ffmpeg!,
            ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
             "-t", "1", "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
             "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
             "-x265-params", "hdr10=1:repeat-headers=1:master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:log-level=error",
             path], TimeSpan.FromMinutes(3));
        return r.ExitCode == 0 && File.Exists(path) && new FileInfo(path).Length > 0;
    }

    public static string NewTempRoot(string tag)
    {
        var root = Path.Combine(Path.GetTempPath(), "mediaslim-tests", tag + "-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        return root;
    }
}
