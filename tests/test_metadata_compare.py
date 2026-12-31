"""Python port of tests/MediaSlim.Tests/MetadataComparerTests.cs plus coverage
for safety fields the C# unit tests rely on implicitly (tags, bit depth, HDR
side data, chapter timing).
"""

import json
from dataclasses import replace

import pytest

from mediaslim.core.metadata_compare import (
    ImageMetadataComparer,
    VideoMetadataComparer,
    compare_images,
    compare_videos,
    find_fields_unsupported_by_webp,
    group_of,
    is_non_empty,
    is_required_field,
    parse_image_metadata,
    required_field_keys,
    tag_values_equal,
    values_equal,
)
from mediaslim.core.models import (
    AudioStreamInfo,
    ChapterInfo,
    MetadataComparisonResult,
    SubtitleStreamInfo,
    VideoProbe,
    VideoStreamInfo,
)


SOURCE_JSON = """[
  {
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
  }
]"""


def test_same_required_fields_pass_and_technical_or_composite_fields_are_ignored():
    output = """[
      {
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
      }
    ]"""
    result = compare_images(SOURCE_JSON, output)
    assert result.passed, result.summary
    assert result.missing_fields == []
    assert result.changed_fields == []


def test_missing_required_field_fails():
    output = SOURCE_JSON.replace('"IFD0:Make": "TestCam",', "")
    result = compare_images(SOURCE_JSON, output)
    assert not result.passed
    assert "IFD0:Make" in result.missing_fields
    assert "GPS:GPSLatitude" not in result.changed_fields
    assert "IFD0:Make" not in result.changed_fields
    assert "missing=[IFD0:Make]" in result.summary


def test_missing_gps_and_changed_xmp_are_reported():
    output = """[
      {
        "IFD0:Make": "TestCam", "IFD0:Model": "Model X",
        "ExifIFD:DateTimeOriginal": "2024:01:02 03:04:05",
        "XMP-dc:Creator": "someone else",
        "ICC_Profile:ProfileDescription": "sRGB IEC61966-2.1"
      }
    ]"""
    result = compare_images(SOURCE_JSON, output)
    assert not result.passed
    assert "GPS:GPSLatitude" in result.missing_fields
    assert "GPS:GPSLatitudeRef" in result.missing_fields
    assert "XMP-dc:Creator" in result.changed_fields
    assert "XMP-dc:Creator" not in result.missing_fields


def test_empty_source_fields_are_not_required():
    output = SOURCE_JSON.replace('"IFD0:EmptyTag": "",', "")
    assert compare_images(SOURCE_JSON, output).passed
    assert "IFD0:EmptyTag" not in required_field_keys(SOURCE_JSON)


def test_numeric_representation_is_compared_numerically():
    a = '[{"GPS:GPSLatitude":31.2304}]'
    b = '[{"GPS:GPSLatitude":31.23040}]'
    assert compare_images(a, b).passed
    assert (
        compare_images('[{"XMP-xmp:Rating":4}]', '[{"XMP-xmp:Rating":"4"}]').passed
        is False
    )


def test_required_field_keys_include_exif_gps_xmp_icc_but_not_file_or_composite():
    keys = required_field_keys(SOURCE_JSON)
    assert "IFD0:Make" in keys
    assert "GPS:GPSLatitude" in keys
    assert "XMP-dc:Creator" in keys
    assert "ICC_Profile:ProfileDescription" in keys
    assert "File:FileType" not in keys
    assert "File:Comment" not in keys
    assert "Composite:ImageSize" not in keys
    assert "System:FileName" not in keys
    assert "IFD0:EmptyTag" not in keys
    assert keys == sorted(keys)


