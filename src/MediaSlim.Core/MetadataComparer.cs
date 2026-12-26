using System.Globalization;
using System.Text.Json;

namespace MediaSlim.Core;

/// <summary>
/// Compares ExifTool JSON (exiftool -j -G1 -a -n) source vs. output for images.
/// Rules follow section 4.3: a source field that is non-empty in a required metadata
/// block must exist with an equal value in the output. Technical container fields and
/// derived Composite fields are not metadata that has to survive a transcode.
/// </summary>
public static class ImageMetadataComparer
{
    private static readonly HashSet<string> RequiredGroups = new(StringComparer.OrdinalIgnoreCase)
    {
        "IFD0", "IFD1", "ExifIFD", "GPS", "InteropIFD", "MakerNotes",
        "ICC_Profile", "IPTC", "Photoshop",
    };

    private static readonly HashSet<string> OptionalTechnicalFileTags = new(StringComparer.OrdinalIgnoreCase)
    {
        "File:FileType", "File:FileTypeExtension", "File:MIMEType", "File:ExifByteOrder",
        "File:ImageWidth", "File:ImageHeight", "File:EncodingProcess", "File:BitsPerSample",
        "File:ColorComponents", "File:YCbCrSubSampling",
    };

    public static Dictionary<string, JsonElement> Parse(string? json)
    {
        var result = new Dictionary<string, JsonElement>(StringComparer.Ordinal);
        if (string.IsNullOrWhiteSpace(json)) return result;
        using var doc = JsonDocument.Parse(json);
        var root = doc.RootElement;
        JsonElement obj;
        if (root.ValueKind == JsonValueKind.Array)
        {
            if (root.GetArrayLength() == 0) return result;
            obj = root[0];
        }
        else obj = root;
        if (obj.ValueKind != JsonValueKind.Object) return result;
        foreach (var p in obj.EnumerateObject())
            result[p.Name] = p.Value.Clone();
        return result;
    }

    public static string GroupOf(string key)
    {
        var idx = key.IndexOf(':');
        return idx < 0 ? "" : key[..idx];
    }

    public static bool IsRequiredField(string key)
    {
        var group = GroupOf(key);
        if (group.Length == 0) return false;
        if (RequiredGroups.Contains(group)) return true;
        return group.StartsWith("XMP", StringComparison.OrdinalIgnoreCase);
    }

    public static bool IsNonEmpty(JsonElement value) => value.ValueKind switch
    {
        JsonValueKind.Undefined or JsonValueKind.Null => false,
        JsonValueKind.String => !string.IsNullOrWhiteSpace(value.GetString()),
        JsonValueKind.Array => value.GetArrayLength() > 0,
        JsonValueKind.Object => value.EnumerateObject().Any(),
        _ => true,
    };

    public static IReadOnlyList<string> RequiredFieldKeys(string sourceJson)
    {
        var src = Parse(sourceJson);
        return src.Where(kv => IsRequiredField(kv.Key) && IsNonEmpty(kv.Value))
            .Select(kv => kv.Key).OrderBy(k => k, StringComparer.Ordinal).ToList();
    }

    public static MetadataComparisonResult Compare(string sourceJson, string outputJson)
    {
        var src = Parse(sourceJson);
        var dst = Parse(outputJson);
        var missing = new List<string>();
        var changed = new List<string>();
        foreach (var (key, value) in src)
        {
            if (!IsRequiredField(key) || !IsNonEmpty(value)) continue;
            if (!dst.TryGetValue(key, out var outValue) || !IsNonEmpty(outValue))
            {
                missing.Add(key);
                continue;
            }
            if (!ValuesEqual(value, outValue)) changed.Add(key);
        }
        missing.Sort(StringComparer.Ordinal);
        changed.Sort(StringComparer.Ordinal);
        return new MetadataComparisonResult(missing.Count == 0 && changed.Count == 0, missing, changed);
    }

    /// <summary>
    /// Known WebP container limitation: it can carry EXIF, XMP and ICC only. IIM IPTC,
    /// Photoshop IRB and a JPEG COM comment cannot be preserved, so those sources can be
    /// classified SKIPPED (METADATA_UNSUPPORTED) before spending an encode.
    /// </summary>
    public static IReadOnlyList<string> FindFieldsUnsupportedByWebp(string sourceJson)
    {
        var src = Parse(sourceJson);
        var result = new List<string>();
        foreach (var (key, value) in src)
        {
            if (!IsNonEmpty(value)) continue;
            var group = GroupOf(key);
            if (group.Equals("IPTC", StringComparison.OrdinalIgnoreCase) ||
                group.Equals("Photoshop", StringComparison.OrdinalIgnoreCase) ||
                (group.Equals("File", StringComparison.OrdinalIgnoreCase) &&
                 key.Equals("File:Comment", StringComparison.OrdinalIgnoreCase)))
            {
                result.Add(key);
            }
        }
        result.Sort(StringComparer.Ordinal);
        return result;
    }

