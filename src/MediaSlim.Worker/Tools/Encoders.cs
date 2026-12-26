using System.Globalization;
using System.Text;
using MediaSlim.Core;

namespace MediaSlim.Worker.Tools;

public static class ImageEncoder
{
    /// <summary>cwebp never strips metadata: -metadata all carries EXIF, XMP and ICC.</summary>
    public static IReadOnlyList<string> BuildArgs(string sourcePath, string tempPath, int quality, int method) =>
    [
        "-quiet", "-q", quality.ToString(CultureInfo.InvariantCulture), "-m", method.ToString(CultureInfo.InvariantCulture),
        "-metadata", "all", "-mt", sourcePath, "-o", tempPath,
    ];
}

public sealed record VideoEncodePlan(string Encoder, string Preset, string PixelFormat, IReadOnlyList<string> Args);

public static class VideoEncoder
{
    public const string SoftwareEncoder = "libx265";

    /// <summary>
    /// Builds the libx265 argument list. Hardware encoders are used only when an equivalent
    /// constant-quality calibration exists; this MVP ships no such calibration, so the
    /// calibrated software path is chosen (which the plan explicitly allows as a fallback).
    /// </summary>
    public static VideoEncodePlan Build(string sourcePath, string tempPath, VideoProbe probe,
        int effectiveCrf, string x265Preset)
    {
        var v = probe.PrimaryVideo ?? throw new ArgumentException("video probe has no video stream", nameof(probe));
        var hdr = v.IsHdr;
        var pixelFormat = hdr ? "yuv420p10le" : "yuv420p";
        var args = new List<string>
        {
            "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-noautorotate", "-i", sourcePath,
            "-map", "0", "-map_metadata", "0", "-map_chapters", "0",
            "-c:v", SoftwareEncoder, "-preset", x265Preset,
            "-crf", effectiveCrf.ToString(CultureInfo.InvariantCulture),
            "-pix_fmt", pixelFormat,
            "-tag:v", "hvc1", "-movflags", "+faststart",
            "-c:a", "copy", "-c:s", "copy",
            "-max_muxing_queue_size", "4096",
            "-fps_mode", "passthrough",
        };
        if (!string.IsNullOrWhiteSpace(v.ColorPrimaries) && v.ColorPrimaries != "unknown")
            args.AddRange(["-color_primaries", v.ColorPrimaries]);
        if (!string.IsNullOrWhiteSpace(v.ColorTransfer) && v.ColorTransfer != "unknown")
            args.AddRange(["-color_trc", v.ColorTransfer]);
        if (!string.IsNullOrWhiteSpace(v.ColorSpace) && v.ColorSpace != "unknown")
            args.AddRange(["-colorspace", v.ColorSpace]);
        if (!string.IsNullOrWhiteSpace(v.ColorRange) && v.ColorRange != "unknown")
            args.AddRange(["-color_range", v.ColorRange]);
        if (hdr)
        {
            args.AddRange(["-x265-params", "hdr10=1:repeat-headers=1:log-level=error"]);
        }
        else
        {
            args.AddRange(["-x265-params", "log-level=error"]);
        }
        // The temporary output is named .mediaslim.<uuid>.tmp, so the muxer must be explicit.
        args.AddRange(["-f", "mp4"]);
        args.Add(tempPath);
        return new VideoEncodePlan(SoftwareEncoder, x265Preset, pixelFormat, args);
    }
}

public static class DecodeVerifier
{
    /// <summary>Full decode of the temporary output with errors treated as fatal.</summary>
    public static async Task<(bool Ok, string Error)> VerifyAsync(ToolCommand ffmpeg, string path, CancellationToken ct = default)
    {
        var r = await ProcessRunner.RunAsync(ffmpeg,
            ["-hide_banner", "-loglevel", "error", "-xerror", "-nostdin", "-i", path, "-f", "null", "-"],
            TimeSpan.FromMinutes(30), ct);
        return r.ExitCode == 0 && !r.TimedOut && string.IsNullOrWhiteSpace(r.StdErr)
            ? (true, "")
            : (false, r.TimedOut ? "decode check timed out" : Truncate(r.StdErr.Trim(), 600));
    }

    private static string Truncate(string s, int max) => s.Length <= max ? s : s[..max];
}

public static class Mp4Inspector
{
    /// <summary>Returns true when the moov atom appears before mdat (faststart).</summary>
    public static bool IsFastStart(string path)
    {
        try
        {
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            long pos = 0;
            long moov = -1, mdat = -1;
            var header = new byte[16];
            while (pos + 8 <= fs.Length)
            {
                fs.Position = pos;
                ReadFully(fs, header, 8);
                var size = (long)((header[0] << 24) | (header[1] << 16) | (header[2] << 8) | header[3]);
                var type = Encoding.ASCII.GetString(header, 4, 4);
                var headerSize = 8;
                if (size == 1)
                {
                    ReadFully(fs, header, 8);
                    size = ((long)header[0] << 56) | ((long)header[1] << 48) | ((long)header[2] << 40) | ((long)header[3] << 32) |
                           ((long)header[4] << 24) | ((long)header[5] << 16) | ((long)header[6] << 8) | header[7];
                    headerSize = 16;
                }
                else if (size == 0) size = fs.Length - pos;
                if (size < headerSize) return false;
                if (type == "moov" && moov < 0) moov = pos;
                if (type == "mdat" && mdat < 0) mdat = pos;
                if (moov >= 0 && mdat >= 0) break;
                pos += size;
            }
            return moov >= 0 && mdat >= 0 && moov < mdat;
        }
        catch
        {
            return false;
        }
    }

    private static void ReadFully(Stream s, byte[] buffer, int count)
    {
        var read = 0;
        while (read < count)
        {
            var n = s.Read(buffer, read, count - read);
            if (n == 0) throw new EndOfStreamException();
            read += n;
        }
    }
}
