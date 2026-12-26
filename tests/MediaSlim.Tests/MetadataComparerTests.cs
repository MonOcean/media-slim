using MediaSlim.Core;
using Xunit;

namespace MediaSlim.Tests;

public class ImageMetadataComparerTests
{
    private const string SourceJson = """
        [{
          "SourceFile": "a.jpg",
          "ExifTool:ExifToolVersion": 13.44,
          "System:FileName": "a.jpg",
          "File:FileType": "JPEG",
          "File:ImageWidth": 800,
          "File:ImageHeight": 600,
          "File:Comment": "Lavc test",
          "IFD0:Make": "TestCam",
          "IFD0:Model": "Model X",
          "ExifIFD:DateTimeOriginal": "2024:01:02 03:04:05",
          "GPS:GPSLatitude": 31.2304,
          "GPS:GPSLatitudeRef": "N",
          "XMP-dc:Creator": "tester",
          "XMP-xmp:Rating": 4,
          "ICC_Profile:ProfileDescription": "sRGB IEC61966-2.1",
          "IFD0:EmptyTag": "",
          "Composite:ImageSize": "800 600"
        }]
        """;

    [Fact]
    public void Same_required_fields_pass_and_technical_or_composite_fields_are_ignored()
    {
        var output = """
            [{
              "SourceFile": "a.webp",
              "ExifTool:ExifToolVersion": 13.44,
              "System:FileName": "a.webp",
              "File:FileType": "Extended WEBP",
              "File:ImageWidth": 800,
              "RIFF:ImageWidth": 800,
              "IFD0:Make": "TestCam",
              "IFD0:Model": "Model X",
              "ExifIFD:DateTimeOriginal": "2024:01:02 03:04:05",
              "GPS:GPSLatitude": 31.2304,
              "GPS:GPSLatitudeRef": "N",
              "XMP-dc:Creator": "tester",
              "XMP-xmp:Rating": 4,
              "ICC_Profile:ProfileDescription": "sRGB IEC61966-2.1",
              "Composite:ImageSize": "800 600"
            }]
            """;
        var result = ImageMetadataComparer.Compare(SourceJson, output);
        Assert.True(result.Passed, result.Summary);
        Assert.Empty(result.MissingFields);
        Assert.Empty(result.ChangedFields);
    }

    [Fact]
    public void Missing_required_field_fails()
    {
        var output = SourceJson.Replace("\"IFD0:Make\": \"TestCam\",", "");
        var result = ImageMetadataComparer.Compare(SourceJson, output);
        Assert.False(result.Passed);
        Assert.Contains("IFD0:Make", result.MissingFields);
        Assert.DoesNotContain("GPS:GPSLatitude", result.ChangedFields);
    }

    [Fact]
    public void Missing_gps_and_changed_xmp_are_reported()
    {
        var output = """
            [{
              "IFD0:Make": "TestCam", "IFD0:Model": "Model X",
              "ExifIFD:DateTimeOriginal": "2024:01:02 03:04:05",
              "XMP-dc:Creator": "someone else",
              "ICC_Profile:ProfileDescription": "sRGB IEC61966-2.1"
            }]
            """;
        var result = ImageMetadataComparer.Compare(SourceJson, output);
        Assert.False(result.Passed);
        Assert.Contains("GPS:GPSLatitude", result.MissingFields);
        Assert.Contains("GPS:GPSLatitudeRef", result.MissingFields);
        Assert.Contains("XMP-dc:Creator", result.ChangedFields);
    }

    [Fact]
    public void Empty_source_fields_are_not_required()
    {
        var output = SourceJson.Replace("\"IFD0:EmptyTag\": \"\",", "");
        Assert.True(ImageMetadataComparer.Compare(SourceJson, output).Passed);
        Assert.DoesNotContain("IFD0:EmptyTag", ImageMetadataComparer.RequiredFieldKeys(SourceJson));
    }

    [Fact]
    public void Numeric_representation_is_compared_numerically()
    {
        var a = """[{"GPS:GPSLatitude":31.2304}]""";
        var b = """[{"GPS:GPSLatitude":31.23040}]""";
        Assert.True(ImageMetadataComparer.Compare(a, b).Passed);
        Assert.True(ImageMetadataComparer.Compare("""[{"XMP-xmp:Rating":4}]""", """[{"XMP-xmp:Rating":"4"}]""").Passed == false);
    }

    [Fact]
    public void Required_field_keys_include_exif_gps_xmp_icc_but_not_file_or_composite()
    {
        var keys = ImageMetadataComparer.RequiredFieldKeys(SourceJson);
        Assert.Contains("IFD0:Make", keys);
        Assert.Contains("GPS:GPSLatitude", keys);
        Assert.Contains("XMP-dc:Creator", keys);
        Assert.Contains("ICC_Profile:ProfileDescription", keys);
        Assert.DoesNotContain("File:FileType", keys);
        Assert.DoesNotContain("File:Comment", keys);
        Assert.DoesNotContain("Composite:ImageSize", keys);
        Assert.DoesNotContain("System:FileName", keys);
        Assert.DoesNotContain("IFD0:EmptyTag", keys);
    }

