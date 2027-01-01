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


def _make_sample_video(tools, root, name="clip.mp4"):
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
         "-t", "1", "-c:v", "libx264", "-b:v", "2M", "-pix_fmt", "yuv420p",
         str(root / name)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])


def _require_x265(tools):
    if "libx265" not in (subprocess.run([tools.ffmpeg, "-hide_banner", "-encoders"],
                                        capture_output=True, text=True).stdout or ""):
        pytest.skip("ffmpeg has no libx265")


def _fake_sample_decision(**overrides):
    import dataclasses
    import mediaslim.video_quality as vq
    base = vq.VideoTargetDecision(
        backend="x265",
        mode="crf",
        value=30,
        canonical_crf=30,
        x265_preset="fast",
        target_mode="general",
        used_metric="vmaf",
        mean_threshold=93.0,
        min_window_threshold=91.0,
        metrics=vq.PreviewMetrics(
            metric="vmaf", mean=94.0, min_window=92.0, frames=25, fps=25.0,
        ),
        predicted_output_bytes=1200,
        predicted_saving_ratio=0.4,
        min_saving_ratio=0.1,
        estimate_is_estimate=True,
        estimate_note=vq.ESTIMATE_NOTE,
        reason=(
            "选中 x265 crf=30（canonical_crf=30）：VMAF 均值 94.000 ≥ 93，"
            "1s 窗最低 92.000 ≥ 91；预估节省 40.0%（估算值，可能有误差）"
        ),
    )
    return dataclasses.replace(base, **overrides)


def test_video_sample_adaptive_selection_persists_reason_and_metrics(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "src"; source.mkdir()
    _make_sample_video(tools, source)
    calls = []
    decision = _fake_sample_decision()

    def fake_select(tools_arg, source_path, probe, **kwargs):
        calls.append({"tools": tools_arg, "source_path": source_path,
                      "probe": probe, **kwargs})
        return decision

    monkeypatch.setattr(sample_mod.video_quality, "select_video_target", fake_select)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "general", None, True)
    item = result.items[0]
    assert len(calls) == 1
    call = calls[0]
    assert call["source_path"].endswith("video-original.mp4")
    assert call["target_mode"] == "general"
    assert call["backend"] == "x265"
    assert call["x265_preset"] == "fast"
    assert result.x265_preset == "fast"
    assert call["nvenc_tune"] is None and call["hwaccel"] is None
    assert call["min_saving_ratio"] == pytest.approx(0.10)
    assert call["cancel_check"] is None
    assert call["allow_fallback"] is True
    assert call["per_candidate_timeout"] == sample_mod.SAMPLE_VIDEO_PREVIEW_PER_CANDIDATE_TIMEOUT
    assert call["total_budget"] == sample_mod.SAMPLE_VIDEO_PREVIEW_TOTAL_BUDGET
    assert call["source_size_bytes"] == os.path.getsize(call["source_path"])

    assert item.effective == 30
    assert item.selection_target_mode == "general"
    assert item.selection_backend == "x265"
    assert item.selection_mode == "crf"
    assert item.selection_value == 30
    assert item.selection_canonical_crf == 30
    assert item.selection_metric == "vmaf"
    assert item.selection_metric_mean == pytest.approx(94.0)
    assert item.selection_metric_min_window == pytest.approx(92.0)
    assert item.selection_mean_threshold == pytest.approx(93.0)
    assert item.selection_min_window_threshold == pytest.approx(91.0)
    assert item.selection_predicted_output_bytes == 1200
    assert item.selection_predicted_saving_ratio == pytest.approx(0.4)
    assert "估算值" in item.selection_estimate_note
    assert "选中 x265 crf=30" in item.selection_reason
    assert item.selection_fallback is False
    assert item.output_size > 0
    loaded = load_sample(paths, result.id)
    assert loaded.items[0].selection_reason == item.selection_reason
    assert loaded.items[0].selection_metric == "vmaf"
    assert loaded.items[0].selection_canonical_crf == 30


@pytest.mark.parametrize(
    "preset, baseline, adaptive, expected_effective",
    [
        ("low_quality", None, True, 27),
        ("custom", 35, True, 35),
        ("general", None, False, 24),
    ],
)
def test_video_sample_fixed_presets_and_adaptive_off_keep_baseline(
    tmp_path, monkeypatch, preset, baseline, adaptive, expected_effective
):
    import mediaslim.sample as sample_mod
    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "src"; source.mkdir()
    _make_sample_video(tools, source)

    def fail_select(*args, **kwargs):
        raise AssertionError("fixed baseline must not run sample preview selection")

    monkeypatch.setattr(sample_mod.video_quality, "select_video_target", fail_select)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           preset, baseline, adaptive)
    item = result.items[0]
    assert item.effective == expected_effective
    assert item.output_size > 0
    assert item.selection_reason == ""
    assert item.selection_target_mode == ""
    assert item.selection_mode == ""
    assert item.selection_metric == ""
    assert item.selection_fallback is False