def test_webp_unsupported_metadata_is_detected_before_encode():
    without_comment = SOURCE_JSON.replace('"File:Comment": "Lavc test",', "")
    assert find_fields_unsupported_by_webp(without_comment) == []
    assert "File:Comment" in find_fields_unsupported_by_webp(SOURCE_JSON)
    with_iptc = without_comment.replace(
        '"IFD0:Make"',
        '"IPTC:Keywords": "trip", "Photoshop:Headline": "H", "IFD0:Make"',
    )
    fields = find_fields_unsupported_by_webp(with_iptc)
    assert "IPTC:Keywords" in fields
    assert "Photoshop:Headline" in fields
    with_comment = '[{"IFD0:Make":"Cam","File:Comment":"Lavc"}]'
    assert "File:Comment" in find_fields_unsupported_by_webp(with_comment)
    # Empty IPTC/Photoshop/Comment values do not block a conversion.
    empty = (
        '[{"IPTC:Keywords":"","Photoshop:Headline":"   ",'
        '"File:Comment":"","IFD0:Make":"Cam"}]'
    )
    assert find_fields_unsupported_by_webp(empty) == []


def test_malformed_or_empty_json_never_passes_required_fields_silently():
    assert parse_image_metadata("[]") == {}
    assert parse_image_metadata(None) == {}
    with pytest.raises(json.JSONDecodeError):
        compare_images("not-json", "{}")
    with pytest.raises(json.JSONDecodeError):
        compare_images("{}", "not-json")
    # NaN/Infinity are not legal JSON and must not be accepted silently.
    with pytest.raises(ValueError):
        parse_image_metadata('[{"GPS:GPSLatitude": NaN}]')
    with pytest.raises(ValueError):
        parse_image_metadata('[{"GPS:GPSLatitude": Infinity}]')


def test_parse_shapes_and_required_group_matching():
    assert parse_image_metadata("  ") == {}
    assert parse_image_metadata("[1]") == {}
    assert parse_image_metadata("[123]") == {}
    assert parse_image_metadata('"x"') == {}
    assert parse_image_metadata('{"IFD0:Make":"Cam"}') == {"IFD0:Make": "Cam"}
    assert parse_image_metadata('[{"IFD0:Make":"Cam"}]') == {"IFD0:Make": "Cam"}
    assert ImageMetadataComparer.Parse('[{"A:B":1}]') == {"A:B": 1}

    assert group_of("IFD0:Make") == "IFD0"
    assert group_of("NoGroup") == ""
    assert group_of("A:B:C") == "A"
    for key in (
        "ifd0:Make",
        "IFD1:XResolution",
        "exififd:ISO",
        "GPS:GPSLatitude",
        "InteropIFD:InteropIndex",
        "MakerNotes:Serial",
        "ICC_Profile:ProfileDescription",
        "IPTC:Keywords",
        "Photoshop:Headline",
        "XMP-dc:Creator",
        "xmp-anything:Field",
    ):
        assert is_required_field(key), key
    for key in ("File:FileType", "Composite:ImageSize", ":Empty", "NoGroup"):
        assert not is_required_field(key), key

    assert is_non_empty("x")
    assert not is_non_empty("   ")
    assert not is_non_empty("")
    assert not is_non_empty([])
    assert not is_non_empty({})
    assert not is_non_empty(None)
    assert is_non_empty([0])
    assert is_non_empty({"a": None})
    assert is_non_empty(0)
    assert is_non_empty(False)


def test_image_changed_or_emptied_output_values_fail():
    source = '[{"IFD0:Make":"Cam","IFD0:Model":"M","File:FileType":"JPEG"}]'
    r = compare_images(source, '[{"IFD0:Make":"Other","IFD0:Model":"M"}]')
    assert not r.passed
    assert r.changed_fields == ["IFD0:Make"]
    assert r.missing_fields == []
    # An empty output value counts as missing, not as a matching value.
    r2 = compare_images(source, '[{"IFD0:Make":"Cam","IFD0:Model":""}]')
    assert r2.missing_fields == ["IFD0:Model"]
    r3 = compare_images(source, "[]")
    assert r3.missing_fields == ["IFD0:Make", "IFD0:Model"]
    # Object-root JSON and array-root JSON are both accepted.
    assert compare_images('{"IFD0:Make":"Cam"}', '[{"IFD0:Make":"Cam"}]').passed


