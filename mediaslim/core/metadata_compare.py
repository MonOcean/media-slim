"""Port of ``src/MediaSlim.Core/MetadataComparer.cs``.

Image side: compares ExifTool JSON (``exiftool -j -G1 -a -n``) source vs output.
Video side: compares ffprobe-derived :class:`VideoProbe` views.  Every required
group, technical-tag ignore list, numeric tolerance and timing tolerance is kept
exactly as in the C# safety gate; none of these comparisons may be relaxed.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any, Iterable

from .models import MetadataComparisonResult, VideoProbe
from .quality import display_dimensions, normalize_rotation


# ---------------------------------------------------------------------------
# Image metadata (ExifTool JSON)
# ---------------------------------------------------------------------------

REQUIRED_GROUPS = frozenset(
    group.casefold()
    for group in (
        "IFD0",
        "IFD1",
        "ExifIFD",
        "GPS",
        "InteropIFD",
        "MakerNotes",
        "ICC_Profile",
        "IPTC",
        "Photoshop",
    )
)

#: Container-layout-derived offset tags that legitimately change when Exif is
#: rewritten into a WebP container. ExifTool reports these as file-absolute offsets,
#: so their values shift whenever the embedded TIFF block starts at a different file
#: position. Ignoring is by tag name because ExifTool may place the same offset tag
#: in different IFDs (e.g. InteropIFD/ExifIFD:OtherImageStart). The referenced data
#: and its length tag are still compared.
IGNORED_LAYOUT_TAG_NAMES = frozenset({
    "thumbnailoffset",
    "otherimagestart",
    "previewimagestart",
    "jpgfromrawstart",
    "previewjxlstart",
    "embeddedjxlstart",
    "idcpreviewstart",
})

#: Kept for compatibility with callers using the original full-key constant.
IGNORED_LAYOUT_FIELDS = frozenset({"ifd1:thumbnailoffset"})

OPTIONAL_TECHNICAL_FILE_TAGS = frozenset(
    tag.casefold()
    for tag in (
        "File:FileType",
        "File:FileTypeExtension",
        "File:MIMEType",
        "File:ExifByteOrder",
        "File:ImageWidth",
        "File:ImageHeight",
        "File:EncodingProcess",
        "File:BitsPerSample",
        "File:ColorComponents",
        "File:YCbCrSubSampling",
    )
)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def parse_image_metadata(json_text: str | None) -> dict[str, Any]:
    """Parses an ExifTool JSON array/object; anything non-object yields ``{}``."""
    result: dict[str, Any] = {}
    if json_text is None or json_text.strip() == "":
        return result
    root = json.loads(json_text, parse_constant=_reject_json_constant)
    if isinstance(root, list):
        if len(root) == 0:
            return result
        obj = root[0]
    else:
        obj = root
    if not isinstance(obj, dict):
        return result
    for key, value in obj.items():
        result[key] = value
    return result


# Alias with the plain C# method name for callers that prefer it.
parse = parse_image_metadata


def group_of(key: str) -> str:
    idx = key.find(":")
    return "" if idx < 0 else key[:idx]


def is_required_field(key: str) -> bool:
    group = group_of(key)
    if group == "":
        return False
    folded = group.casefold()
    if folded in REQUIRED_GROUPS:
        return True
    return folded.startswith("xmp")


def is_non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (list, tuple)):
        return len(value) > 0
    if isinstance(value, dict):
        return len(value) > 0
    return True


def is_ignored_layout_field(key: str) -> bool:
    folded = str(key).casefold()
    if folded in IGNORED_LAYOUT_FIELDS:
        return True
    tag = folded[folded.find(":") + 1:] if ":" in folded else folded
    return tag in IGNORED_LAYOUT_TAG_NAMES


def required_field_keys(source_json: str) -> list[str]:
    source = parse_image_metadata(source_json)
    keys = [
        key
        for key, value in source.items()
        if is_required_field(key) and is_non_empty(value)
        and not is_ignored_layout_field(key)
    ]
    keys.sort()
    return keys


def compare_images(source_json: str, output_json: str,
                   ignored_fields: Iterable[str] | None = None) -> MetadataComparisonResult:
    source = parse_image_metadata(source_json)
    destination = parse_image_metadata(output_json)
    ignored = set(ignored_fields or ())
    missing: list[str] = []
    changed: list[str] = []
    for key, value in source.items():
        if (key in ignored or is_ignored_layout_field(key)
                or not is_required_field(key) or not is_non_empty(value)):
            continue
        if key not in destination or not is_non_empty(destination[key]):
            missing.append(key)
            continue
        if not values_equal(value, destination[key]):
            changed.append(key)
    missing.sort()
    changed.sort()
    return MetadataComparisonResult(
        passed=len(missing) == 0 and len(changed) == 0,
        missing_fields=missing,
        changed_fields=changed,
    )


# Alias with the plain C# method name for callers that prefer it.
compare = compare_images


def find_fields_unsupported_by_webp(source_json: str) -> list[str]:
    """Fields WebP cannot carry: IIM IPTC, Photoshop IRB and the JPEG COM comment."""
    source = parse_image_metadata(source_json)
    result: list[str] = []
    for key, value in source.items():
        if not is_non_empty(value):
            continue
        group = group_of(key)
        if (
            group.casefold() == "iptc"
            or group.casefold() == "photoshop"
            or (
                group.casefold() == "file"
                and key.casefold() == "file:comment"
            )
        ):
            result.append(key)
    result.sort()
    return result


_DECIMAL_MAX = Decimal("79228162514264337593543950335")
_DECIMAL_MIN = -_DECIMAL_MAX


def _kind_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, Decimal)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "other"


def _try_decimal(value: Any) -> Decimal | None:
    """Mimics ``JsonElement.TryGetDecimal`` (false when out of decimal range)."""
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, bool):
        return None
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        number = Decimal(str(value))
    else:
        return None
    if number != number:  # NaN
        return None
    if number > _DECIMAL_MAX or number < _DECIMAL_MIN:
        return None
    return number


def _numbers_equal(a: Any, b: Any) -> bool:
    da = _try_decimal(a)
    db = _try_decimal(b)
    if da is not None and db is not None:
        return da == db
    try:
        fa = float(a)
        fb = float(b)
    except (OverflowError, ValueError):
        return a == b
    if math.isnan(fa) or math.isnan(fb):
        return False
    return abs(fa - fb) <= 1e-12 * max(1.0, abs(fa))


def values_equal(a: Any, b: Any) -> bool:
    """ExifTool value equality: numeric decimal equality, else 1e-12 relative.

    Kinds must match first (``4`` and ``"4"`` are not equal, booleans are not
    numbers, and JSON ``True``/``False`` differ just like in the C# port).
    """
    kind = _kind_of(a)
    if kind != _kind_of(b):
        return False
    if kind == "number":
        return _numbers_equal(a, b)
    if kind == "string":
        return a == b
    if kind == "boolean":
        return a == b
    if kind == "null":
        return True
    if kind == "array":
        if len(a) != len(b):
            return False
        for left, right in zip(a, b):
            if not values_equal(left, right):
                return False
        return True
    if kind == "object":
        if len(a) != len(b):
            return False
        for name, value in a.items():
            if name not in b:
                return False
            if not values_equal(value, b[name]):
                return False
        return True
    return False


# ---------------------------------------------------------------------------
# Video metadata (ffprobe views)
# ---------------------------------------------------------------------------

TECHNICAL_FORMAT_TAGS = frozenset(
    tag.casefold()
    for tag in (
        "encoder",
        "major_brand",
        "minor_version",
        "compatible_brands",
        "vendor_id",
        "encoder_options",
        "mime_type",
    )
)

TECHNICAL_STREAM_TAGS = frozenset(
    tag.casefold() for tag in ("handler_name", "vendor_id", "encoder", "rotate")
)


def _is_blank(value: Any) -> bool:
    return value is None or str(value).strip() == ""


def _try_get_tag(tags: dict[str, str], key: str) -> tuple[bool, Any]:
    if key in tags:
        return True, tags[key]
    folded = key.casefold()
    for other_key, other_value in tags.items():
        if str(other_key).casefold() == folded:
            return True, other_value
    return False, ""


def _parse_date_time(text: Any) -> datetime | None:
    """Best-effort ``DateTimeOffset.TryParse(InvariantCulture, AssumeUniversal)``."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if raw == "":
        return None
    candidate = raw
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    # Python accepts at most 6 fractional digits; .NET accepts up to 7 ticks.
    candidate = re.sub(r"(\.\d{6})\d+", r"\1", candidate)
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        pass
    if parsed is None:
        formats = (
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
            "%Y:%m:%d %H:%M:%S",
            "%Y:%m:%d",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d",
            "%m/%d/%Y %H:%M:%S",
            "%m/%d/%Y",
        )
        for fmt in formats:
            try:
                parsed = datetime.strptime(candidate, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        # DateTimeStyles.AssumeUniversal: a value without an offset is UTC.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def tag_values_equal(key: str, a: str, b: str) -> bool:
    if a == b:
        return True
    folded = key.casefold()
    if "creation_time" in folded or "date" in folded:
        da = _parse_date_time(a)
        db = _parse_date_time(b)
        if da is not None and db is not None:
            return da == db
    return False


def _compare_tags(
    scope: str,
    source_tags: dict[str, str],
    output_tags: dict[str, str],
    ignored: frozenset[str],
    missing: list[str],
    changed: list[str],
) -> None:
    for key, value in source_tags.items():
        if key.casefold() in ignored or _is_blank(value):
            continue
        found, output_value = _try_get_tag(output_tags, key)
        if not found or _is_blank(output_value):
            missing.append(f"{scope}.{key}")
            continue
        if not tag_values_equal(key, value, output_value):
            changed.append(f"{scope}.{key}")


def is_high_bit_depth(video: Any) -> bool:
    pixel_format = (video.pixel_format or "").casefold()
    return (
        video.bit_depth > 8
        or "10le" in pixel_format
        or "10be" in pixel_format
        or "12le" in pixel_format
    )


def compare_videos(source: VideoProbe, output: VideoProbe) -> MetadataComparisonResult:
    missing: list[str] = []
    changed: list[str] = []

    def require(field: str, ok: bool) -> None:
        if not ok:
            changed.append(field)

    def require_color(field: str, source_color: str, output_color: str) -> None:
        if source_color is None or source_color.strip() == "" or source_color == "unknown":
            return
        if source_color.casefold() != (output_color or "").casefold():
            changed.append(field)

    sv = source.primary_video
    ov = output.primary_video
    if sv is None or ov is None:
        missing.append("videoStream")
        return MetadataComparisonResult(False, missing, changed)

    sdw, sdh = display_dimensions(sv.width, sv.height, sv.rotation)
    odw, odh = display_dimensions(ov.width, ov.height, ov.rotation)
    require("video.displayWidth", sdw == odw)
    require("video.displayHeight", sdh == odh)
    require(
        "video.rotation",
        normalize_rotation(sv.rotation) == normalize_rotation(ov.rotation),
    )

    if source.duration_seconds > 0:
        tolerance = max(0.2, source.duration_seconds * 0.005)
        require(
            "format.duration",
            abs(source.duration_seconds - output.duration_seconds) <= tolerance,
        )
    if sv.average_frame_rate is not None and sv.average_frame_rate > 0:
        output_fps = (
            ov.average_frame_rate
            if ov.average_frame_rate is not None
            else ov.real_frame_rate
        )
        require(
            "video.frameRate",
            output_fps is not None
            and output_fps > 0
            and abs(sv.average_frame_rate - output_fps)
            <= max(0.01, sv.average_frame_rate * 0.005),
        )

    require_color("video.colorPrimaries", sv.color_primaries, ov.color_primaries)
    require_color("video.colorTransfer", sv.color_transfer, ov.color_transfer)
    require_color("video.colorSpace", sv.color_space, ov.color_space)
    require_color("video.colorRange", sv.color_range, ov.color_range)
    if sv.has_mastering_display_metadata:
        require("video.masteringDisplayMetadata", ov.has_mastering_display_metadata)
        if ov.has_mastering_display_metadata and sv.mastering_display_metadata:
            require(
                "video.masteringDisplayMetadata.values",
                sv.mastering_display_metadata == ov.mastering_display_metadata,
            )
    if sv.has_content_light_level:
        require("video.contentLightLevel", ov.has_content_light_level)
        if ov.has_content_light_level and sv.content_light_level:
            require(
                "video.contentLightLevel.values",
                sv.content_light_level == ov.content_light_level,
            )
    require("video.bitDepth", not is_high_bit_depth(sv) or is_high_bit_depth(ov))

    # Stream-level tags that describe the video stream itself (language/title/...).
    _compare_tags(
        "video.tags", sv.tags, ov.tags, TECHNICAL_STREAM_TAGS, missing, changed
    )

    if len(source.audio_streams) != len(output.audio_streams):
        changed.append("audio.count")
    audio_count = min(len(source.audio_streams), len(output.audio_streams))
    for i in range(audio_count):
        a = source.audio_streams[i]
        b = output.audio_streams[i]
        require(f"audio[{i}].codec", a.codec_name == b.codec_name)
        require(f"audio[{i}].channels", a.channels == b.channels)
        require(f"audio[{i}].sampleRate", a.sample_rate == b.sample_rate)
        if a.profile:
            require(f"audio[{i}].profile", a.profile == b.profile)
        if a.bit_rate:
            tolerance = max(1, int(a.bit_rate * 0.01))
            require(
                f"audio[{i}].bitRate",
                b.bit_rate is not None and abs(int(a.bit_rate) - int(b.bit_rate)) <= tolerance,
            )
        _compare_tags(
            f"audio[{i}].tags", a.tags, b.tags, TECHNICAL_STREAM_TAGS, missing, changed
        )

    if len(source.subtitle_streams) != len(output.subtitle_streams):
        changed.append("subtitle.count")
    subtitle_count = min(len(source.subtitle_streams), len(output.subtitle_streams))
    for i in range(subtitle_count):
        a = source.subtitle_streams[i]
        b = output.subtitle_streams[i]
        require(f"subtitle[{i}].codec", a.codec_name == b.codec_name)
        _compare_tags(
            f"subtitle[{i}].tags", a.tags, b.tags, TECHNICAL_STREAM_TAGS, missing, changed
        )

    if len(source.chapters) != len(output.chapters):
        changed.append("chapters.count")
    chapter_count = min(len(source.chapters), len(output.chapters))
    for i in range(chapter_count):
        a = source.chapters[i]
        b = output.chapters[i]
        require(f"chapter[{i}].title", a.title == b.title)
        require(f"chapter[{i}].start", abs(a.start_seconds - b.start_seconds) <= 0.15)
        require(f"chapter[{i}].end", abs(a.end_seconds - b.end_seconds) <= 0.15)

    for key, value in source.tags.items():
        if key.casefold() in TECHNICAL_FORMAT_TAGS or _is_blank(value):
            continue
        found, output_value = _try_get_tag(output.tags, key)
        if not found or _is_blank(output_value):
            missing.append(f"format.tags.{key}")
            continue
        if not tag_values_equal(key, value, output_value):
            changed.append(f"format.tags.{key}")

    missing.sort()
    changed.sort()
    return MetadataComparisonResult(
        passed=len(missing) == 0 and len(changed) == 0,
        missing_fields=missing,
        changed_fields=changed,
    )


class ImageMetadataComparer:
    """PascalCase namespace mirroring the C# static class (plus Python names)."""

    RequiredGroups = REQUIRED_GROUPS
    OptionalTechnicalFileTags = OPTIONAL_TECHNICAL_FILE_TAGS

    Parse = staticmethod(parse_image_metadata)
    GroupOf = staticmethod(group_of)
    IsRequiredField = staticmethod(is_required_field)
    IsNonEmpty = staticmethod(is_non_empty)
    RequiredFieldKeys = staticmethod(required_field_keys)
    IsIgnoredLayoutField = staticmethod(is_ignored_layout_field)
    Compare = staticmethod(compare_images)
    FindFieldsUnsupportedByWebp = staticmethod(find_fields_unsupported_by_webp)
    ValuesEqual = staticmethod(values_equal)

    parse = staticmethod(parse_image_metadata)
    group_of = staticmethod(group_of)
    is_required_field = staticmethod(is_required_field)
    is_non_empty = staticmethod(is_non_empty)
    required_field_keys = staticmethod(required_field_keys)
    is_ignored_layout_field = staticmethod(is_ignored_layout_field)
    compare = staticmethod(compare_images)
    find_fields_unsupported_by_webp = staticmethod(find_fields_unsupported_by_webp)
    values_equal = staticmethod(values_equal)


class VideoMetadataComparer:
    """PascalCase namespace mirroring the C# static class (plus Python names)."""

    TechnicalFormatTags = TECHNICAL_FORMAT_TAGS
    TechnicalStreamTags = TECHNICAL_STREAM_TAGS

    Compare = staticmethod(compare_videos)
    IsHighBitDepth = staticmethod(is_high_bit_depth)
    CompareTags = staticmethod(_compare_tags)
    TryGetTag = staticmethod(_try_get_tag)
    TagValuesEqual = staticmethod(tag_values_equal)

    compare = staticmethod(compare_videos)
    is_high_bit_depth = staticmethod(is_high_bit_depth)
    compare_tags = staticmethod(_compare_tags)
    try_get_tag = staticmethod(_try_get_tag)
    tag_values_equal = staticmethod(tag_values_equal)


__all__ = [
    "REQUIRED_GROUPS",
    "IGNORED_LAYOUT_TAG_NAMES",
    "IGNORED_LAYOUT_FIELDS",
    "OPTIONAL_TECHNICAL_FILE_TAGS",
    "TECHNICAL_FORMAT_TAGS",
    "TECHNICAL_STREAM_TAGS",
    "parse_image_metadata",
    "parse",
    "group_of",
    "is_required_field",
    "is_non_empty",
    "required_field_keys",
    "is_ignored_layout_field",
    "compare_images",
    "compare",
    "find_fields_unsupported_by_webp",
    "values_equal",
    "compare_videos",
    "is_high_bit_depth",
    "tag_values_equal",
    "ImageMetadataComparer",
    "VideoMetadataComparer",
]