def test_video_sample_selector_fallback_keeps_baseline_and_warns(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    import mediaslim.video_quality as vq
    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "src"; source.mkdir()
    _make_sample_video(tools, source)
    fallback = vq.VideoTargetDecision(
        backend="x265",
        target_mode="general",
        fallback=True,
        fallback_reason="timeout",
        failed_reason="视频预览工具执行超时（超过 25 秒）",
        reason="视频预览工具执行超时（超过 25 秒）",
    )
    monkeypatch.setattr(
        sample_mod.video_quality, "select_video_target", lambda *a, **k: fallback
    )
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "general", None, True)
    item = result.items[0]
    assert item.effective == 24
    assert item.selection_fallback is True
    assert item.selection_fallback_reason == "timeout"
    assert "回退" in item.selection_reason and "超时" in item.selection_reason
    assert item.output_size > 0
    assert any("试编码回退" in w and "超时" in w for w in result.warnings)


def test_video_sample_hardware_selection_uses_hardware_backend_and_native_params(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    import mediaslim.hardware as hw
    tools = _tools_or_skip()
    _require_x265(tools)
    hw.clear_hardware_cache()
    cap = hw.detect_hardware(tools)
    if not (cap.available and cap.conversion_ready and cap.encode_ready and cap.hwaccel):
        pytest.skip("hardware acceleration unavailable: " + (cap.reason or "not ready"))
    source = tmp_path / "src"; source.mkdir()
    _make_sample_video(tools, source, "clip.mp4")
    backend = cap.backend or ""
    native_mode = "cq" if backend == "nvenc" else "q:v"
    native_value = 35 if backend == "nvenc" else 50
    calls = []
    decision = _fake_sample_decision(
        backend=backend,
        mode=native_mode,
        value=native_value,
        canonical_crf=30,
        x265_preset="",
        nvenc_tune="hq" if backend == "nvenc" else None,
    )

    def fake_select(tools_arg, source_path, probe, **kwargs):
        calls.append(kwargs)
        return decision

    monkeypatch.setattr(sample_mod.video_quality, "select_video_target", fake_select)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "general", None, True, video_encoder="hardware")
    item = result.items[0]
    assert result.video_encoder == "hardware"
    assert result.hardware_backend == cap.backend
    assert len(calls) == 1
    assert calls[0]["backend"] == backend
    assert calls[0]["hwaccel"] == cap.hwaccel
    assert calls[0]["x265_preset"] is None
    assert calls[0]["nvenc_tune"] == ("hq" if backend == "nvenc" else None)
    assert item.effective == 30
    assert item.selection_backend == backend
    assert item.selection_mode == native_mode
    assert item.selection_value == native_value
    assert item.selection_fallback is False
    assert item.output_size > 0
    assert not any("改用软件 x265 预览" in w for w in result.warnings)