def test_values_equal_numeric_tolerance_and_kind_rules():
    assert values_equal(31.2304, 31.23040)
    assert values_equal(4, 4.0)
    assert not values_equal(4, "4")
    assert not values_equal(True, 1)
    assert not values_equal(True, False)
    assert not values_equal(0, False)
    assert not values_equal(None, False)
    assert values_equal(None, None)
    assert values_equal(True, True)
    assert values_equal([1, {"a": 2.0}], [1.0, {"a": 2}])
    assert not values_equal([1], [1, 2])
    assert not values_equal([1, 2], [1, "2"])
    assert not values_equal({"a": 1, "b": 2}, {"a": 1, "c": 2})
    assert not values_equal({"a": 1}, {"a": 1, "b": 2})
    assert not values_equal("Test", "test")
    assert not values_equal("Test", "Test ")
    # Decimal (exact) comparison is used when the number fits a decimal: these
    # JSON numbers differ by 4e-17, well inside double rounding but not equal.
    assert not values_equal(0.1 + 0.2, 0.3)
    # Out-of-decimal-range values fall back to the 1e-12 relative tolerance.
    assert values_equal(1e300, 1e300 * (1 + 1e-13))
    assert not values_equal(1e300, 1e300 * (1 + 1e-11))
    assert VideoMetadataComparer.TagValuesEqual("date", "x", "x")


def test_image_comparer_class_alias_surface():
    assert ImageMetadataComparer.Compare(SOURCE_JSON, SOURCE_JSON).passed
    assert ImageMetadataComparer.ValuesEqual(31.2304, 31.23040)
    assert ImageMetadataComparer.IsRequiredField("IFD0:Make")
    assert ImageMetadataComparer.GroupOf("IFD0:Make") == "IFD0"
    assert ImageMetadataComparer.FindFieldsUnsupportedByWebp(SOURCE_JSON) == ["File:Comment"]
    assert "IFD0:Make" in ImageMetadataComparer.RequiredFieldKeys(SOURCE_JSON)


# ---------------------------------------------------------------------------
# VideoMetadataComparerTests
# ---------------------------------------------------------------------------


def Probe(
    w=1920,
    h=1080,
    duration=10.0,
    fps=30,
    transfer="bt709",
    rotation=0,
    title="Title",
    creation="2024-01-02T03:04:05.000000Z",
    location="+31.2304+121.4737/",
    hdr_mastering=False,
    audio=1,
    subtitles=0,
    chapters=0,
    subtitle_codec="mov_text",
    pixel_format="",
):
    tags = {
        "title": title,
        "creation_time": creation,
        "location": location,
        "encoder": "Lavf test",
        "major_brand": "isom",
        "compatible_brands": "isomiso2mp41",
    }
    video = VideoStreamInfo(
        index=0,
        codec_name="h264",
        codec_tag="avc1",
        width=w,
        height=h,
        pixel_format=pixel_format,
        average_frame_rate=fps,
        real_frame_rate=fps,
        duration_seconds=duration,
        rotation=rotation,
        color_primaries="bt709",
        color_transfer=transfer,
        color_space="bt709",
        color_range="tv",
        has_mastering_display_metadata=hdr_mastering,
        mastering_display_metadata=(
            '{"side_data_type":"Mastering display metadata","max_luminance":"1000/1"}'
            if hdr_mastering
            else ""
        ),
        tags={"language": "und", "handler_name": "VideoHandler"},
    )
    audios = [
        AudioStreamInfo(
            index=i + 1,
            codec_name="aac",
            channels=2,
            sample_rate=48000,
            duration_seconds=duration,
            tags={"language": "eng", "title": f"A{i}", "handler_name": "SoundHandler"},
        )
        for i in range(audio)
    ]
    subs = [
        SubtitleStreamInfo(
            index=100 + i,
            codec_name=subtitle_codec,
            tags={"language": "eng", "title": f"S{i}"},
        )
        for i in range(subtitles)
    ]
    chapter_list = [
        ChapterInfo(start_seconds=i * 2, end_seconds=i * 2 + 2, title=f"Chapter {i}")
        for i in range(chapters)
    ]
    return VideoProbe(
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
        size_bytes=1000,
        duration_seconds=duration,
        total_bit_rate=1_000_000,
        video_streams=[video],
        audio_streams=audios,
        subtitle_streams=subs,
        chapters=chapter_list,
        tags=tags,
    )


