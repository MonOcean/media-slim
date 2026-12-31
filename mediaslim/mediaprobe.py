"""Image/video metadata probing.

Image dimensions come from Pillow headers. Video structure comes from ffprobe JSON and is
parsed into the same typed model the metadata comparer uses.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .core.models import (
    AudioStreamInfo, BitrateSource, ChapterInfo, SubtitleStreamInfo, VideoProbe,
    VideoQualitySignals, VideoStreamInfo,
)
from .tools import ToolSet, run_tool


class ProbeError(RuntimeError):
    pass


#: Packet sampling for BitrateSource.PACKET_ESTIMATE: start + middle segments,
#: total sampled duration capped at this many seconds.
PACKET_ESTIMATE_MAX_SECONDS = 60.0


def packet_sample_intervals(duration: float,
                            max_seconds: float = PACKET_ESTIMATE_MAX_SECONDS
                            ) -> tuple[list[tuple[float, float]], float]:
    """Return (segments [(start_sec, length_sec)], total_seconds) for sampling.

    Short videos are sampled in full; longer videos sample the beginning and the
    middle, each with half of the budget, so total duration never exceeds
    ``max_seconds``.
    """
    duration = max(0.0, float(duration))
    budget = max(0.0, float(max_seconds))
    if duration <= 0 or budget <= 0:
        return [], 0.0
    if duration <= budget:
        return [(0.0, duration)], duration
    segment = budget / 2.0
    middle_start = max(0.0, duration / 2.0 - segment / 2.0)
    return [(0.0, segment), (middle_start, segment)], budget


def packet_read_intervals(duration: float,
                          max_seconds: float = PACKET_ESTIMATE_MAX_SECONDS) -> str:
    segments, _total = packet_sample_intervals(duration, max_seconds)
    parts = []
    for start, length in segments:
        start_pct = 100.0 * start / duration if duration > 0 else 0.0
        parts.append(f"{start_pct:.3f}%+{length:.3f}")
    return ",".join(parts)


def estimate_video_bitrate_from_packets(tools: ToolSet, path: str, duration: float,
                                        timeout: float = 180.0) -> int | None:
    """Estimate average video-stream bitrate by sampling packet sizes."""
    if not tools.ffprobe or duration <= 0:
        return None
    intervals = packet_read_intervals(duration)
    segments, total_seconds = packet_sample_intervals(duration)
    if not intervals or total_seconds <= 0:
        return None
    r = run_tool([
        tools.ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=size", "-of", "csv=p=0",
        "-read_intervals", intervals, "--", path,
    ], timeout)
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    total_bytes = 0
    for line in r.stdout.splitlines():
        value = line.strip().split(",")[0].strip()
        if value.isdigit():
            total_bytes += int(value)
    if total_bytes <= 0:
        return None
    return int(round(total_bytes * 8.0 / total_seconds))


# IJG Annex K luminance quantization table (natural order, matches Pillow's
# Image.quantization[0]).
_IJG_LUMA_QTABLE = (
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
)
_IJG_LUMA_SUM = float(sum(_IJG_LUMA_QTABLE))


@dataclass
class ImageInfo:
    width: int
    height: int
    format: str = ""
    animated: bool = False
    mode: str = ""
    jpeg_quality: int | None = None


def image_detail_score(path: str) -> float:
    """Block detail energy (75th percentile) used by the calibrated lossless table.

    Computed with Pillow only: JPEG draft decode then thumbnail to <=1024px,
    grayscale high-pass against GaussianBlur(1px), squared residual averaged over
    16x16 blocks, then the 75th percentile block value. Calibrated on 184
    public/synthetic originals (1152 JPEG source samples).
    """
    try:
        from PIL import Image, ImageChops, ImageFilter, ImageMath
        with Image.open(path) as im:
            if im.format == "JPEG":
                im.draft("RGB", (1024, 1024))
            im.load()
            gray = im.convert("L")
        if max(gray.size) > 1024:
            gray.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        blur = gray.filter(ImageFilter.GaussianBlur(radius=1))
        diff = ImageChops.difference(gray, blur)
        squared = None
        if hasattr(ImageMath, "lambda_eval"):
            try:
                squared = ImageMath.lambda_eval(
                    lambda args: args["a"] * args["a"], a=diff
                )
            except Exception:
                squared = None
        if squared is None:
            squared = ImageMath.eval("a*a", a=diff)
        reduced = squared.reduce(16)
        values = list(
            reduced.get_flattened_data()
            if hasattr(reduced, "get_flattened_data")
            else reduced.getdata()
        )
        if not values:
            return 0.0
        values.sort()
        return float(values[min(len(values) - 1, int(len(values) * 0.75))])
    except Exception as exc:
        raise ProbeError(str(exc)) from exc


def estimate_jpeg_quality_from_quantization(qtables: Any) -> int | None:
    """Estimate the IJG JPEG quality from Pillow's quantization tables."""
    if not isinstance(qtables, dict) or not qtables:
        return None
    table = qtables.get(0)
    if table is None:
        try:
            table = next(iter(qtables.values()))
        except StopIteration:
            return None
    try:
        values = [float(v) for v in table]
    except (TypeError, ValueError):
        return None
    if len(values) < 64:
        return None
    scale = 100.0 * sum(values[:64]) / _IJG_LUMA_SUM
    if scale <= 0:
        return 100
    if scale <= 100.0:
        quality = (200.0 - scale) / 2.0
    else:
        quality = 5000.0 / scale
    return max(1, min(100, int(round(quality))))


