import json
import os
import shutil
import subprocess
import random
import pytest
from mediaslim.app_paths import AppPaths
from mediaslim.platforms import create_filesystem
from mediaslim.sample import (_choose_segment, _sample_video_seconds,
                              cleanup_sample_cache, create_sample,
                              load_sample, sample_file_path)
from mediaslim.tools import discover_tools


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    return tools


def _make_jpeg(tools, path, size="640x480"):
    subprocess.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"testsrc2=size={size}:rate=1", "-frames:v", "1", "-q:v", "2", str(path)],
                   check=True)


def test_choose_segment_limits_preview_duration():
    assert _choose_segment(8.0, random.Random(0)) == (0.0, 8.0)
    start, length = _choose_segment(120.0, random.Random(0))
    assert length == 10.0 and 0.0 <= start <= 110.0
    start, length = _choose_segment(12.0, random.Random(0))
    assert length == 10.0 and 0.0 <= start <= 2.0


def test_sample_video_seconds_adapts_to_resolution():
    from mediaslim.core.models import VideoProbe, VideoStreamInfo
    def probe(w, h, fps):
        return VideoProbe(video_streams=[VideoStreamInfo(
            width=w, height=h, average_frame_rate=fps, real_frame_rate=fps)])
    assert _sample_video_seconds(probe(1280, 720, 30.0)) == 10.0
    assert _sample_video_seconds(probe(1920, 1080, 30.0)) < 5.0
    assert _sample_video_seconds(probe(3840, 2160, 60.0)) == 2.0


def test_image_sample_selects_top5_largest_without_touching_source(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    sizes = ["320x240", "400x300", "480x360", "560x420", "640x480", "800x600"]
    for i, size in enumerate(sizes):
        _make_jpeg(tools, source / f"p{i}.jpg", size)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    fs = create_filesystem()
    result = create_sample(paths, fs, tools, str(source), "image", "general", None, True)
    expected = [p.name for p in sorted(source.glob("*.jpg"),
                                        key=lambda p: (-p.stat().st_size, p.name))[:5]]
    assert [it.relative_path for it in result.items] == expected
    assert all(it.kind == "image" and it.output_size > 0 for it in result.items)
    assert not list(source.glob("*.webp")) and not (source / "file-fp.db").exists()
    assert os.path.isdir(os.path.join(paths.root, "samples", result.id))
    loaded = load_sample(paths, result.id)
    assert [it.relative_path for it in loaded.items] == expected
    assert sample_file_path(paths, result.id, result.items[0].converted_preview).endswith(result.items[0].converted_preview)
    with pytest.raises(ValueError):
        sample_file_path(paths, result.id, "../outside")


def test_video_sample_uses_one_largest_video_and_creates_frames(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run([tools.ffmpeg, "-hide_banner", "-encoders"],
                                        capture_output=True, text=True).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"; source.mkdir()
    for name, size in (("small.mp4", "160x120"), ("big.mp4", "320x240")):
        r = subprocess.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            str(source / name)], capture_output=True, text=True)
        if r.returncode != 0:
            pytest.skip("fixture encode failed: " + r.stderr[:200])
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "general", None, True)
    assert len(result.items) == 1
    item = result.items[0]
    assert item.relative_path == "big.mp4" and item.kind == "video"
    assert item.segment_start == 0.0 and item.segment_end > 0
    assert os.path.isfile(sample_file_path(paths, result.id, item.original_preview))
    assert os.path.isfile(sample_file_path(paths, result.id, item.converted_preview))
    assert item.frames and all(
        os.path.isfile(sample_file_path(paths, result.id, f["original"])) and
        os.path.isfile(sample_file_path(paths, result.id, f["converted"]))
        for f in item.frames
    )
    assert not (source / "file-fp.db").exists()
    assert (source / "big.mp4").exists()


def test_image_sample_attempt_limit_does_not_count_conflicts(tmp_path, monkeypatch):
    from PIL import Image
    import mediaslim.sample as sample_mod
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    Image.effect_noise((640, 480), 60).convert("RGB").save(source / "big.jpg", "JPEG", quality=85)
    Image.new("RGB", (320, 240), (10, 20, 30)).save(source / "small.jpg", "JPEG", quality=85)
    (source / "big.webp").write_bytes(b"existing")
    monkeypatch.setattr(sample_mod, "SAMPLE_IMAGE_ATTEMPT_LIMIT", 1)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "image",
                           "general", None, True)
    assert [it.relative_path for it in result.items] == ["small.jpg"]


def test_new_sample_cleans_previous_cache(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    first = create_sample(paths, create_filesystem(), tools, str(source), "image")
    second = create_sample(paths, create_filesystem(), tools, str(source), "image")
    assert not os.path.exists(os.path.join(paths.root, "samples", first.id))
    assert os.path.isdir(os.path.join(paths.root, "samples", second.id))
    cleanup_sample_cache(paths)
    assert not os.path.exists(os.path.join(paths.root, "samples", second.id))


def test_lossless_sample_skips_non_sampleable_silently_and_picks_next(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    from PIL import Image
    Image.new("I;16", (64, 64), 1000).save(source / "deep.png", "PNG")
    Image.new("RGB", (640, 480), (20, 60, 120)).save(source / "low.jpg", "JPEG", quality=70)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "image",
                           "lossless", None, True)
    assert [it.relative_path for it in result.items] == ["low.jpg"]
    assert not any("跳过" in w or "deep.png" in w for w in result.warnings)

def test_video_sample_hardware_falls_back_to_software_for_unsupported_source(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    from mediaslim.hardware import HardwareCapability
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run([tools.ffmpeg, "-hide_banner", "-encoders"],
                                        capture_output=True, text=True).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"; source.mkdir()
    r = subprocess.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
                        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        str(source / "clip.mp4")], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    cap = HardwareCapability(
        platform="macos", available=True, backend="videotoolbox",
        encoder_name="hevc_videotoolbox", decoder_name="videotoolbox",
        hwaccel="videotoolbox", gpu_name="Apple M2", reason="",
        conversion_ready=True, encode_ready=True,
    )
    monkeypatch.setattr(sample_mod.hardware, "detect_hardware", lambda t: cap)
    monkeypatch.setattr(
        sample_mod.hardware, "video_source_skip_reason",
        lambda probe: ("HARDWARE_HDR_UNSUPPORTED", "硬件加速跳过 HDR 视频"),
    )
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "general", None, True, video_encoder="hardware")
    assert result.video_encoder == "software"
    assert result.hardware_backend == ""
    assert any("改用软件 x265 预览" in w for w in result.warnings)
    assert result.items and result.items[0].output_size > 0


def test_video_sample_uses_hardware_encoder_when_available(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run([tools.ffmpeg, "-hide_banner", "-encoders"],
                                        capture_output=True, text=True).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    import mediaslim.hardware as hw
    hw.clear_hardware_cache()
    cap = hw.detect_hardware(tools)
    if not (cap.available and cap.conversion_ready and cap.encode_ready and cap.hwaccel):
        pytest.skip("hardware acceleration unavailable: " + (cap.reason or "not ready"))
    source = tmp_path / "src"; source.mkdir()
    r = subprocess.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
                        "-t", "1", "-c:v", "libx264", "-b:v", "2M", "-pix_fmt", "yuv420p",
                        str(source / "clip.mp4")], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "general", None, True, video_encoder="hardware")
    assert result.video_encoder == "hardware"
    assert result.hardware_backend == cap.backend
    assert result.hardware_gpu == cap.gpu_name
    assert result.items and result.items[0].output_size > 0
    assert not any("改用软件 x265 预览" in w for w in result.warnings)
