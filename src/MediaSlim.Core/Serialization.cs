using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace MediaSlim.Core;

public static class MediaSlimJson
{
    public static readonly JsonSerializerOptions Options = Create(indented: false);
    public static readonly JsonSerializerOptions Indented = Create(indented: true);

    private static JsonSerializerOptions Create(bool indented)
    {
        var options = new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
            DictionaryKeyPolicy = null,
            WriteIndented = indented,
            Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
            DefaultIgnoreCondition = JsonIgnoreCondition.Never,
            ReadCommentHandling = JsonCommentHandling.Skip,
            AllowTrailingCommas = true,
        };
        options.Converters.Add(new JsonStringEnumConverter(JsonNamingPolicy.SnakeCaseUpper));
        return options;
    }

    public static string ToJson<T>(T value, bool indented = false) =>
        JsonSerializer.Serialize(value, indented ? Indented : Options);

    public static T? FromJson<T>(string? json) =>
        string.IsNullOrWhiteSpace(json) ? default : JsonSerializer.Deserialize<T>(json, Options);
}

/// <summary>The user-selected baseline preset, frozen into each job snapshot.</summary>
public sealed record QualityPresetSnapshot
{
    public MediaMode Mode { get; init; }
    public string PresetName { get; init; } = "recommended";
    public int Baseline { get; init; }
    public bool Adaptive { get; init; } = true;
    public bool ExtractSourceFeatures { get; init; } = true;
    public int ImageMethod { get; init; } = 4;
    /// <summary>Only used for video. The MVP uses x265 medium. Hardware is only used when a
    /// calibrated equivalent exists; otherwise the calibrated software path is selected.</summary>
    public string VideoPreset { get; init; } = "medium";
    public string EncoderPreference { get; init; } = "auto";
    public string PolicyVersion { get; init; } = QualityPolicy.Version;

    public static QualityPresetSnapshot Recommended(MediaMode mode, bool adaptive = true, bool extract = true) => new()
    {
        Mode = mode,
        PresetName = "recommended",
        Baseline = mode == MediaMode.Image ? QualityPolicy.DefaultImageQuality : QualityPolicy.DefaultVideoCrf,
        Adaptive = adaptive,
        ExtractSourceFeatures = extract,
    };

    public static QualityPresetSnapshot FromPreset(MediaMode mode, string preset, bool adaptive = true, bool extract = true) => new()
    {
        Mode = mode,
        PresetName = preset,
        Baseline = (mode, preset) switch
        {
            (MediaMode.Image, "recommended") => 82,
            (MediaMode.Image, "high") => 88,
            (MediaMode.Image, "smaller") => 75,
            (MediaMode.Video, "recommended") => 24,
            (MediaMode.Video, "high") => 21,
            (MediaMode.Video, "smaller") => 27,
            _ => throw new ArgumentException($"Unknown preset '{preset}' for {mode}.", nameof(preset)),
        },
        Adaptive = adaptive,
        ExtractSourceFeatures = extract,
        VideoPreset = (mode, preset) switch
        {
            (MediaMode.Video, "high") => "slow",
            _ => "medium",
        },
    };
}