def probe_image_info(path: str) -> ImageInfo:
    """Read dimensions, format, animation, pixel mode and JPEG quality estimate."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            fmt = im.format or ""
            jpeg_quality = None
            if fmt.upper() == "JPEG":
                jpeg_quality = estimate_jpeg_quality_from_quantization(
                    getattr(im, "quantization", None)
                )
            return ImageInfo(
                width=int(im.width), height=int(im.height), format=fmt,
                animated=bool(getattr(im, "is_animated", False)),
                mode=str(im.mode or ""), jpeg_quality=jpeg_quality,
            )
    except Exception as exc:  # Pillow raises many image-specific types
        raise ProbeError(str(exc)) from exc


def probe_image_size(path: str) -> tuple[int, int, str, bool]:
    """Return (width, height, pillow_format, is_animated) from image headers."""
    info = probe_image_info(path)
    return info.width, info.height, info.format, info.animated


def _as_int(v: Any) -> int:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(str(v))
    except (TypeError, ValueError):
        return 0


def _as_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _as_bitrate(v: Any) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = int(float(v))
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _rate(text: Any) -> float | None:
    if not text:
        return None
    if isinstance(text, (int, float)):
        return float(text) if text > 0 else None
    s = str(text)
    if "/" in s:
        n, _, d = s.partition("/")
        try:
            nf, df = float(n), float(d)
            return nf / df if df and nf / df > 0 else None
        except ValueError:
            return None
    try:
        f = float(s)
        return f if f > 0 else None
    except ValueError:
        return None


def _tags(obj: dict) -> dict[str, str]:
    tags = obj.get("tags") if isinstance(obj, dict) else None
    if not isinstance(tags, dict):
        return {}
    return {str(k): (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)) for k, v in tags.items()}


def _guess_bit_depth(pix_fmt: str) -> int:
    m = re.search(r"(?:p|le|be)(9|10|12|14|16)", pix_fmt or "")
    return int(m.group(1)) if m else 8


def _parse_video_stream(s: dict) -> VideoStreamInfo:
    tags = _tags(s)
    rotation = 0
    mastering = False
    cll = False
    dv = (s.get("codec_tag_string") or "").lower() in {"dvh1", "dvhe", "dva1", "dvav"}
    mastering_raw = ""
    cll_raw = ""
    sides = s.get("side_data_list") or []
    if isinstance(sides, list):
        for side in sides:
            if not isinstance(side, dict):
                continue
            typ = str(side.get("side_data_type", ""))
            if isinstance(side.get("rotation"), (int, float)):
                rotation = int(round(float(side["rotation"])))
            if "mastering display" in typ.lower():
                mastering = True
                if not mastering_raw:
                    mastering_raw = json.dumps(side, ensure_ascii=False, sort_keys=True)
            if "content light level" in typ.lower():
                cll = True
                if not cll_raw:
                    cll_raw = json.dumps(side, ensure_ascii=False, sort_keys=True)
            if "DOVI" in typ.upper():
                dv = True
    if rotation == 0:
        for key, val in tags.items():
            if key.lower() == "rotate":
                try:
                    rotation = int(val)
                except ValueError:
                    pass
    pix_fmt = str(s.get("pix_fmt") or "")
    bits = _as_int(s.get("bits_per_raw_sample"))
    if bits <= 0:
        bits = _guess_bit_depth(pix_fmt)
    return VideoStreamInfo(
        index=_as_int(s.get("index")), codec_name=str(s.get("codec_name") or ""),
        codec_tag=str(s.get("codec_tag_string") or ""), profile=str(s.get("profile") or ""),
        width=_as_int(s.get("width")), height=_as_int(s.get("height")), pixel_format=pix_fmt,
        average_frame_rate=_rate(s.get("avg_frame_rate")), real_frame_rate=_rate(s.get("r_frame_rate")),
        duration_seconds=_as_float(s.get("duration")), bit_rate=_as_bitrate(s.get("bit_rate")),
        bit_depth=bits, rotation=rotation,
        color_primaries=str(s.get("color_primaries") or ""), color_transfer=str(s.get("color_transfer") or ""),
        color_space=str(s.get("color_space") or ""), color_range=str(s.get("color_range") or ""),
        has_mastering_display_metadata=mastering, has_content_light_level=cll,
        mastering_display_metadata=mastering_raw, content_light_level=cll_raw,
        is_dolby_vision=dv, tags=tags,
    )


def parse_video_probe(data: dict, frame_data: dict | None = None) -> VideoProbe:
    fmt = data.get("format") if isinstance(data, dict) else {}
    fmt = fmt if isinstance(fmt, dict) else {}
    streams = data.get("streams") if isinstance(data.get("streams"), list) else []
    videos: list[VideoStreamInfo] = []
    audios: list[AudioStreamInfo] = []
    subtitles: list[SubtitleStreamInfo] = []
    attachments = 0
    data_count = 0
    for s in streams:
        if not isinstance(s, dict):
            continue
        ctype = s.get("codec_type")
        if ctype == "video":
            disp = s.get("disposition") or {}
            if isinstance(disp, dict) and int(disp.get("attached_pic") or 0) != 0:
                data_count += 1
                continue
            videos.append(_parse_video_stream(s))
        elif ctype == "audio":
            audios.append(AudioStreamInfo(
                index=_as_int(s.get("index")), codec_name=str(s.get("codec_name") or ""),
                info_tag=str(s.get("codec_tag_string") or ""), channels=_as_int(s.get("channels")),
                sample_rate=_as_int(s.get("sample_rate")),
                duration_seconds=_as_float(s.get("duration")), tags=_tags(s),
                profile=str(s.get("profile") or ""),
                bit_rate=_as_bitrate(s.get("bit_rate")),
            ))
        elif ctype == "subtitle":
            subtitles.append(SubtitleStreamInfo(
                index=_as_int(s.get("index")), codec_name=str(s.get("codec_name") or ""),
                tags=_tags(s),
            ))
        elif ctype == "attachment":
            attachments += 1
        elif ctype:
            data_count += 1

    chapters: list[ChapterInfo] = []
    for c in (data.get("chapters") or []):
        if isinstance(c, dict):
            tags = _tags(c)
            chapters.append(ChapterInfo(
                start_seconds=_as_float(c.get("start_time")) or 0.0,
                end_seconds=_as_float(c.get("end_time")) or 0.0,
                title=tags.get("title", ""),
            ))

    duration = _as_float(fmt.get("duration")) or 0.0
    if duration <= 0:
        duration = max((v.duration_seconds or 0.0 for v in videos), default=0.0)
    probe = VideoProbe(
        format_name=str(fmt.get("format_name") or ""), size_bytes=_as_int(fmt.get("size")),
        duration_seconds=duration, total_bit_rate=_as_bitrate(fmt.get("bit_rate")),
        video_streams=videos, audio_streams=audios, subtitle_streams=subtitles,
        chapters=chapters, attachment_stream_count=attachments, data_stream_count=data_count,
        tags=_tags(fmt),
    )
    if frame_data and videos:
        frames = frame_data.get("frames") or []
        frame = None
        if isinstance(frames, list):
            primary_index = videos[0].index
            for candidate in frames:
                if isinstance(candidate, dict) and candidate.get("stream_index") == primary_index:
                    frame = candidate
                    break
            if (frame is None and frames and isinstance(frames[0], dict)
                    and "stream_index" not in frames[0]
                    and frames[0].get("media_type") == "video"):
                frame = frames[0]
        if frame is not None:
            mastering = ""
            cll = ""
            dv = videos[0].is_dolby_vision
            sides = frame.get("side_data_list") or []
            for side in sides if isinstance(sides, list) else []:
                if not isinstance(side, dict):
                    continue
                typ = str(side.get("side_data_type", ""))
                if "mastering display" in typ.lower():
                    mastering = json.dumps(side, ensure_ascii=False, sort_keys=True)
                elif "content light level" in typ.lower():
                    cll = json.dumps(side, ensure_ascii=False, sort_keys=True)
                elif "DOVI" in typ.upper():
                    dv = True
            v0 = videos[0]
            videos[0] = VideoStreamInfo(
                index=v0.index, codec_name=v0.codec_name, codec_tag=v0.codec_tag, profile=v0.profile,
                width=v0.width, height=v0.height, pixel_format=v0.pixel_format,
                average_frame_rate=v0.average_frame_rate, real_frame_rate=v0.real_frame_rate,
                duration_seconds=v0.duration_seconds, bit_rate=v0.bit_rate, bit_depth=v0.bit_depth,
                rotation=v0.rotation, color_primaries=v0.color_primaries, color_transfer=v0.color_transfer,
                color_space=v0.color_space, color_range=v0.color_range,
                has_mastering_display_metadata=bool(mastering) or v0.has_mastering_display_metadata,
                has_content_light_level=bool(cll) or v0.has_content_light_level,
                mastering_display_metadata=mastering or v0.mastering_display_metadata,
                content_light_level=cll or v0.content_light_level, is_dolby_vision=dv, tags=v0.tags,
            )
    return probe


def _primary_video_indices(data: dict) -> list:
    streams = data.get("streams") if isinstance(data, dict) else None
    indices = []
    if isinstance(streams, list):
        for stream in streams:
            if not isinstance(stream, dict) or stream.get("codec_type") != "video":
                continue
            disp = stream.get("disposition") or {}
            if isinstance(disp, dict) and int(disp.get("attached_pic") or 0) != 0:
                continue
            if stream.get("index") is not None:
                indices.append(stream.get("index"))
    return indices


def probe_video(tools: ToolSet, path: str) -> VideoProbe:
    if not tools.ffprobe:
        raise ProbeError("缺少 ffprobe")
    r = run_tool([tools.ffprobe, "-v", "error", "-print_format", "json", "-show_format",
                  "-show_streams", "-show_chapters", "-read_intervals", "%+#1",
                  "-show_frames", "--", path], 120)
    if r.returncode != 0:
        raise ProbeError(f"ffprobe failed: {(r.stderr or r.stdout or '').strip()[:800]}")
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe JSON 无法解析：{exc}") from exc
    frame_data = data
    video_indices = _primary_video_indices(data)
    if video_indices:
        primary_index = video_indices[0]
        frames = data.get("frames") if isinstance(data, dict) else None
        has_primary = isinstance(frames, list) and any(
            isinstance(f, dict) and f.get("stream_index") == primary_index for f in frames
        )
        if not has_primary:
            fr = run_tool([tools.ffprobe, "-v", "error", "-select_streams", "v:0",
                           "-read_intervals", "%+#1", "-show_frames",
                           "-print_format", "json", "--", path], 120)
            if fr.returncode == 0 and fr.stdout:
                try:
                    candidate = json.loads(fr.stdout)
                    if isinstance(candidate, dict):
                        frame_data = candidate
                except json.JSONDecodeError:
                    frame_data = data
    probe = parse_video_probe(data, frame_data)
    v = probe.primary_video
    if v is not None and not (v.bit_rate and v.bit_rate > 0) and probe.duration_seconds > 0:
        try:
            estimated = estimate_video_bitrate_from_packets(tools, path, probe.duration_seconds)
        except Exception:
            estimated = None
        if estimated and estimated > 0:
            v.packet_bit_rate = estimated
    return probe


def probe_video_basic(tools: ToolSet, path: str) -> VideoProbe:
    """Streams/format only probe for feature extraction.

    Skips first-frame side data and the packet-bitrate fallback, which are needed
    for quality/encoding decisions but not for duplicate feature dimensions,
    rotation and duration.
    """
    if not tools.ffprobe:
        raise ProbeError("缺少 ffprobe")
    r = run_tool([tools.ffprobe, "-v", "error", "-print_format", "json",
                  "-show_format", "-show_streams", "--", path], 120)
    if r.returncode != 0:
        raise ProbeError(f"ffprobe failed: {(r.stderr or r.stdout or '').strip()[:800]}")
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe JSON 无法解析：{exc}") from exc
    if not isinstance(data, dict):
        raise ProbeError("ffprobe JSON 不是对象")
    return parse_video_probe(data, None)


def video_quality_signals(probe: VideoProbe) -> VideoQualitySignals:
    v = probe.primary_video
    if v is None:
        raise ProbeError("视频没有视频流")
    fps = v.average_frame_rate if (v.average_frame_rate or 0) > 0 else None
    source = BitrateSource.NONE
    video_bps = None
    if v.bit_rate and v.bit_rate > 0 and fps:
        source = BitrateSource.STREAM
        video_bps = v.bit_rate
    elif v.packet_bit_rate and v.packet_bit_rate > 0 and fps:
        source = BitrateSource.PACKET_ESTIMATE
        video_bps = v.packet_bit_rate
    return VideoQualitySignals(
        width=v.width, height=v.height, rotation=v.rotation, average_frame_rate=v.average_frame_rate,
        bitrate_source=source, video_bitrate_bps=video_bps,
        total_bitrate_bps=probe.total_bit_rate if probe.total_bit_rate and probe.total_bit_rate > 0 else None,
    )