def test_identical_structural_and_metadata_views_pass():
    r = compare_videos(Probe(subtitles=1, chapters=2), Probe(subtitles=1, chapters=2))
    assert r.passed, r.summary
    assert r.missing_fields == []
    assert r.changed_fields == []


def test_missing_format_tag_and_changed_location_are_reported():
    s = Probe()
    o = Probe(location="+00.0000+000.0000/")
    r = compare_videos(s, o)
    assert not r.passed
    assert "format.tags.location" in r.changed_fields
    assert "format.tags.encoder" not in r.changed_fields
    assert "format.tags.major_brand" not in r.changed_fields
    missing_title = compare_videos(s, Probe(title=""))
    assert "format.tags.title" in missing_title.missing_fields
    # Technical format tags are allowed to disappear entirely.
    no_technical = Probe()
    no_technical.tags = {
        "title": "Title",
        "creation_time": "2024-01-02T03:04:05.000000Z",
        "location": "+31.2304+121.4737/",
    }
    assert compare_videos(s, no_technical).passed


def test_creation_time_equivalent_offsets_pass_but_different_instants_do_not():
    same = compare_videos(
        Probe(creation="2024-01-02T03:04:05Z"),
        Probe(creation="2024-01-02T11:04:05+08:00"),
    )
    assert same.passed, same.summary
    changed = compare_videos(Probe(), Probe(creation="2024-01-02T03:04:06.000000Z"))
    assert "format.tags.creation_time" in changed.changed_fields
    # Naive timestamps are treated as UTC (DateTimeStyles.AssumeUniversal).
    assert tag_values_equal(
        "creation_time", "2024-01-02T03:04:05", "2024-01-02T03:04:05Z"
    )


def test_audio_count_codec_and_tags_are_part_of_the_hard_gate():
    assert "audio.count" in compare_videos(Probe(audio=2), Probe(audio=1)).changed_fields
    source = Probe(audio=2)
    output = replace(
        source,
        audio_streams=[
            source.audio_streams[0],
            replace(source.audio_streams[1], tags={"language": "eng"}),
        ],
    )
    missing_tag = compare_videos(source, output)
    assert "audio[1].tags.title" in missing_tag.missing_fields
    base = Probe()
    changed_codec = compare_videos(
        base,
        replace(
            base,
            audio_streams=[replace(base.audio_streams[0], codec_name="opus")],
        ),
    )
    assert "audio[0].codec" in changed_codec.changed_fields


def test_subtitle_and_chapter_differences_are_detected():
    r = compare_videos(
        Probe(subtitles=1, chapters=2), Probe(subtitles=0, chapters=2)
    )
    assert "subtitle.count" in r.changed_fields
    codec = compare_videos(
        Probe(subtitles=1), Probe(subtitles=1, subtitle_codec="subrip")
    )
    assert "subtitle[0].codec" in codec.changed_fields
    base = Probe(chapters=2)
    ch = compare_videos(
        base,
        replace(
            base,
            chapters=[base.chapters[0], replace(base.chapters[1], title="Different")],
        ),
    )
    assert "chapter[1].title" in ch.changed_fields


def test_rotation_display_dimensions_and_hdr_metadata_are_checked():
    rotated = compare_videos(Probe(rotation=90), Probe(rotation=0))
    assert "video.rotation" in rotated.changed_fields
    assert "video.displayWidth" in rotated.changed_fields
    assert "video.displayHeight" in rotated.changed_fields
    hdr = compare_videos(
        Probe(transfer="smpte2084", hdr_mastering=True),
        Probe(transfer="smpte2084", hdr_mastering=False),
    )
    assert "video.masteringDisplayMetadata" in hdr.changed_fields
    transfer = compare_videos(Probe(transfer="smpte2084"), Probe(transfer="bt709"))
    assert "video.colorTransfer" in transfer.changed_fields
    same_rotation = compare_videos(Probe(rotation=90), Probe(rotation=90))
    assert same_rotation.passed
    # Rotation is checked as a normalized value, not just via display size:
    # 90 and 270 give the same display dimensions but still fail video.rotation.
    same_dims = compare_videos(Probe(rotation=90), Probe(rotation=270))
    assert same_dims.changed_fields == ["video.rotation"]


