using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;
using MediaSlim.Core;

namespace MediaSlim.Worker.Tools;

/// <summary>Runs ffprobe and converts its JSON into the strongly typed VideoProbe used for verification.</summary>
public sealed partial class FfprobeService
{
    private readonly ToolCommand _ffprobe;

    public FfprobeService(ToolCommand ffprobe) => _ffprobe = ffprobe;

    public async Task<VideoProbe> ProbeVideoAsync(string path, CancellationToken ct = default)
    {
        var r = await ProcessRunner.RunAsync(_ffprobe,
            ["-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", "--", path],
            TimeSpan.FromMinutes(2), ct);
        if (r.ExitCode != 0)
            throw new ToolExecutionException($"ffprobe failed: {r.Tail(800).Trim()}");
        string frameJson = "";
        try
        {
            var f = await ProcessRunner.RunAsync(_ffprobe,
                ["-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1", "-show_frames",
                 "-print_format", "json", "--", path], TimeSpan.FromMinutes(2), ct);
            if (f.ExitCode == 0) frameJson = f.StdOut;
        }
        catch { /* HDR side data enrichment is best effort; structural probe already succeeded */ }
        return Parse(r.StdOut, frameJson);
    }

    /// <summary>
    /// Fallback when the container does not expose stream bit_rate: sum video packet sizes and
    /// divide by duration. The result is explicitly marked as an estimate by the quality policy.
    /// </summary>
    public async Task<long?> EstimateVideoBitrateFromPacketsAsync(string path, double durationSeconds, CancellationToken ct = default)
    {
        if (durationSeconds <= 0) return null;
        var r = await ProcessRunner.RunAsync(_ffprobe,
            ["-v", "error", "-select_streams", "v:0", "-show_entries", "packet=size", "-of", "csv=p=0", "--", path],
            TimeSpan.FromMinutes(10), ct);
        if (r.ExitCode != 0) return null;
        long total = 0;
        var any = false;
        foreach (var line in r.StdOut.Split('\n', StringSplitOptions.RemoveEmptyEntries))
        {
            if (long.TryParse(line.Trim().TrimEnd(','), NumberStyles.Integer, CultureInfo.InvariantCulture, out var size) && size >= 0)
            {
                total += size;
                any = true;
            }
        }
        if (!any || total <= 0) return null;
        return (long)Math.Round(total * 8.0 / durationSeconds);
    }