    public static bool ValuesEqual(JsonElement a, JsonElement b)
    {
        if (a.ValueKind != b.ValueKind)
        {
            // 1 vs 1.0 are numerically equal when both are numbers (ValueKind is the same).
            return false;
        }
        switch (a.ValueKind)
        {
            case JsonValueKind.Number:
                if (a.TryGetDecimal(out var da) && b.TryGetDecimal(out var db)) return da == db;
                return Math.Abs(a.GetDouble() - b.GetDouble()) <= 1e-12 * Math.Max(1, Math.Abs(a.GetDouble()));
            case JsonValueKind.String:
                return string.Equals(a.GetString(), b.GetString(), StringComparison.Ordinal);
            case JsonValueKind.True:
            case JsonValueKind.False:
            case JsonValueKind.Null:
            case JsonValueKind.Undefined:
                return true;
            case JsonValueKind.Array:
                if (a.GetArrayLength() != b.GetArrayLength()) return false;
                for (var i = 0; i < a.GetArrayLength(); i++)
                    if (!ValuesEqual(a[i], b[i])) return false;
                return true;
            case JsonValueKind.Object:
                var aProps = a.EnumerateObject().ToDictionary(p => p.Name, p => p.Value, StringComparer.Ordinal);
                var bProps = b.EnumerateObject().ToDictionary(p => p.Name, p => p.Value, StringComparer.Ordinal);
                if (aProps.Count != bProps.Count) return false;
                foreach (var (name, val) in aProps)
                    if (!bProps.TryGetValue(name, out var other) || !ValuesEqual(val, other)) return false;
                return true;
            default:
                return false;
        }
    }
}

/// <summary>ffprobe-based metadata and structure comparison for videos (section 4.3).</summary>
public static class VideoMetadataComparer
{
    private static readonly HashSet<string> TechnicalFormatTags = new(StringComparer.OrdinalIgnoreCase)
    {
        "encoder", "major_brand", "minor_version", "compatible_brands", "vendor_id",
        "encoder_options", "mime_type",
    };

    private static readonly HashSet<string> TechnicalStreamTags = new(StringComparer.OrdinalIgnoreCase)
    {
        "handler_name", "vendor_id", "encoder", "rotate",
    };