def test_duration_frame_rate_and_fps_tolerance():
    assert "format.duration" in compare_videos(
        Probe(duration=10), Probe(duration=10.5)
    ).changed_fields
    assert "format.duration" not in compare_videos(
        Probe(duration=10), Probe(duration=10.01)
    ).changed_fields
    assert "video.frameRate" in compare_videos(
        Probe(fps=30), Probe(fps=25)
    ).changed_fields
    p = Probe()
    assert compare_videos(
        p, replace(p, video_streams=[replace(p.video_streams[0], average_frame_rate=30.05)])
    ).passed


def test_missing_video_stream_fails_closed():
    p = Probe()
    r = compare_videos(p, replace(p, video_streams=[]))
    assert not r.passed
    assert "videoStream" in r.missing_fields


def test_extra_safety_fields_bit_depth_color_and_hdr_side_data():
    base = Probe()
    hi = replace(base, video_streams=[replace(base.video_streams[0], bit_depth=10)])
    lo = replace(base, video_streams=[replace(base.video_streams[0], bit_depth=8)])
    assert "video.bitDepth" in compare_videos(hi, lo).changed_fields
    # Pixel format can also prove high bit depth.
    hi_fmt = replace(
        base, video_streams=[replace(base.video_streams[0], pixel_format="yuv420p10le")]
    )
    assert "video.bitDepth" in compare_videos(hi_fmt, lo).changed_fields
    assert compare_videos(lo, lo).passed

    changed_range = replace(
        base, video_streams=[replace(base.video_streams[0], color_range="pc")]
    )
    assert "video.colorRange" in compare_videos(base, changed_range).changed_fields
    for field, value in (
        ("color_primaries", "bt2020"),
        ("color_transfer", "smpte2084"),
        ("color_space", "bt2020nc"),
        ("color_range", "pc"),
    ):
        out = replace(
            base,
            video_streams=[replace(base.video_streams[0], **{field: value})],
        )
        expected = "video.color" + "".join(
            part.capitalize() for part in field.split("_")[1:]
        )
        assert expected in compare_videos(base, out).changed_fields, field

    # "unknown" and empty source colors are not required.
    unknown_source = replace(
        base,
        video_streams=[
            replace(
                base.video_streams[0],
                color_primaries="unknown",
                color_transfer="",
                color_space="   ",
            )
        ],
    )
    assert compare_videos(unknown_source, base).passed

    cll = '{"max_content":1000,"max_average":400}'
    src_cll = replace(
        base,
        video_streams=[
            replace(
                base.video_streams[0],
                has_content_light_level=True,
                content_light_level=cll,
            )
        ],
    )
    assert "video.contentLightLevel" in compare_videos(src_cll, base).changed_fields
    out_cll = replace(
        base,
        video_streams=[
            replace(
                base.video_streams[0],
                has_content_light_level=True,
                content_light_level=cll,
            )
        ],
    )
    assert compare_videos(src_cll, out_cll).passed
    out_cll_diff = replace(
        base,
        video_streams=[
            replace(
                base.video_streams[0],
                has_content_light_level=True,
                content_light_level="different",
            )
        ],
    )
    assert (
        "video.contentLightLevel.values"
        in compare_videos(src_cll, out_cll_diff).changed_fields
    )