    /// <summary>Used as a fallback for image formats whose headers are not parsed locally (GIF, HEIF...).</summary>
    public async Task<(int Width, int Height)?> ProbeImageDimensionsAsync(string path, CancellationToken ct = default)
    {
        var r = await ProcessRunner.RunAsync(_ffprobe,
            ["-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", "--", path],
            TimeSpan.FromMinutes(1), ct);
        if (r.ExitCode != 0) return null;
        var line = r.StdOut.Split('\n', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault();
        if (string.IsNullOrWhiteSpace(line)) return null;
        var parts = line.Trim().Split(',');
        if (parts.Length >= 2 && int.TryParse(parts[0], out var w) && int.TryParse(parts[1], out var h) && w > 0 && h > 0)
            return (w, h);
        return null;
    }

    public static VideoProbe Parse(string json, string? frameJson = null)
    {
        using var doc = JsonDocument.Parse(json);
        var root = doc.RootElement;
        var format = TryObject(root, "format");
        var streams = TryArray(root, "streams");
        var chapters = TryArray(root, "chapters");

        var videos = new List<VideoStreamInfo>();
        var audios = new List<AudioStreamInfo>();
        var subtitles = new List<SubtitleStreamInfo>();
        int attachments = 0, data = 0;

        foreach (var s in streams.EnumerateArray())
        {
            var codecType = Str(s, "codec_type");
            switch (codecType)
            {
                case "video":
                    if (s.TryGetProperty("disposition", out var disp) && disp.ValueKind == JsonValueKind.Object &&
                        disp.TryGetProperty("attached_pic", out var pic) && pic.ValueKind == JsonValueKind.Number && pic.GetInt32() != 0)
                    {
                        data++;
                        break;
                    }
                    videos.Add(ParseVideo(s));
                    break;
                case "audio":
                    audios.Add(new AudioStreamInfo
                    {
                        Index = Int(s, "index"),
                        CodecName = Str(s, "codec_name"),
                        InfoTag = Str(s, "codec_tag_string"),
                        Channels = Int(s, "channels"),
                        SampleRate = ParseIntSafe(Str(s, "sample_rate")),
                        DurationSeconds = DblNull(s, "duration"),
                        Tags = Tags(s),
                    });
                    break;
                case "subtitle":
                    subtitles.Add(new SubtitleStreamInfo
                    {
                        Index = Int(s, "index"),
                        CodecName = Str(s, "codec_name"),
                        Tags = Tags(s),
                    });
                    break;
                case "attachment":
                    attachments++;
                    break;
                default:
                    data++;
                    break;
            }
        }

        var chapterList = new List<ChapterInfo>();
        foreach (var c in chapters.EnumerateArray())
        {
            var tags = Tags(c);
            chapterList.Add(new ChapterInfo
            {
                StartSeconds = Dbl(c, "start_time"),
                EndSeconds = Dbl(c, "end_time"),
                Title = tags.GetValueOrDefault("title", ""),
            });
        }

        var duration = Dbl(format, "duration");
        if (duration <= 0)
            duration = videos.Select(v => v.DurationSeconds ?? 0).DefaultIfEmpty(0).Max();
        long? totalBitrate = LongNull(format, "bit_rate");

        var probe = new VideoProbe
        {
            FormatName = Str(format, "format_name"),
            SizeBytes = LongNotNull(format, "size"),
            DurationSeconds = duration,
            TotalBitRate = totalBitrate,
            VideoStreams = videos,
            AudioStreams = audios,
            SubtitleStreams = subtitles,
            Chapters = chapterList,
            AttachmentStreamCount = attachments,
            DataStreamCount = data,
            Tags = Tags(format),
        };

        if (!string.IsNullOrWhiteSpace(frameJson) && videos.Count > 0)
        {
            try
            {
                using var fd = JsonDocument.Parse(frameJson);
                if (fd.RootElement.TryGetProperty("frames", out var frames) && frames.ValueKind == JsonValueKind.Array && frames.GetArrayLength() > 0)
                {
                    var frame = frames[0];
                    string mastering = "", cll = "";
                    var dv = videos[0].IsDolbyVision;
                    if (frame.TryGetProperty("side_data_list", out var sides) && sides.ValueKind == JsonValueKind.Array)
                    {
                        foreach (var side in sides.EnumerateArray())
                        {
                            var type = Str(side, "side_data_type");
                            if (type.Contains("Mastering display", StringComparison.OrdinalIgnoreCase))
                                mastering = side.GetRawText();
                            else if (type.Contains("Content light level", StringComparison.OrdinalIgnoreCase) ||
                                     type.Contains("Content Light Level", StringComparison.OrdinalIgnoreCase))
                                cll = side.GetRawText();
                            else if (type.Contains("DOVI", StringComparison.OrdinalIgnoreCase))
                                dv = true;
                        }
                    }
                    probe = probe with
                    {
                        VideoStreams =
                        [
                            videos[0] with
                            {
                                MasteringDisplayMetadata = mastering,
                                ContentLightLevel = cll,
                                HasMasteringDisplayMetadata = mastering.Length > 0 || videos[0].HasMasteringDisplayMetadata,
                                HasContentLightLevel = cll.Length > 0 || videos[0].HasContentLightLevel,
                                IsDolbyVision = dv,
                            },
                            .. videos.Skip(1),
                        ],
                    };
                }
            }
            catch (JsonException) { /* ignore malformed frame JSON */ }
        }
        return probe;
    }

    private static VideoStreamInfo ParseVideo(JsonElement s)
    {
        var tags = Tags(s);
        var rotation = 0;
        bool mastering = false, cll = false, dv = false;
        string masteringRaw = "", cllRaw = "";
        var tag = Str(s, "codec_tag_string").ToLowerInvariant();
        if (tag is "dvh1" or "dvhe" or "dva1" or "dvav") dv = true;
        if (s.TryGetProperty("side_data_list", out var sides) && sides.ValueKind == JsonValueKind.Array)
        {
            foreach (var side in sides.EnumerateArray())
            {
                var type = Str(side, "side_data_type");
                if (side.TryGetProperty("rotation", out var rot) && rot.ValueKind == JsonValueKind.Number)
                    rotation = (int)Math.Round(rot.GetDouble());
                if (type.Contains("Mastering display", StringComparison.OrdinalIgnoreCase))
                {
                    mastering = true;
                    if (masteringRaw.Length == 0) masteringRaw = side.GetRawText();
                }
                if (type.Contains("Content light level", StringComparison.OrdinalIgnoreCase) ||
                    type.Contains("Content Light Level", StringComparison.OrdinalIgnoreCase))
                {
                    cll = true;
                    if (cllRaw.Length == 0) cllRaw = side.GetRawText();
                }
                if (type.Contains("DOVI", StringComparison.OrdinalIgnoreCase)) dv = true;
            }
        }
        if (rotation == 0 && tags.TryGetValue("rotate", out var rotateTag) &&
            int.TryParse(rotateTag, NumberStyles.Integer, CultureInfo.InvariantCulture, out var r))
            rotation = r;

        var pixFmt = Str(s, "pix_fmt");
        var bits = ParseIntSafe(Str(s, "bits_per_raw_sample"));
        if (bits <= 0) bits = GuessBitDepth(pixFmt);

        return new VideoStreamInfo
        {
            Index = Int(s, "index"),
            CodecName = Str(s, "codec_name"),
            CodecTag = Str(s, "codec_tag_string"),
            Profile = Str(s, "profile"),
            Width = Int(s, "width"),
            Height = Int(s, "height"),
            PixelFormat = pixFmt,
            AverageFrameRate = ParseRate(Str(s, "avg_frame_rate")),
            RealFrameRate = ParseRate(Str(s, "r_frame_rate")),
            DurationSeconds = DblNull(s, "duration"),
            BitRate = LongNull(s, "bit_rate"),
            BitDepth = bits,
            Rotation = rotation,
            ColorPrimaries = Str(s, "color_primaries"),
            ColorTransfer = Str(s, "color_transfer"),
            ColorSpace = Str(s, "color_space"),
            ColorRange = Str(s, "color_range"),
            HasMasteringDisplayMetadata = mastering,
            HasContentLightLevel = cll,
            MasteringDisplayMetadata = masteringRaw,
            ContentLightLevel = cllRaw,
            IsDolbyVision = dv,
            Tags = tags,
        };
    }

    private static int GuessBitDepth(string pixFmt)
    {
        var m = BitDepthRegex().Match(pixFmt);
        return m.Success && int.TryParse(m.Groups[1].Value, out var b) ? b : 8;
    }

    [GeneratedRegex("(?:p|le|be)(9|10|12|14|16)")]
    private static partial Regex BitDepthRegex();

    private static double? ParseRate(string rate)
    {
        if (string.IsNullOrWhiteSpace(rate)) return null;
        var parts = rate.Split('/');
        if (parts.Length == 2 && double.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out var n) &&
            double.TryParse(parts[1], NumberStyles.Float, CultureInfo.InvariantCulture, out var d) && d != 0)
        {
            var value = n / d;
            return value > 0 ? value : null;
        }
        return double.TryParse(rate, NumberStyles.Float, CultureInfo.InvariantCulture, out var v) && v > 0 ? v : null;
    }