    [Fact]
    public void Webp_unsupported_metadata_is_detected_before_encode()
    {
        var withoutComment = SourceJson.Replace("\"File:Comment\": \"Lavc test\",", "");
        Assert.Empty(ImageMetadataComparer.FindFieldsUnsupportedByWebp(withoutComment));
        Assert.Contains("File:Comment", ImageMetadataComparer.FindFieldsUnsupportedByWebp(SourceJson));
        var withIptc = withoutComment.Replace("\"IFD0:Make\"", "\"IPTC:Keywords\": \"trip\", \"Photoshop:Headline\": \"H\", \"IFD0:Make\"");
        var fields = ImageMetadataComparer.FindFieldsUnsupportedByWebp(withIptc);
        Assert.Contains("IPTC:Keywords", fields);
        Assert.Contains("Photoshop:Headline", fields);
        var withComment = """[{"IFD0:Make":"Cam","File:Comment":"Lavc"}]""";
        Assert.Contains("File:Comment", ImageMetadataComparer.FindFieldsUnsupportedByWebp(withComment));
    }

    [Fact]
    public void Malformed_or_empty_json_never_passes_required_fields_silently()
    {
        Assert.Empty(ImageMetadataComparer.Parse("[]"));
        Assert.Empty(ImageMetadataComparer.Parse(null));
        Assert.ThrowsAny<System.Text.Json.JsonException>(() => ImageMetadataComparer.Compare("not-json", "{}"));
    }
}

public class VideoMetadataComparerTests
{
    private static VideoProbe Probe(
        int w = 1920, int h = 1080, double duration = 10.0, double fps = 30,
        string transfer = "bt709", int rotation = 0, string title = "Title", string creation = "2024-01-02T03:04:05.000000Z",
        string location = "+31.2304+121.4737/", bool hdrMastering = false,
        int audio = 1, int subtitles = 0, int chapters = 0, string subtitleCodec = "mov_text")
    {
        var tags = new Dictionary<string, string>
        {
            ["title"] = title, ["creation_time"] = creation, ["location"] = location,
            ["encoder"] = "Lavf test", ["major_brand"] = "isom", ["compatible_brands"] = "isomiso2mp41",
        };
        var video = new VideoStreamInfo
        {
            Index = 0, CodecName = "h264", CodecTag = "avc1", Width = w, Height = h, AverageFrameRate = fps,
            RealFrameRate = fps, DurationSeconds = duration, Rotation = rotation,
            ColorPrimaries = "bt709", ColorTransfer = transfer, ColorSpace = "bt709", ColorRange = "tv",
            HasMasteringDisplayMetadata = hdrMastering,
            MasteringDisplayMetadata = hdrMastering ? "{\"side_data_type\":\"Mastering display metadata\",\"max_luminance\":\"1000/1\"}" : "",
            Tags = new Dictionary<string, string> { ["language"] = "und", ["handler_name"] = "VideoHandler" },
        };
        var audios = Enumerable.Range(0, audio).Select(i => new AudioStreamInfo
        {
            Index = i + 1, CodecName = "aac", Channels = 2, SampleRate = 48000, DurationSeconds = duration,
            Tags = new Dictionary<string, string> { ["language"] = "eng", ["title"] = $"A{i}", ["handler_name"] = "SoundHandler" },
        }).ToList();
        var subs = Enumerable.Range(0, subtitles).Select(i => new SubtitleStreamInfo
        {
            Index = 100 + i, CodecName = subtitleCodec, Tags = new Dictionary<string, string> { ["language"] = "eng", ["title"] = $"S{i}" },
        }).ToList();
        var ch = Enumerable.Range(0, chapters).Select(i => new ChapterInfo
        {
            StartSeconds = i * 2, EndSeconds = i * 2 + 2, Title = $"Chapter {i}",
        }).ToList();
        return new VideoProbe
        {
            FormatName = "mov,mp4,m4a,3gp,3g2,mj2", SizeBytes = 1000, DurationSeconds = duration,
            TotalBitRate = 1_000_000, VideoStreams = [video], AudioStreams = audios, SubtitleStreams = subs,
            Chapters = ch, Tags = tags,
        };
    }

    [Fact]
    public void Identical_structural_and_metadata_views_pass()
    {
        var r = VideoMetadataComparer.Compare(Probe(subtitles: 1, chapters: 2), Probe(subtitles: 1, chapters: 2));
        Assert.True(r.Passed, r.Summary);
    }