def test_video_and_audio_tag_lookup_is_case_insensitive_and_ignored_tags_pass():
    base = Probe()
    # Removing a real (non-technical) stream tag is a missing-field failure.
    out = replace(
        base,
        video_streams=[
            replace(base.video_streams[0], tags={"handler_name": "VideoHandler"})
        ],
    )
    assert "video.tags.language" in compare_videos(base, out).missing_fields
    # handler_name / vendor_id / encoder / rotate may change or disappear.
    out_ignored = replace(
        base,
        video_streams=[
            replace(
                base.video_streams[0],
                tags={"language": "eng", "handler_name": "changed"},
            )
        ],
    )
    assert compare_videos(base, out_ignored).changed_fields == ["video.tags.language"]
    out_no_handler = replace(
        base, video_streams=[replace(base.video_streams[0], tags={"language": "und"})]
    )
    assert compare_videos(base, out_no_handler).passed
    # Output keys are matched case-insensitively.
    out_case = replace(
        base,
        video_streams=[
            replace(
                base.video_streams[0],
                tags={"LANGUAGE": "und", "HANDLER_NAME": "VideoHandler"},
            )
        ],
    )
    assert compare_videos(base, out_case).passed
    out_audio = replace(
        base,
        audio_streams=[
            replace(
                base.audio_streams[0],
                tags={"language": "eng", "handler_name": "SoundHandler"},
            )
        ],
    )
    assert "audio[0].tags.title" in compare_videos(base, out_audio).missing_fields


def test_audio_channels_sample_rate_chapter_timing_and_counts():
    base = Probe(audio=1, chapters=2)
    assert (
        "audio[0].channels"
        in compare_videos(
            base,
            replace(
                base,
                audio_streams=[replace(base.audio_streams[0], channels=1)],
            ),
        ).changed_fields
    )
    assert (
        "audio[0].sampleRate"
        in compare_videos(
            base,
            replace(
                base,
                audio_streams=[replace(base.audio_streams[0], sample_rate=44100)],
            ),
        ).changed_fields
    )
    ch = base.chapters
    within = compare_videos(
        base, replace(base, chapters=[replace(ch[0], start_seconds=0.15), ch[1]])
    )
    assert within.passed, within.summary
    beyond = compare_videos(
        base, replace(base, chapters=[replace(ch[0], start_seconds=0.16), ch[1]])
    )
    assert "chapter[0].start" in beyond.changed_fields
    end_beyond = compare_videos(
        base,
        replace(
            base,
            chapters=[ch[0], replace(ch[1], end_seconds=ch[1].end_seconds + 0.16)],
        ),
    )
    assert "chapter[1].end" in end_beyond.changed_fields
    assert (
        "chapters.count"
        in compare_videos(base, replace(base, chapters=[ch[0]])).changed_fields
    )


def test_video_fps_falls_back_to_real_frame_rate_only_when_average_is_null():
    base = Probe()
    out = replace(
        base,
        video_streams=[
            replace(base.video_streams[0], average_frame_rate=None, real_frame_rate=30.0)
        ],
    )
    assert compare_videos(base, out).passed
    out_wrong = replace(
        base,
        video_streams=[
            replace(base.video_streams[0], average_frame_rate=None, real_frame_rate=25.0)
        ],
    )
    assert "video.frameRate" in compare_videos(base, out_wrong).changed_fields
    # C# null-coalescing does not fall back when AverageFrameRate is 0.
    out_zero = replace(
        base,
        video_streams=[
            replace(base.video_streams[0], average_frame_rate=0, real_frame_rate=30.0)
        ],
    )
    assert "video.frameRate" in compare_videos(base, out_zero).changed_fields


def test_video_comparer_class_alias_surface():
    p = Probe()
    assert VideoMetadataComparer.Compare(p, p).passed
    assert VideoMetadataComparer.IsHighBitDepth(
        VideoStreamInfo(bit_depth=10)
    )
    assert VideoMetadataComparer.IsHighBitDepth(
        VideoStreamInfo(pixel_format="yuv420p10be")
    )
    assert not VideoMetadataComparer.IsHighBitDepth(VideoStreamInfo(bit_depth=8))
    found, value = VideoMetadataComparer.TryGetTag({"TITLE": "x"}, "title")
    assert found and value == "x"
    assert isinstance(MetadataComparisonResult.ok(), MetadataComparisonResult)