    public static bool LooksVariableFrameRate(VideoProbe probe)
    {
        var v = probe.PrimaryVideo;
        if (v?.AverageFrameRate is not > 0 || v.RealFrameRate is not > 0) return false;
        return Math.Abs(v.AverageFrameRate.Value - v.RealFrameRate.Value) > Math.Max(0.5, v.AverageFrameRate.Value * 0.01);
    }

    private static Dictionary<string, string> Tags(JsonElement obj)
    {
        var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (obj.ValueKind != JsonValueKind.Object) return d;
        if (!obj.TryGetProperty("tags", out var tags) || tags.ValueKind != JsonValueKind.Object) return d;
        foreach (var p in tags.EnumerateObject())
        {
            d[p.Name] = p.Value.ValueKind switch
            {
                JsonValueKind.String => p.Value.GetString() ?? "",
                JsonValueKind.Number => p.Value.GetRawText(),
                JsonValueKind.True => "true",
                JsonValueKind.False => "false",
                _ => p.Value.GetRawText(),
            };
        }
        return d;
    }

    private static JsonElement TryObject(JsonElement e, string name) =>
        e.ValueKind == JsonValueKind.Object && e.TryGetProperty(name, out var p) ? p : default;

    private static JsonElement TryArray(JsonElement e, string name) =>
        e.ValueKind == JsonValueKind.Object && e.TryGetProperty(name, out var p) && p.ValueKind == JsonValueKind.Array ? p : default;

    private static string Str(JsonElement e, string name)
    {
        if (e.ValueKind != JsonValueKind.Object || !e.TryGetProperty(name, out var p)) return "";
        return p.ValueKind switch
        {
            JsonValueKind.String => p.GetString() ?? "",
            JsonValueKind.Number => p.GetRawText(),
            _ => "",
        };
    }

    private static int Int(JsonElement e, string name)
    {
        if (e.ValueKind != JsonValueKind.Object || !e.TryGetProperty(name, out var p)) return 0;
        if (p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out var i)) return i;
        if (p.ValueKind == JsonValueKind.String && int.TryParse(p.GetString(), out i)) return i;
        return 0;
    }

    private static int ParseIntSafe(string s) => int.TryParse(s, out var v) ? v : 0;

    private static double Dbl(JsonElement e, string name) => DblNull(e, name) ?? 0;

    private static double? DblNull(JsonElement e, string name)
    {
        if (e.ValueKind != JsonValueKind.Object || !e.TryGetProperty(name, out var p)) return null;
        if (p.ValueKind == JsonValueKind.Number && p.TryGetDouble(out var d)) return d;
        if (p.ValueKind == JsonValueKind.String && double.TryParse(p.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out d)) return d;
        return null;
    }

    private static long LongNotNull(JsonElement e, string name) => LongNull(e, name) ?? 0;

    private static long? LongNull(JsonElement e, string name)
    {
        if (e.ValueKind != JsonValueKind.Object || !e.TryGetProperty(name, out var p)) return null;
        if (p.ValueKind == JsonValueKind.Number && p.TryGetInt64(out var l)) return l;
        if (p.ValueKind == JsonValueKind.String && long.TryParse(p.GetString(), out l)) return l;
        return null;
    }
}