    [Fact]
    public void Missing_format_tag_and_changed_location_are_reported()
    {
        var s = Probe();
        var o = Probe(location: "+00.0000+000.0000/");
        var r = VideoMetadataComparer.Compare(s, o);
        Assert.False(r.Passed);
        Assert.Contains("format.tags.location", r.ChangedFields);
        Assert.DoesNotContain("format.tags.encoder", r.ChangedFields);
        Assert.DoesNotContain("format.tags.major_brand", r.ChangedFields);
        var missingTitle = VideoMetadataComparer.Compare(s, Probe(title: ""));
        Assert.Contains("format.tags.title", missingTitle.MissingFields);
    }

    [Fact]
    public void Creation_time_equivalent_offsets_pass_but_different_instants_do_not()
    {
        var same = VideoMetadataComparer.Compare(Probe(creation: "2024-01-02T03:04:05Z"),
            Probe(creation: "2024-01-02T11:04:05+08:00"));
        Assert.True(same.Passed, same.Summary);
        var changed = VideoMetadataComparer.Compare(Probe(), Probe(creation: "2024-01-02T03:04:06.000000Z"));
        Assert.Contains("format.tags.creation_time", changed.ChangedFields);
    }

    [Fact]
    public void Audio_count_codec_and_tags_are_part_of_the_hard_gate()
    {
        Assert.Contains("audio.count", VideoMetadataComparer.Compare(Probe(audio: 2), Probe(audio: 1)).ChangedFields);
        var missingTag = VideoMetadataComparer.Compare(Probe(audio: 2), Probe(audio: 2) with
        {
            AudioStreams = Probe(audio: 2).AudioStreams.Select((a, i) => i == 1 ? a with
            {
                Tags = new Dictionary<string, string> { ["language"] = "eng" },
            } : a).ToList(),
        });
        Assert.Contains("audio[1].tags.title", missingTag.MissingFields);
        var changedCodec = VideoMetadataComparer.Compare(Probe(), Probe() with
        {
            AudioStreams = [Probe().AudioStreams[0] with { CodecName = "opus" }],
        });
        Assert.Contains("audio[0].codec", changedCodec.ChangedFields);
    }

    [Fact]
    public void Subtitle_and_chapter_differences_are_detected()
    {
        var r = VideoMetadataComparer.Compare(Probe(subtitles: 1, chapters: 2), Probe(subtitles: 0, chapters: 2));
        Assert.Contains("subtitle.count", r.ChangedFields);
        var codec = VideoMetadataComparer.Compare(Probe(subtitles: 1), Probe(subtitles: 1, subtitleCodec: "subrip"));
        Assert.Contains("subtitle[0].codec", codec.ChangedFields);
        var ch = VideoMetadataComparer.Compare(Probe(chapters: 2), Probe(chapters: 2) with
        {
            Chapters = [Probe(chapters: 2).Chapters[0], Probe(chapters: 2).Chapters[1] with { Title = "Different" }],
        });
        Assert.Contains("chapter[1].title", ch.ChangedFields);
    }

    [Fact]
    public void Rotation_display_dimensions_and_hdr_metadata_are_checked()
    {
        var rotated = VideoMetadataComparer.Compare(Probe(rotation: 90), Probe(rotation: 0));
        Assert.Contains("video.rotation", rotated.ChangedFields);
        Assert.Contains("video.displayWidth", rotated.ChangedFields);
        var hdr = VideoMetadataComparer.Compare(
            Probe(transfer: "smpte2084", hdrMastering: true),
            Probe(transfer: "smpte2084", hdrMastering: false));
        Assert.Contains("video.masteringDisplayMetadata", hdr.ChangedFields);
        var transfer = VideoMetadataComparer.Compare(Probe(transfer: "smpte2084"), Probe(transfer: "bt709"));
        Assert.Contains("video.colorTransfer", transfer.ChangedFields);
        var sameRotation = VideoMetadataComparer.Compare(Probe(rotation: 90), Probe(rotation: 90));
        Assert.True(sameRotation.Passed);
    }

    [Fact]
    public void Duration_frame_rate_and_fps_tolerance()
    {
        Assert.Contains("format.duration", VideoMetadataComparer.Compare(Probe(duration: 10), Probe(duration: 10.5)).ChangedFields);
        Assert.DoesNotContain("format.duration", VideoMetadataComparer.Compare(Probe(duration: 10), Probe(duration: 10.01)).ChangedFields);
        Assert.Contains("video.frameRate", VideoMetadataComparer.Compare(Probe(fps: 30), Probe(fps: 25)).ChangedFields);
        var p = Probe();
        Assert.True(VideoMetadataComparer.Compare(p, p with
        {
            VideoStreams = [p.VideoStreams[0] with { AverageFrameRate = 30.05 }],
        }).Passed);
    }

    [Fact]
    public void Missing_video_stream_fails_closed()
    {
        var r = VideoMetadataComparer.Compare(Probe(), Probe() with { VideoStreams = [] });
        Assert.False(r.Passed);
        Assert.Contains("videoStream", r.MissingFields);
    }
}
