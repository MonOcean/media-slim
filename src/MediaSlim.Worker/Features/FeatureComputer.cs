using System.Globalization;
using System.Text.RegularExpressions;
using MediaSlim.Core;
using MediaSlim.Worker.Tools;

namespace MediaSlim.Worker.Features;

/// <summary>Computes MD5-independent perceptual features by piping small grayscale frames through ffmpeg.</summary>
public sealed partial class FeatureComputer
{
    private readonly ToolCommand _ffmpeg;
    private readonly FfprobeService? _ffprobe;

    public FeatureComputer(Toolchain tools)
    {
        _ffmpeg = tools.Ffmpeg ?? throw new InvalidOperationException("ffmpeg is required for feature extraction");
        _ffprobe = tools.Ffprobe is null ? null : new FfprobeService(tools.Ffprobe);
    }

    [GeneratedRegex(@"pts_time:(?<t>[0-9.]+)[^\r\n]*\r?\n[^\r\n]*lavfi\.scene_score=(?<s>[0-9.]+)", RegexOptions.CultureInvariant)]
    private static partial Regex ScenePairRegex();

    public async Task<ImageFeatureComputation> ComputeImageAsync(string path, CancellationToken ct = default)
    {
        var gray = await TryExtractImageGrayAsync(path, ct).ConfigureAwait(false);
        if (gray is null) throw new InvalidOperationException("ffmpeg could not decode an image frame");
        int width, height;
        if (ImageHeaderReader.TryReadHeader(path, out var header) && header.Width > 0 && header.Height > 0)
        {
            width = header.Width;
            height = header.Height;
        }
        else if (_ffprobe is not null && await _ffprobe.ProbeImageDimensionsAsync(path, ct).ConfigureAwait(false) is { } dims)
        {
            width = dims.Width;
            height = dims.Height;
        }
        else throw new InvalidOperationException("could not read image dimensions");

        return new ImageFeatureComputation(
            PerceptualHash.Compute(gray), width, height, PerceptualHash.IsLowInformation(gray));
    }

    public async Task<VideoFeatureComputation> ComputeVideoAsync(string path, VideoProbe probe, CancellationToken ct = default)
    {
        var v = probe.PrimaryVideo ?? throw new InvalidOperationException("video has no video stream");
        var (width, height) = QualityPolicy.DisplayDimensions(v.Width, v.Height, v.Rotation);
        var duration = Math.Max(0, probe.DurationSeconds);
        if (duration <= 0) throw new InvalidOperationException("video duration is unknown");

        var sceneTimes = await DetectSceneTimesAsync(path, ct).ConfigureAwait(false);
        var times = new List<(double Time, double Score)>();
        if (sceneTimes.Count >= 3)
        {
            times.AddRange(sceneTimes.OrderBy(t => t.Time).Take(5));
        }
        else
        {
            // Scene detection was insufficient: fall back to uniform sampling.
            foreach (var fraction in new[] { 0.1, 0.3, 0.5, 0.7, 0.9 })
            {
                var t = Math.Round(duration * fraction, 3);
                if (t >= 0 && t < duration - 0.01) times.Add((t, 0));
            }
            if (times.Count == 0) times.Add((Math.Max(0, duration / 2), 0));
        }

        var keyframes = new List<KeyframeComputation>();
        foreach (var (time, score) in times)
        {
            ct.ThrowIfCancellationRequested();
            var gray = await TryExtractVideoFrameGrayAsync(path, time, ct).ConfigureAwait(false);
            if (gray is null || PerceptualHash.IsLowInformation(gray)) continue;
            var hash = PerceptualHash.Compute(gray);
            keyframes.Add(new KeyframeComputation(keyframes.Count, (long)Math.Round(time * 1000),
                hash, score, false));
            if (keyframes.Count >= 5) break;
        }
        if (keyframes.Count == 0)
            throw new InvalidOperationException("no informative representative frames could be extracted");

        return new VideoFeatureComputation((long)Math.Round(duration * 1000), width, height, keyframes);
    }

    private async Task<byte[]?> TryExtractImageGrayAsync(string path, CancellationToken ct)
    {
        var (exit, bytes, err) = await ProcessRunner.RunBytesAsync(_ffmpeg,
            ["-v", "error", "-nostdin", "-i", path, "-frames:v", "1", "-vf", "scale=32:32:flags=area,format=gray",
             "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            TimeSpan.FromMinutes(2), ct).ConfigureAwait(false);
        return exit == 0 && bytes.Length == PerceptualHash.Size * PerceptualHash.Size ? bytes
            : throw new InvalidOperationException("ffmpeg image frame extraction failed: " + err.Trim());
    }

    private async Task<byte[]?> TryExtractVideoFrameGrayAsync(string path, double timeSeconds, CancellationToken ct)
    {
        var time = timeSeconds.ToString("0.###", CultureInfo.InvariantCulture);
        var (exit, bytes, _) = await ProcessRunner.RunBytesAsync(_ffmpeg,
            ["-v", "error", "-nostdin", "-ss", time, "-i", path, "-frames:v", "1", "-vf",
             "scale=32:32:flags=area,format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            TimeSpan.FromMinutes(2), ct).ConfigureAwait(false);
        return exit == 0 && bytes.Length == PerceptualHash.Size * PerceptualHash.Size ? bytes : null;
    }

    private async Task<List<(double Time, double Score)>> DetectSceneTimesAsync(string path, CancellationToken ct)
    {
        var result = new List<(double Time, double Score)>();
        try
        {
            var r = await ProcessRunner.RunAsync(_ffmpeg,
                ["-hide_banner", "-nostdin", "-loglevel", "info", "-i", path, "-vf",
                 "select='gt(scene,0.3)',metadata=mode=print:key=lavfi.scene_score", "-an", "-f", "null", "-"],
                TimeSpan.FromMinutes(15), ct).ConfigureAwait(false);
            if (r.ExitCode != 0) return result;
            foreach (Match m in ScenePairRegex().Matches(r.StdErr))
            {
                if (double.TryParse(m.Groups["t"].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out var t) &&
                    double.TryParse(m.Groups["s"].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out var s))
                    result.Add((t, s));
            }
            return result.GroupBy(x => Math.Round(x.Time, 3)).Select(g => g.First()).ToList();
        }
        catch (OperationCanceledException) { throw; }
        catch { return result; }
    }
}