    public static MetadataComparisonResult Compare(VideoProbe source, VideoProbe output)
    {
        var missing = new List<string>();
        var changed = new List<string>();

        void Require(string field, bool ok)
        {
            if (ok) return;
            changed.Add(field);
        }

        var sv = source.PrimaryVideo;
        var ov = output.PrimaryVideo;
        if (sv is null || ov is null)
        {
            missing.Add("videoStream");
            return new MetadataComparisonResult(false, missing, changed);
        }

        var (sdw, sdh) = QualityPolicy.DisplayDimensions(sv.Width, sv.Height, sv.Rotation);
        var (odw, odh) = QualityPolicy.DisplayDimensions(ov.Width, ov.Height, ov.Rotation);
        Require("video.displayWidth", sdw == odw);
        Require("video.displayHeight", sdh == odh);
        Require("video.rotation", QualityPolicy.NormalizeRotation(sv.Rotation) == QualityPolicy.NormalizeRotation(ov.Rotation));

        if (source.DurationSeconds > 0)
        {
            var tolerance = Math.Max(0.2, source.DurationSeconds * 0.005);
            Require("format.duration", Math.Abs(source.DurationSeconds - output.DurationSeconds) <= tolerance);
        }
        if (sv.AverageFrameRate is > 0)
        {
            var ofps = ov.AverageFrameRate ?? ov.RealFrameRate;
            Require("video.frameRate", ofps is > 0 && Math.Abs(sv.AverageFrameRate!.Value - ofps.Value) <= Math.Max(0.01, sv.AverageFrameRate.Value * 0.005));
        }

        RequireColor("video.colorPrimaries", sv.ColorPrimaries, ov.ColorPrimaries);
        RequireColor("video.colorTransfer", sv.ColorTransfer, ov.ColorTransfer);
        RequireColor("video.colorSpace", sv.ColorSpace, ov.ColorSpace);
        RequireColor("video.colorRange", sv.ColorRange, ov.ColorRange);
        if (sv.HasMasteringDisplayMetadata)
        {
            Require("video.masteringDisplayMetadata", ov.HasMasteringDisplayMetadata);
            if (ov.HasMasteringDisplayMetadata && !string.IsNullOrEmpty(sv.MasteringDisplayMetadata))
                Require("video.masteringDisplayMetadata.values",
                    string.Equals(sv.MasteringDisplayMetadata, ov.MasteringDisplayMetadata, StringComparison.Ordinal));
        }
        if (sv.HasContentLightLevel)
        {
            Require("video.contentLightLevel", ov.HasContentLightLevel);
            if (ov.HasContentLightLevel && !string.IsNullOrEmpty(sv.ContentLightLevel))
                Require("video.contentLightLevel.values",
                    string.Equals(sv.ContentLightLevel, ov.ContentLightLevel, StringComparison.Ordinal));
        }
        Require("video.bitDepth", !IsHighBitDepth(sv) || IsHighBitDepth(ov));

        // Stream-level tags that describe the video stream itself (language/title/...).
        CompareTags("video.tags", sv.Tags, ov.Tags, TechnicalStreamTags, missing, changed);

        if (source.AudioStreams.Count != output.AudioStreams.Count)
            changed.Add("audio.count");
        var audioCount = Math.Min(source.AudioStreams.Count, output.AudioStreams.Count);
        for (var i = 0; i < audioCount; i++)
        {
            var a = source.AudioStreams[i];
            var b = output.AudioStreams[i];
            Require($"audio[{i}].codec", a.CodecName == b.CodecName);
            Require($"audio[{i}].channels", a.Channels == b.Channels);
            Require($"audio[{i}].sampleRate", a.SampleRate == b.SampleRate);
            CompareTags($"audio[{i}].tags", a.Tags, b.Tags, TechnicalStreamTags, missing, changed);
        }

        if (source.SubtitleStreams.Count != output.SubtitleStreams.Count)
            changed.Add("subtitle.count");
        var subCount = Math.Min(source.SubtitleStreams.Count, output.SubtitleStreams.Count);
        for (var i = 0; i < subCount; i++)
        {
            var a = source.SubtitleStreams[i];
            var b = output.SubtitleStreams[i];
            Require($"subtitle[{i}].codec", a.CodecName == b.CodecName);
            CompareTags($"subtitle[{i}].tags", a.Tags, b.Tags, TechnicalStreamTags, missing, changed);
        }

        if (source.Chapters.Count != output.Chapters.Count) changed.Add("chapters.count");
        var chCount = Math.Min(source.Chapters.Count, output.Chapters.Count);
        for (var i = 0; i < chCount; i++)
        {
            var a = source.Chapters[i];
            var b = output.Chapters[i];
            Require($"chapter[{i}].title", a.Title == b.Title);
            Require($"chapter[{i}].start", Math.Abs(a.StartSeconds - b.StartSeconds) <= 0.15);
            Require($"chapter[{i}].end", Math.Abs(a.EndSeconds - b.EndSeconds) <= 0.15);
        }

        foreach (var (key, value) in source.Tags)
        {
            if (TechnicalFormatTags.Contains(key) || string.IsNullOrWhiteSpace(value)) continue;
            if (!TryGetTag(output.Tags, key, out var outValue) || string.IsNullOrWhiteSpace(outValue))
            {
                missing.Add($"format.tags.{key}");
                continue;
            }
            if (!TagValuesEqual(key, value, outValue)) changed.Add($"format.tags.{key}");
        }

        missing.Sort(StringComparer.Ordinal);
        changed.Sort(StringComparer.Ordinal);
        return new MetadataComparisonResult(missing.Count == 0 && changed.Count == 0, missing, changed);

        void RequireColor(string field, string s, string o)
        {
            if (string.IsNullOrWhiteSpace(s) || s == "unknown") return;
            if (!string.Equals(s, o, StringComparison.OrdinalIgnoreCase)) changed.Add(field);
        }
    }

    private static bool IsHighBitDepth(VideoStreamInfo v) =>
        v.BitDepth > 8 || v.PixelFormat.Contains("10le", StringComparison.OrdinalIgnoreCase)
        || v.PixelFormat.Contains("10be", StringComparison.OrdinalIgnoreCase)
        || v.PixelFormat.Contains("12le", StringComparison.OrdinalIgnoreCase);

    private static void CompareTags(string scope, IReadOnlyDictionary<string, string> source,
        IReadOnlyDictionary<string, string> output, HashSet<string> ignored,
        List<string> missing, List<string> changed)
    {
        foreach (var (key, value) in source)
        {
            if (ignored.Contains(key) || string.IsNullOrWhiteSpace(value)) continue;
            if (!TryGetTag(output, key, out var outValue) || string.IsNullOrWhiteSpace(outValue))
            {
                missing.Add($"{scope}.{key}");
                continue;
            }
            if (!TagValuesEqual(key, value, outValue)) changed.Add($"{scope}.{key}");
        }
    }

    private static bool TryGetTag(IReadOnlyDictionary<string, string> tags, string key, out string value)
    {
        if (tags.TryGetValue(key, out value!)) return true;
        foreach (var pair in tags)
        {
            if (string.Equals(pair.Key, key, StringComparison.OrdinalIgnoreCase))
            {
                value = pair.Value;
                return true;
            }
        }
        value = "";
        return false;
    }

    private static bool TagValuesEqual(string key, string a, string b)
    {
        if (string.Equals(a, b, StringComparison.Ordinal)) return true;
        if (key.Contains("creation_time", StringComparison.OrdinalIgnoreCase) ||
            key.Contains("date", StringComparison.OrdinalIgnoreCase))
        {
            if (DateTimeOffset.TryParse(a, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var da) &&
                DateTimeOffset.TryParse(b, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var db))
                return da.ToUniversalTime() == db.ToUniversalTime();
        }
        return false;
    }
}