def test_ignored_fields_are_skipped_but_other_required_fields_still_fail():
    source = ('[{"IFD0:Make":"Cam","IPTC:Keywords":"k","Photoshop:XResolution":300}]')
    output = '[{"IFD0:Make":"Cam"}]'
    assert not compare_images(source, output).passed
    r = compare_images(source, output, ignored_fields=["IPTC:Keywords", "Photoshop:XResolution"])
    assert r.passed, r.summary
    assert compare_images(source, '[{"IFD0:Make":"Other"}]',
                          ignored_fields=["IPTC:Keywords", "Photoshop:XResolution"]).changed_fields == ["IFD0:Make"]
    # 只忽略列出的字段，其他 unsupported 字段仍失败
    assert not compare_images(source, output, ignored_fields=["IPTC:Keywords"]).passed


def test_audio_profile_and_bitrate_are_compared():
    def probe(profile="LC", bit_rate=192000):
        return VideoProbe(
            duration_seconds=1.0,
            video_streams=[VideoStreamInfo(width=100, height=100, average_frame_rate=25)],
            audio_streams=[AudioStreamInfo(
                index=1, codec_name="aac", channels=2, sample_rate=48000,
                profile=profile, bit_rate=bit_rate,
            )],
        )

    assert compare_videos(probe(), probe()).passed
    changed_profile = compare_videos(probe(), probe(profile="HE-AAC"))
    assert not changed_profile.passed and "audio[0].profile" in changed_profile.changed_fields
    changed_rate = compare_videos(probe(), probe(bit_rate=160000))
    assert not changed_rate.passed and "audio[0].bitRate" in changed_rate.changed_fields
    assert compare_videos(probe(), probe(bit_rate=193000)).passed
    # Missing output audio metadata when source has it must fail closed.
    missing = probe()
    missing.audio_streams[0].bit_rate = None
    missing.audio_streams[0].profile = ""
    assert not compare_videos(probe(), missing).passed


def test_ifd1_thumbnail_offset_is_layout_derived_but_thumbnail_data_is_still_required():
    from mediaslim.core.metadata_compare import is_ignored_layout_field
    src = json.dumps([{"IFD1:Compression": 6, "IFD1:ThumbnailOffset": 234,
                       "IFD1:ThumbnailLength": 949, "IFD1:ThumbnailImage": "(Binary data 949 bytes)"}])
    out = json.dumps([{"IFD1:Compression": 6, "IFD1:ThumbnailOffset": 3734,
                       "IFD1:ThumbnailLength": 949, "IFD1:ThumbnailImage": "(Binary data 949 bytes)"}])
    assert is_ignored_layout_field("IFD1:ThumbnailOffset") is True
    assert "IFD1:ThumbnailOffset" not in required_field_keys(src)
    assert compare_images(src, out).passed is True
    missing_thumb = json.dumps([{"IFD1:Compression": 6, "IFD1:ThumbnailOffset": 3734,
                                 "IFD1:ThumbnailLength": 949}])
    res = compare_images(src, missing_thumb)
    assert not res.passed and "IFD1:ThumbnailImage" in res.missing_fields


def test_other_image_offset_tags_are_layout_derived_in_any_group():
    from mediaslim.core.metadata_compare import is_ignored_layout_field
    for key in ("InteropIFD:OtherImageStart", "ExifIFD:OtherImageStart",
                "SubIFD1:OtherImageStart", "MakerNotes:PreviewImageStart"):
        assert is_ignored_layout_field(key) is True
    src = json.dumps([{
        "InteropIFD:OtherImageStart": 1246,
        "InteropIFD:OtherImageLength": 56,
        "InteropIFD:OtherImage": "(Binary data 56 bytes)",
    }])
    out = json.dumps([{
        "InteropIFD:OtherImageStart": 1338,
        "InteropIFD:OtherImageLength": 56,
        "InteropIFD:OtherImage": "(Binary data 56 bytes)",
    }])
    assert "InteropIFD:OtherImageStart" not in required_field_keys(src)
    assert compare_images(src, out).passed is True
    missing_length = json.dumps([{
        "InteropIFD:OtherImageStart": 1338,
        "InteropIFD:OtherImage": "(Binary data 56 bytes)",
    }])
    res = compare_images(src, missing_length)
    assert not res.passed and "InteropIFD:OtherImageLength" in res.missing_fields