def test_video_sample_cancel_check_propagates_and_cleans_sample_dir(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "src"
    source.mkdir()
    _make_sample_video(tools, source)
    cancelled = {"flag": False}
    calls = []

    def fake_select(tools_arg, source_path, probe, **kwargs):
        calls.append(kwargs)
        cancel_check = kwargs.get("cancel_check")
        assert callable(cancel_check)
        cancelled["flag"] = True
        assert cancel_check() is True
        raise sample_mod.video_quality.VideoQualityCancelled("已取消")

    monkeypatch.setattr(sample_mod.video_quality, "select_video_target", fake_select)
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    with pytest.raises(sample_mod.SampleCancelled):
        create_sample(
            paths, create_filesystem(), tools, str(source), "video",
            "general", None, True, cancel_check=lambda: cancelled["flag"],
        )
    assert len(calls) == 1
    assert callable(calls[0]["cancel_check"])
    samples_dir = os.path.join(paths.root, "samples")
    assert not os.path.isdir(samples_dir) or os.listdir(samples_dir) == []
    assert (source / "clip.mp4").exists()


def test_video_sample_cancelled_decision_aborts_and_cleans_cache(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "src"
    source.mkdir()
    _make_sample_video(tools, source)
    cancelled = {"flag": False}

    def fake_select(tools_arg, source_path, probe, **kwargs):
        assert callable(kwargs.get("cancel_check"))
        cancelled["flag"] = True
        return sample_mod.video_quality.VideoTargetDecision(
            backend="x265",
            target_mode="general",
            fallback=True,
            fallback_reason="cancelled",
            failed_reason="已取消",
            reason="已取消",
            cancelled=True,
        )

    monkeypatch.setattr(sample_mod.video_quality, "select_video_target", fake_select)
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    with pytest.raises(sample_mod.SampleCancelled):
        create_sample(
            paths, create_filesystem(), tools, str(source), "video",
            "general", None, True, cancel_check=lambda: cancelled["flag"],
        )
    samples_dir = os.path.join(paths.root, "samples")
    assert not os.path.isdir(samples_dir) or os.listdir(samples_dir) == []
    assert (source / "clip.mp4").exists()


def test_video_sample_uses_job_x265_preset_for_selection_and_encode(tmp_path, monkeypatch):
    import mediaslim.sample as sample_mod
    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "src"; source.mkdir()
    low_bitrate = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
         "-t", "1", "-c:v", "libx264", "-b:v", "100k", "-pix_fmt", "yuv420p",
         str(source / "clip.mp4")],
        capture_output=True, text=True,
    )
    if low_bitrate.returncode != 0:
        pytest.skip("fixture encode failed: " + low_bitrate.stderr[:200])
    calls = []
    decision = _fake_sample_decision(
        x265_preset="medium", value=25, canonical_crf=25,
    )

    def fake_select(tools_arg, source_path, probe, **kwargs):
        calls.append(kwargs)
        return decision

    encode_presets = []
    original_encode_args = sample_mod._video_encode_args

    def spy_encode_args(*args, **kwargs):
        encode_presets.append(kwargs.get("x265_preset"))
        return original_encode_args(*args, **kwargs)

    monkeypatch.setattr(sample_mod.video_quality, "select_video_target", fake_select)
    monkeypatch.setattr(sample_mod, "_video_encode_args", spy_encode_args)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    # lossless + auto 与正式任务一致解析为 medium，而不是试样的旧 ultrafast。
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "lossless", None, True)
    item = result.items[0]
    assert result.x265_preset == "medium"
    assert len(calls) == 1
    assert calls[0]["x265_preset"] == "medium"
    assert encode_presets and encode_presets[-1] == "medium"
    assert item.effective == 25
    loaded = load_sample(paths, result.id)
    assert loaded.x265_preset == "medium"

    with pytest.raises(ValueError):
        create_sample(paths, create_filesystem(), tools, str(source), "video",
                      "general", None, True, x265_preset="bogus")


def test_sample_frame_pairs_match_frame_index_despite_start_time_offset(tmp_path):
    import mediaslim.sample as sample_mod
    from PIL import Image, ImageChops, ImageStat
    import mediaslim.video_quality as vq

    tools = _tools_or_skip()
    _require_x265(tools)
    source = tmp_path / "source.mp4"
    r = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=4",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
        "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-g", "120", "-bf", "3",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source),
    ], capture_output=True, text=True)
    if r.returncode != 0 or not source.exists():
        pytest.skip("cannot generate synthetic source: " + (r.stderr or "")[:200])
    original_clip = tmp_path / "original.mp4"
    converted_clip = tmp_path / "converted.mp4"
    # 流复制片段保留 B 帧起始偏移，重编码片段会重新对齐 start_time；旧的时间戳抽帧
    # 在边界处会选到相邻帧。按帧序号抽取必须配对同一帧。
    subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-ss", "2.37", "-i", str(source), "-t", "2.0", "-map", "0", "-c", "copy",
        "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(original_clip),
    ], check=True)
    subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(original_clip), "-map", "0", "-map_metadata", "0",
        "-c:v", "libx265", "-preset", "ultrafast", "-crf", "24",
        "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-movflags", "+faststart",
        "-c:a", "copy", "-max_muxing_queue_size", "4096",
        "-fps_mode", "passthrough", "-f", "mp4", str(converted_clip),
    ], check=True)

    original_count = vq.count_video_frames(tools, str(original_clip))
    converted_count = vq.count_video_frames(tools, str(converted_clip))
    indices = sample_mod._sample_frame_indices(min(original_count, converted_count))
    assert indices and indices == sorted(set(indices))
    assert sample_mod._sample_frame_indices(25) == [6, 12, 18]
    warnings: list[str] = []

    def extract(clip, index, name):
        dest = tmp_path / name
        assert sample_mod._extract_frame_at_index(
            tools, str(clip), index, str(dest), warnings
        ), warnings
        return Image.open(dest).convert("RGB")

    def mean_diff(a, b):
        return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3.0

    for index in indices[:1]:
        orig = extract(original_clip, index, "orig.jpg")
        conv = extract(converted_clip, index, "conv.jpg")
        neighbor = extract(converted_clip, index + 1, "conv-next.jpg")
        same_diff = mean_diff(orig, conv)
        next_diff = mean_diff(orig, neighbor)
        assert same_diff < 4.0, (same_diff, next_diff)
        assert same_diff < next_diff * 0.75, (same_diff, next_diff)
