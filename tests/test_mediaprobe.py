import json
import subprocess

import pytest

from mediaslim import mediaprobe
from mediaslim.tools import ToolSet, discover_tools


def test_probe_video_uses_single_ffprobe_call(monkeypatch):
    calls = []
    payload = {
        "format": {"format_name": "mp4", "duration": "1.0", "size": "100"},
        "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                     "width": 320, "height": 240, "avg_frame_rate": "25/1",
                     "r_frame_rate": "25/1", "pix_fmt": "yuv420p", "bit_rate": "1000000"}],
        "chapters": [],
        "frames": [{"media_type": "video", "stream_index": 0, "side_data_list": []}],
    }

    class R:
        returncode = 0
        stdout = json.dumps(payload)
        stderr = ""

    def fake_run(cmd, timeout=120.0, **kw):
        calls.append(cmd)
        return R()

    monkeypatch.setattr(mediaprobe, "run_tool", fake_run)
    probe = mediaprobe.probe_video(ToolSet(ffprobe="/bin/ffprobe"), "/tmp/x.mp4")
    assert len(calls) == 1
    assert probe.primary_video.width == 320
    assert "-show_frames" in calls[0] and "-show_streams" in calls[0]


def test_probe_video_keeps_hdr_side_data_when_audio_is_first_stream(tmp_path):
    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("ffmpeg/ffprobe not available")
    if "libx265" not in (subprocess.run(
            [tools.ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True, text=True).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    clip = tmp_path / "hdr-audio-first.mp4"
    r = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "1", "-map", "1:a", "-map", "0:v",
        "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
        "-x265-params",
        "bframes=0:hdr10=1:repeat-headers=1:master-display=G(13250,34500)B(7500,3000)"
        "R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:log-level=error",
        "-c:a", "aac", "-shortest", str(clip),
    ], capture_output=True, text=True)
    if r.returncode != 0 or not clip.exists():
        pytest.skip("ffmpeg build lacks 10-bit x265: " + r.stderr[:200])
    probe = mediaprobe.probe_video(tools, str(clip))
    video = probe.primary_video
    assert video is not None
    assert video.has_mastering_display_metadata is True
    assert video.has_content_light_level is True
    assert video.is_hdr is True


def test_jpeg_quality_estimation_from_quantization_tables():
    import io
    from PIL import Image
    from mediaslim.mediaprobe import (
        estimate_jpeg_quality_from_quantization, probe_image_info,
    )
    im = Image.new("RGB", (32, 32), (120, 130, 140))
    for quality in (50, 75, 90, 95):
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality)
        with Image.open(io.BytesIO(buf.getvalue())) as decoded:
            est = estimate_jpeg_quality_from_quantization(decoded.quantization)
        assert est is not None and abs(est - quality) <= 1
    assert estimate_jpeg_quality_from_quantization(None) is None
    assert estimate_jpeg_quality_from_quantization({}) is None
    import tempfile, os
    fd, path = tempfile.mkstemp(suffix=".jpg")
    try:
        os.close(fd)
        im.save(path, format="JPEG", quality=80)
        info = probe_image_info(path)
        assert info.width == 32 and info.height == 32 and info.mode == "RGB"
        assert info.jpeg_quality is not None and abs(info.jpeg_quality - 80) <= 2
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def test_packet_sample_intervals_start_plus_middle_and_budget():
    segs, total = mediaprobe.packet_sample_intervals(30.0)
    assert segs == [(0.0, 30.0)] and total == 30.0
    segs, total = mediaprobe.packet_sample_intervals(3600.0)
    assert total == mediaprobe.PACKET_ESTIMATE_MAX_SECONDS
    assert segs == [(0.0, 30.0), (1785.0, 30.0)]
    assert mediaprobe.packet_read_intervals(3600.0) == "0.000%+30.000,49.583%+30.000"


def test_probe_video_uses_sampled_packet_estimate_when_stream_bitrate_missing(monkeypatch):
    calls = []
    payload = {
        "format": {"format_name": "matroska,webm", "duration": "120.0", "size": "100"},
        "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                     "width": 1920, "height": 1080, "avg_frame_rate": "30/1",
                     "r_frame_rate": "30/1", "pix_fmt": "yuv420p"}],
        "chapters": [],
        "frames": [{"media_type": "video", "stream_index": 0, "side_data_list": []}],
    }

    class R:
        def __init__(self, stdout):
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ""

    def fake_run(cmd, timeout=120.0, **kw):
        calls.append(cmd)
        if "-show_packets" in cmd or "packet=size" in cmd:
            return R("100000\n" * 12)  # 1.2 MB over 60 sampled seconds => 160 kbps
        if "-show_entries" in cmd and "packet=size" in cmd:
            return R("100000\n" * 12)
        return R(json.dumps(payload))

    monkeypatch.setattr(mediaprobe, "run_tool", fake_run)
    probe = mediaprobe.probe_video(ToolSet(ffprobe="/bin/ffprobe"), "/tmp/x.mkv")
    assert len(calls) == 2
    assert any("packet=size" in c for c in calls[1])
    assert any("-read_intervals" in c for c in calls[1])
    assert probe.primary_video.packet_bit_rate == 160000
    sig = mediaprobe.video_quality_signals(probe)
    assert sig.bitrate_source.value == "PACKET_ESTIMATE"
    assert sig.video_bitrate_bps == 160000


def test_real_mkv_without_stream_bitrate_uses_packet_estimate(tmp_path):
    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("external tools not available")
    clip = tmp_path / "clip.mkv"
    r = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
        "-i", "testsrc2=size=320x240:rate=25", "-t", "1", "-c:v", "libx264",
        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip),
    ], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    probe = mediaprobe.probe_video(tools, str(clip))
    v = probe.primary_video
    assert v is not None and not v.bit_rate
    assert v.packet_bit_rate and v.packet_bit_rate > 0
    sig = mediaprobe.video_quality_signals(probe)
    assert sig.bitrate_source.value == "PACKET_ESTIMATE"
    assert sig.video_bitrate_bps == v.packet_bit_rate
