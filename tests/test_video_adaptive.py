"""quality-policy-v11：视频源质量自适应预检集成、参数传递与最终编码测试。"""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import threading
import time

import pytest

import mediaslim.engine as eng
import mediaslim.video_quality as vq
from mediaslim.app_paths import AppPaths
from mediaslim.core.models import VideoProbe, VideoStreamInfo
from mediaslim.engine import (
    _persisted_hardware_native_params, _video_encode_args, create_and_prepare, run_job,
)
from mediaslim.hardware import HardwareCapability, hardware_quality_params
from mediaslim.platforms import create_filesystem
from mediaslim.store import JobStore
from mediaslim.tools import ToolSet, discover_tools


_MP4_HEADER = (
    b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 4000
)


def _store(tmp_path) -> JobStore:
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    return JobStore(paths.jobs_db)


def _fake_video_probe(tools, path) -> VideoProbe:
    return VideoProbe(
        format_name="mp4",
        size_bytes=len(_MP4_HEADER),
        duration_seconds=10.0,
        total_bit_rate=2_100_000,
        video_streams=[VideoStreamInfo(
            index=0, codec_name="h264", width=1920, height=1080,
            pixel_format="yuv420p", bit_depth=8,
            average_frame_rate=30.0, real_frame_rate=30.0,
            bit_rate=2_000_000,
        )],
    )


def _metrics() -> vq.PreviewMetrics:
    return vq.PreviewMetrics(
        metric="vmaf", mean=95.5, min_window=93.2, frames=60, fps=30.0,
        window_seconds=1.0,
    )


def _selected_decision(**overrides) -> vq.VideoTargetDecision:
    base = vq.VideoTargetDecision(
        backend="x265",
        mode="crf",
        value=22,
        canonical_crf=22,
        x265_preset="medium",
        nvenc_tune=None,
        target_mode="lossless",
        used_metric="vmaf",
        mean_threshold=95.0,
        min_window_threshold=93.0,
        window_seconds=1.0,
        metrics=_metrics(),
        preview_bytes=1000,
        preview_seconds=1.0,
        preview_video_bitrate_bps=8000,
        source_size_bytes=len(_MP4_HEADER),
        source_duration_seconds=10.0,
        predicted_video_bytes=2000,
        predicted_passthrough_bytes=100,
        predicted_container_overhead_bytes=10,
        predicted_output_bytes=2110,
        predicted_saving_ratio=0.4,
        min_saving_ratio=0.1,
        estimate_is_estimate=True,
        estimate_note=vq.ESTIMATE_NOTE,
        reason=(
            "选中 x265 crf=22（canonical_crf=22）：VMAF 均值 95.500 ≥ 95，"
            "1s 窗最低 93.200 ≥ 93；预估节省 40.0%（估算值，可能有误差）"
        ),
        elapsed_seconds=1.25,
    )
    return dataclasses.replace(base, **overrides)


def _make_root(tmp_path) -> str:
    root = tmp_path / "src"
    root.mkdir(parents=True)
    (root / "clip.mp4").write_bytes(_MP4_HEADER)
    return str(root)


# ---------------------------------------------------------------------------
# 预检选择器调用与持久化
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "preset, expected_baseline, expected_preset, expected_range",
    [
        ("lossless", 18, "medium", (16, 24)),
        ("general", 24, "fast", (18, 28)),
    ],
)
def test_preflight_adaptive_selection_params_and_effective_persistence(
    tmp_path, monkeypatch, preset, expected_baseline, expected_preset, expected_range
):
    root = _make_root(tmp_path)
    calls: list[dict] = []

    def fake_select(tools, source_path, probe, **kwargs):
        calls.append({
            "tools": tools, "source_path": source_path, "probe": probe, **kwargs,
        })
        decision = _selected_decision(
            target_mode=preset, x265_preset=expected_preset,
        )
        if preset == "general":
            decision = dataclasses.replace(
                decision,
                mean_threshold=95.0, min_window_threshold=93.0,
            )
        return decision

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fake_select)
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep", preset=preset,
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
    )
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]

    assert len(calls) == 1
    call = calls[0]
    assert call["source_path"] == item["original_path"]
    assert call["target_mode"] == preset
    assert call["backend"] == "x265"
    assert call["x265_preset"] == expected_preset
    assert call["nvenc_tune"] is None
    assert call["hwaccel"] is None
    assert call["min_saving_ratio"] == 0.0
    assert callable(call["cancel_check"])
    assert call["cancel_check"]() is False
    assert call["allow_fallback"] is True
    assert call["source_size_bytes"] == item["source_size"]

    ep = json.loads(item["effective_params_json"])
    assert ep["baseline"] == expected_baseline
    assert ep["effective"] == 22
    assert ep["video_target_mode"] == preset
    assert ep["video_backend"] == "x265"
    assert ep["video_native_mode"] == "crf"
    assert ep["video_native_value"] == 22
    assert ep["video_canonical_crf"] == 22
    assert ep["video_x265_preset"] == expected_preset
    assert ep["video_metric"] == "vmaf"
    assert ep["video_metric_mean"] == pytest.approx(95.5)
    assert ep["video_metric_min_window"] == pytest.approx(93.2)
    assert ep["video_metric_frames"] == 60
    assert ep["video_predicted_output_bytes"] == 2110
    assert ep["video_predicted_saving_ratio"] == pytest.approx(0.4)
    assert ep["video_estimate_is_estimate"] is True
    assert "估算值" in ep["video_estimate_note"]
    assert ep["video_selection_fallback"] is False
    assert ep["video_selection_skipped"] is False
    assert "选中 x265 crf=22" in ep["video_selection_reason"]
    assert "源质量自适应试编码" in ep["reason"]
    assert 22 >= expected_range[0] and 22 <= expected_range[1]

    pf = json.loads(job["preflight_json"])
    assert pf["video_quality_selection_count"] == 1
    assert pf["video_quality_selections_truncated"] is False
    assert pf["video_quality_fallback_count"] == 0
    selection = pf["video_quality_selections"][0]
    assert selection["relative_path"] == "clip.mp4"
    assert selection["target_mode"] == preset
    assert selection["backend"] == "x265"
    assert selection["mode"] == "crf"
    assert selection["value"] == 22
    assert selection["canonical_crf"] == 22
    assert selection["metric"] == "vmaf"
    assert selection["mean"] == pytest.approx(95.5)
    assert selection["min_window"] == pytest.approx(93.2)
    assert selection["predicted_output_bytes"] == 2110
    assert selection["predicted_saving_ratio"] == pytest.approx(0.4)
    assert selection["fallback"] is False
    assert "估算值" in selection["estimate_note"]
    assert any("视频源质量自适应" in w and "估算值" in w for w in pf["warnings"])


def test_video_selection_params_persists_secondary_metric_fields():
    decision = _selected_decision(
        target_mode="general",
        secondary_metric="ssim",
        secondary_mean_threshold=0.988,
        secondary_min_window_threshold=0.985,
        secondary_metrics=vq.PreviewMetrics(
            metric="ssim", mean=0.991, min_window=0.989, frames=60, fps=30.0,
        ),
    )
    params = eng._video_selection_params(decision, target_mode="general")
    assert params["video_secondary_metric"] == "ssim"
    assert params["video_secondary_metric_mean"] == pytest.approx(0.991)
    assert params["video_secondary_metric_min_window"] == pytest.approx(0.989)
    assert params["video_secondary_metric_frames"] == 60
    assert params["video_secondary_mean_threshold"] == pytest.approx(0.988)
    assert params["video_secondary_min_window_threshold"] == pytest.approx(0.985)


@pytest.mark.parametrize(
    "preset, baseline, adaptive, expected_effective",
    [
        ("low_quality", None, True, 27),
        ("custom", 35, True, 35),
        ("general", None, False, 24),
        ("lossless", None, False, 18),
    ],
)
def test_preflight_fixed_presets_and_adaptive_off_do_not_call_selector(
    tmp_path, monkeypatch, preset, baseline, adaptive, expected_effective
):
    root = _make_root(tmp_path)

    def fail_select(*args, **kwargs):
        raise AssertionError("fixed baseline must not call video_quality.select_video_target")

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fail_select)
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep", preset=preset,
        baseline=baseline, adaptive=adaptive, extract=False, concurrency=1,
        min_saving_ratio=0.0, x265_preset="fast",
    )
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]
    ep = json.loads(item["effective_params_json"])
    assert ep["effective"] == expected_effective
    assert ep["video_target_mode"] is None
    assert ep["video_native_mode"] is None
    assert ep["video_native_value"] is None
    assert ep["video_selection_fallback"] is None
    assert ep["video_selection_reason"] is None
    if not adaptive:
        assert "adaptive off" in ep["reason"]
    pf = json.loads(job["preflight_json"])
    assert pf["video_quality_selection_count"] == 0
    assert pf["video_quality_selections"] == []


def test_preflight_low_gain_estimate_skips_item_and_keeps_source(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    source = os.path.join(root, "clip.mp4")
    decision = _selected_decision(
        canonical_crf=28,
        value=28,
        x265_preset="fast",
        predicted_saving_ratio=0.03,
        skipped=True,
        skip_reason="LOW_GAIN",
        reason=(
            "选中 x265 crf=28（canonical_crf=28）：VMAF 均值 95.500 ≥ 95，"
            "1s 窗最低 93.200 ≥ 93；预估节省 3.0% 低于阈值 10%，"
            "标记为低收益跳过（估算值，可能有误差）"
        ),
    )
    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(
        eng.video_quality, "select_video_target", lambda *a, **k: decision
    )
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep", preset="lossless",
        adaptive=True, extract=False, concurrency=1,
    )
    item = store.get_items(job["id"])[0]
    assert item["state"] == "SKIPPED"
    assert item["error_code"] == "LOW_GAIN"
    message = item["error_message"]
    assert "预估节省 3.0%" in message
    assert "估算值" in message
    assert "低于门槛 10%" in message
    assert "估算误差余量" in message
    assert "VMAF 均值 95.500" in message
    assert "保留源文件" in message
    assert os.path.isfile(source)
    assert os.listdir(root) == ["clip.mp4"]

    ep = json.loads(item["effective_params_json"])
    assert ep["effective"] == 28
    assert ep["video_canonical_crf"] == 28
    assert ep["video_selection_skipped"] is True
    assert ep["video_selection_skip_reason"] == "LOW_GAIN"
    assert ep["video_predicted_saving_ratio"] == pytest.approx(0.03)
    assert "低收益" in ep["reason"]

    pf = json.loads(job["preflight_json"])
    groups = {g["reason_code"]: g for g in pf["skipped_groups"]}
    assert groups["LOW_GAIN"]["count"] == 1
    assert pf["video_quality_skipped_count"] == 1
    assert any("预检阶段已跳过" in w for w in pf["warnings"])


def test_preflight_selector_fallback_keeps_item_queued_and_records_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    store = _store(tmp_path)
    fs = create_filesystem()

    root = _make_root(tmp_path / "a")
    fallback = vq.VideoTargetDecision(
        backend="x265",
        target_mode="lossless",
        fallback=True,
        fallback_reason="timeout",
        failed_reason="视频预览工具执行超时（超过 45 秒）",
        reason="视频预览工具执行超时（超过 45 秒）",
    )
    monkeypatch.setattr(
        eng.video_quality, "select_video_target", lambda *a, **k: fallback
    )
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep", preset="lossless",
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
    )
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]
    ep = json.loads(item["effective_params_json"])
    assert ep["effective"] == 18
    assert ep["video_selection_fallback"] is True
    assert ep["video_selection_fallback_reason"] == "timeout"
    assert "回退" in ep["reason"] and "超时" in ep["reason"]
    assert "基线 CRF 18" in ep["reason"]
    assert ep["video_selection_reason"] == "视频预览工具执行超时（超过 45 秒）"
    pf = json.loads(job["preflight_json"])
    assert pf["video_quality_fallback_count"] == 1
    assert pf["video_quality_selections"][0]["fallback_reason"] == "timeout"
    assert any("视频源质量自适应试编码回退" in w for w in pf["warnings"])

    # 选择器抛出未知异常同样回退基线，不让任务失败。
    root2 = _make_root(tmp_path / "b")

    def explode(*args, **kwargs):
        raise RuntimeError("preview exploded")

    monkeypatch.setattr(eng.video_quality, "select_video_target", explode)
    job2 = create_and_prepare(
        store, fs, ToolSet(), root2, mode="video", cleanup="keep", preset="general",
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
    )
    item2 = store.get_items(job2["id"])[0]
    assert item2["state"] == "QUEUED", item2["error_message"]
    ep2 = json.loads(item2["effective_params_json"])
    assert ep2["effective"] == 24
    assert ep2["video_selection_fallback"] is True
    assert ep2["video_selection_fallback_reason"] == "selector_error"
    assert "选择异常" in ep2["reason"] and "RuntimeError" in ep2["reason"]
    assert "基线 CRF 24" in ep2["reason"]


@pytest.mark.parametrize(
    "backend, native_mode, hwaccel, canonical_crf, native_value",
    [
        ("videotoolbox", "q:v", "videotoolbox", 20, 55),
        ("nvenc", "cq", "cuda", 20, 30),
    ],
)
def test_preflight_hardware_selection_passes_backend_and_persists_native_params(
    tmp_path, monkeypatch, backend, native_mode, hwaccel, canonical_crf, native_value
):
    root = _make_root(tmp_path)
    calls: list[dict] = []
    capability = HardwareCapability(
        platform="macos" if backend == "videotoolbox" else "windows",
        available=True,
        backend=backend,
        encoder_name="hevc_nvenc" if backend == "nvenc" else "hevc_videotoolbox",
        decoder_name=hwaccel,
        hwaccel=hwaccel,
        gpu_name="Test GPU",
        reason="",
        conversion_ready=True,
        encode_ready=True,
    )

    def fake_detect(tools):
        return capability

    def fake_tune(tools):
        return "hq"

    decision = _selected_decision(
        backend=backend,
        mode=native_mode,
        value=native_value,
        canonical_crf=canonical_crf,
        target_mode="general",
        used_metric="vmaf",
        mean_threshold=93.0,
        min_window_threshold=91.0,
        x265_preset="",
        nvenc_tune="hq" if backend == "nvenc" else None,
    )
    metrics = dataclasses.replace(decision.metrics, mean=94.0, min_window=92.0)
    decision = dataclasses.replace(decision, metrics=metrics)
    # 确保原生值不等于正式映射值，验证不会二次映射。
    mapped = hardware_quality_params(backend, canonical_crf)["value"]
    assert native_value != mapped

    def fake_select(tools, source_path, probe, **kwargs):
        calls.append(kwargs)
        return decision

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.hardware, "detect_hardware", fake_detect)
    monkeypatch.setattr(eng.hardware, "nvenc_tune", fake_tune)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fake_select)
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep", preset="general",
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
        video_encoder="hardware",
    )
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]
    assert len(calls) == 1
    call = calls[0]
    assert call["target_mode"] == "general"
    assert call["backend"] == backend
    assert call["hwaccel"] == hwaccel
    assert call["x265_preset"] is None
    assert call["nvenc_tune"] == ("hq" if backend == "nvenc" else None)
    assert call["min_saving_ratio"] == 0.0
    assert callable(call["cancel_check"])
    assert call["cancel_check"]() is False

    ep = json.loads(item["effective_params_json"])
    assert ep["effective"] == canonical_crf
    assert ep["video_backend"] == backend
    assert ep["video_native_mode"] == native_mode
    assert ep["video_native_value"] == native_value
    assert ep["video_canonical_crf"] == canonical_crf
    assert ep["video_nvenc_tune"] == ("hq" if backend == "nvenc" else None)
    assert ep["video_selection_fallback"] is False
    pf = json.loads(job["preflight_json"])
    assert pf["video_quality_selections"][0]["mode"] == native_mode
    assert pf["video_quality_selections"][0]["value"] == native_value
    assert pf["video_quality_selections"][0]["backend"] == backend


def test_video_encode_args_uses_explicit_hardware_native_values():
    probe8 = VideoProbe(video_streams=[VideoStreamInfo(
        codec_name="h264", width=1920, height=1080, pixel_format="yuv420p",
        bit_depth=8, color_primaries="bt709", color_transfer="bt709",
        color_space="bt709", color_range="tv",
    )])
    # effective=24 -> nvenc mapping 27 / videotoolbox mapping 58；显式原生值必须优先。
    nv = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 24, "general",
        hardware_backend="nvenc", nvenc_tune="hq",
        hardware_native_mode="cq", hardware_native_value=31,
    )
    assert nv[nv.index("-cq") + 1] == "31"
    vt = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 24, "general",
        hardware_backend="videotoolbox",
        hardware_native_mode="q:v", hardware_native_value=70,
    )
    assert vt[vt.index("-q:v") + 1] == "70"
    # 显式模式不匹配 / 超出范围直接报错，不静默改写。
    with pytest.raises(ValueError):
        _video_encode_args(
            ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 24, "general",
            hardware_backend="nvenc",
            hardware_native_mode="q:v", hardware_native_value=31,
        )
    with pytest.raises(ValueError):
        _video_encode_args(
            ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 24, "general",
            hardware_backend="nvenc",
            hardware_native_mode="cq", hardware_native_value=52,
        )
    # 软件路径直接使用选中的 CRF 与作业 x265 preset。
    sw = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe8, 22, "general",
        x265_preset="medium",
    )
    assert sw[sw.index("-crf") + 1] == "22"
    assert sw[sw.index("-preset") + 1] == "medium"


def test_video_encode_args_preserves_full_range_source():
    probe = VideoProbe(video_streams=[VideoStreamInfo(
        codec_name="h264", width=640, height=360, pixel_format="yuvj420p",
        bit_depth=8, color_primaries="bt709", color_transfer="bt709",
        color_space="bt709", color_range="pc",
    )])
    sw = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 18, "lossless",
        x265_preset="medium",
    )
    assert sw[sw.index("-vf") + 1] == "scale=in_range=full:out_range=full"
    assert sw[sw.index("-color_range") + 1] == "pc"
    vt = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 24, "general",
        hardware_backend="videotoolbox",
        hardware_native_mode="q:v", hardware_native_value=60,
    )
    assert vt[vt.index("-vf") + 1] == "scale=in_range=full:out_range=full"
    assert vt[vt.index("-color_range") + 1] == "pc"


def test_real_full_range_video_encode_keeps_levels_and_metadata(tmp_path):
    from PIL import Image, ImageChops, ImageStat

    import mediaslim.mediaprobe as mediaprobe

    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("ffmpeg/ffprobe not available")
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "full_range.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x180:rate=25:duration=1",
         "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuvj420p",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-color_range", "pc", "-an", str(source)],
        capture_output=True, text=True,
    )
    if r.returncode != 0 or not source.exists():
        pytest.skip("cannot generate full-range source: " + (r.stderr or "")[:200])
    probe = mediaprobe.probe_video(tools, str(source))
    assert probe.primary_video is not None
    source_video = probe.primary_video
    assert source_video.color_range == "pc"
    output = tmp_path / "full_range_out.mp4"
    args = _video_encode_args(
        tools, str(source), str(output), probe, 24, "lossless",
        x265_preset="medium",
    )
    r = subprocess.run(args, capture_output=True, text=True)
    assert r.returncode == 0 and output.exists(), r.stderr[-300:]
    out_probe = mediaprobe.probe_video(tools, str(output))
    assert out_probe.primary_video is not None
    out_video = out_probe.primary_video
    assert out_video.color_range == "pc"
    # 不同 ffmpeg/libx264 构建对源 color_primaries 的写入不完全一致；
    # 生产逻辑应逐项保留源探测到的色彩标记（包括源未写入时保持为空）。
    assert out_video.color_primaries == source_video.color_primaries
    assert out_video.color_transfer == source_video.color_transfer
    assert out_video.color_space == source_video.color_space

    def frame(path, name):
        dest = tmp_path / name
        rr = subprocess.run(
            [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
             "-vf", "select=eq(n\\,10)", "-fps_mode", "passthrough",
             "-frames:v", "1", str(dest)],
            capture_output=True, text=True,
        )
        assert rr.returncode == 0 and dest.exists(), rr.stderr[-200:]
        return Image.open(dest).convert("RGB")

    diff = ImageChops.difference(frame(source, "src.png"), frame(output, "out.png"))
    mean_abs = sum(ImageStat.Stat(diff).mean) / 3.0
    # 旧实现隐式 full→limited 转换后仍标 pc，解码 RGB 平均绝对误差约 9+。
    assert mean_abs < 3.0, mean_abs


def test_convert_video_uses_persisted_hardware_native_params(tmp_path, monkeypatch):
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available: " + ", ".join(tools.missing()))
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    import mediaslim.hardware as hw

    hw.clear_hardware_cache()
    capability = hw.detect_hardware(tools)
    if not (capability.available and capability.conversion_ready
            and capability.encode_ready and capability.hwaccel):
        pytest.skip("hardware acceleration unavailable: " + (capability.reason or "not ready"))
    backend = capability.backend or ""
    native_mode = "cq" if backend == "nvenc" else "q:v"
    canonical_crf = 30
    native_value = 35 if backend == "nvenc" else 50
    mapped = hardware_quality_params(backend, canonical_crf)["value"]
    assert native_value != mapped

    source = tmp_path / "src"
    source.mkdir()
    clip = source / "clip.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=44100", "-t", "2", "-c:v", "libx264",
         "-b:v", "3M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("fixture encode failed: " + r.stderr[:200])

    decision = _selected_decision(
        backend=backend,
        mode=native_mode,
        value=native_value,
        canonical_crf=canonical_crf,
        target_mode="general",
        x265_preset="",
        nvenc_tune="hq" if backend == "nvenc" else None,
    )
    decision = dataclasses.replace(
        decision, metrics=dataclasses.replace(
            decision.metrics, mean=94.0, min_window=92.0
        ),
    )
    monkeypatch.setattr(
        eng.video_quality, "select_video_target", lambda *a, **k: decision
    )
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, tools, str(source), mode="video", cleanup="keep", preset="general",
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
        video_encoder="hardware",
    )
    pf = json.loads(job["preflight_json"])
    assert pf["passed"] is True, pf["reasons"]
    item = store.get_items(job["id"])[0]
    ep = json.loads(item["effective_params_json"])
    assert ep["effective"] == canonical_crf
    assert ep["video_native_value"] == native_value
    assert ep["video_native_mode"] == native_mode
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert out["status"] == "COMPLETED", (
        f"hardware conversion did not complete: state={item['state']} "
        f"code={item['error_code']} error={item['error_message']} "
        f"backend={backend} native={native_mode}={native_value}"
    )
    assert item["state"] == "COMMITTED", (
        f"state={item['state']} code={item['error_code']} "
        f"error={item['error_message']} backend={backend}"
    )
    row = store._conn().execute(
        "SELECT encoder, actual_args_json FROM attempts WHERE item_id=?",
        (item["id"],),
    ).fetchone()
    assert row is not None and row["encoder"] == capability.encoder_name
    actual_args = json.loads(row["actual_args_json"])
    if backend == "nvenc":
        assert actual_args[actual_args.index("-cq") + 1] == str(native_value)
    else:
        assert actual_args[actual_args.index("-q:v") + 1] == str(native_value)
    assert actual_args[actual_args.index("-hwaccel") + 1] == capability.hwaccel


def test_real_software_preflight_selection_flows_into_final_encode(tmp_path):
    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("ffmpeg/ffprobe not available")
    if "libx265" not in (subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    support = vq.detect_video_metrics_support(tools)
    if not (support["vmaf"] or support["ssim"]):
        pytest.skip("ffmpeg lacks libvmaf and ssim")

    source = tmp_path / "src"
    source.mkdir()
    clip = source / "clip.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=320x240:rate=25:duration=1.2", "-c:v", "libx264",
         "-preset", "fast", "-crf", "10", "-pix_fmt", "yuv420p", "-an", str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0 or not clip.exists():
        pytest.skip("cannot generate synthetic source: " + (r.stderr or "")[:300])

    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, tools, str(source), mode="video", cleanup="keep", preset="general",
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
        x265_preset="fast",
    )
    pf = json.loads(job["preflight_json"])
    assert pf["passed"] is True, pf["reasons"]
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]
    ep = json.loads(item["effective_params_json"])
    assert ep["video_selection_fallback"] is False
    assert ep["video_target_mode"] == "general"
    assert ep["video_backend"] == "x265"
    assert ep["video_native_mode"] == "crf"
    assert ep["video_x265_preset"] == "fast"
    selected = ep["video_canonical_crf"]
    assert isinstance(selected, int) and 18 <= selected <= 28
    assert ep["effective"] == selected
    assert ep["video_native_value"] == selected
    assert ep["video_metric"] in ("vmaf", "ssim")
    assert ep["video_metric_mean"] >= ep["video_mean_threshold"]
    assert ep["video_metric_min_window"] >= ep["video_min_window_threshold"]
    if ep["video_metric"] == "vmaf":
        assert ep["video_secondary_metric"] == "ssim"
        assert ep["video_secondary_metric_mean"] >= ep["video_secondary_mean_threshold"]
        assert (
            ep["video_secondary_metric_min_window"]
            >= ep["video_secondary_min_window_threshold"]
        )
    assert ep["video_predicted_output_bytes"] > 0
    assert ep["video_predicted_saving_ratio"] is not None
    assert "估算值" in ep["reason"]
    assert "估算值" in ep["video_selection_reason"]
    assert pf["video_quality_selection_count"] == 1
    assert pf["video_quality_selections"][0]["canonical_crf"] == selected
    assert any("视频源质量自适应" in w for w in pf["warnings"])

    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "COMMITTED", item["error_message"]
    row = store._conn().execute(
        "SELECT encoder, actual_args_json FROM attempts WHERE item_id=?",
        (item["id"],),
    ).fetchone()
    assert row is not None and row["encoder"] == "libx265"
    actual_args = json.loads(row["actual_args_json"])
    assert actual_args[actual_args.index("-crf") + 1] == str(selected)
    assert actual_args[actual_args.index("-preset") + 1] == "fast"
    assert clip.exists() and (source / "clip.mp4").exists()


def test_preflight_hardware_preview_fallback_uses_baseline_and_legacy_mapping(
    tmp_path, monkeypatch
):
    """硬件试编码失败回退基线：不持久化原生参数，最终编码按映射从基线推导。"""
    root = _make_root(tmp_path)
    capability = HardwareCapability(
        platform="macos", available=True, backend="videotoolbox",
        encoder_name="hevc_videotoolbox", decoder_name="videotoolbox",
        hwaccel="videotoolbox", gpu_name="Test GPU", reason="",
        conversion_ready=True, encode_ready=True,
    )
    fallback = vq.VideoTargetDecision(
        backend="videotoolbox",
        target_mode="general",
        fallback=True,
        fallback_reason="preview_encode_failed",
        failed_reason="预览编码失败：硬件编码器错误",
        reason="预览编码失败：硬件编码器错误",
    )
    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.hardware, "detect_hardware", lambda tools: capability)
    monkeypatch.setattr(
        eng.video_quality, "select_video_target", lambda *a, **k: fallback
    )
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep", preset="general",
        adaptive=True, extract=False, concurrency=1, min_saving_ratio=0.0,
        video_encoder="hardware",
    )
    pf = json.loads(job["preflight_json"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]
    ep = json.loads(item["effective_params_json"])
    assert ep["effective"] == 24  # 回退基线
    assert ep["baseline"] == 24
    assert ep["video_backend"] == "videotoolbox"
    assert ep["video_native_mode"] is None
    assert ep["video_native_value"] is None
    assert ep["video_selection_fallback"] is True
    assert ep["video_selection_fallback_reason"] == "preview_encode_failed"
    assert "基线 CRF 24" in ep["reason"]
    assert pf["video_quality_fallback_count"] == 1
    assert pf["video_quality_selections"][0]["fallback_reason"] == "preview_encode_failed"

    # 回退路径最终编码回退 community-hardware-v1 映射（baseline 24 -> q:v 58）。
    assert _persisted_hardware_native_params(ep, "videotoolbox") == (None, None)
    probe = _fake_video_probe(None, None)
    args = _video_encode_args(
        ToolSet(ffmpeg="ffmpeg"), "in.mp4", "out.mp4", probe, 24, "general",
        hardware_backend="videotoolbox", nvenc_tune=None,
    )
    assert args[args.index("-q:v") + 1] == str(
        hardware_quality_params("videotoolbox", 24)["value"]
    )


def test_persisted_hardware_native_params_backend_mismatch_and_legacy_fallback():
    selected_nvenc = {
        "video_backend": "nvenc", "video_native_mode": "cq",
        "video_native_value": 31,
    }
    assert _persisted_hardware_native_params(selected_nvenc, "nvenc") == ("cq", 31)
    # 跨后端恢复/后端不匹配：忽略另一种后端的原生参数，交由映射重新推导。
    assert _persisted_hardware_native_params(selected_nvenc, "videotoolbox") == (
        None, None,
    )
    # 旧任务 / low_quality / custom / adaptive off：无原生字段。
    assert _persisted_hardware_native_params({}, "nvenc") == (None, None)
    assert _persisted_hardware_native_params(
        {"video_select_fallback": True}, "videotoolbox"
    ) == (None, None)
    # 损坏/非法值不抛异常，回退映射。
    assert _persisted_hardware_native_params(
        {"video_backend": "nvenc", "video_native_value": True}, "nvenc"
    ) == (None, None)
    assert _persisted_hardware_native_params(
        {"video_backend": "nvenc", "video_native_value": "bad"}, "nvenc"
    ) == (None, None)
    assert _persisted_hardware_native_params(
        {"video_backend": "nvenc", "video_native_mode": "cq",
         "video_native_value": "31"}, "nvenc"
    ) == ("cq", 31)
    assert _persisted_hardware_native_params(selected_nvenc, None) == (None, None)


# ---------------------------------------------------------------------------
# 审查修复回归：预检取消、明细上限、nvenc_tune 持久化用于最终编码
# ---------------------------------------------------------------------------


def test_preflight_caps_video_quality_selection_details(tmp_path, monkeypatch):
    root = tmp_path / "src"
    root.mkdir()
    count = eng.VIDEO_QUALITY_SELECTION_ITEM_LIMIT + 5
    for i in range(count):
        (root / f"clip{i:02d}.mp4").write_bytes(_MP4_HEADER)

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(
        eng.video_quality, "select_video_target",
        lambda *a, **k: _selected_decision(),
    )
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), str(root), mode="video", cleanup="keep",
        preset="lossless", adaptive=True, extract=False, concurrency=4,
        min_saving_ratio=0.0,
    )
    pf = json.loads(job["preflight_json"])
    assert pf["video_quality_selection_count"] == count
    assert pf["video_quality_selections_truncated"] is True
    assert len(pf["video_quality_selections"]) == eng.VIDEO_QUALITY_SELECTION_ITEM_LIMIT
    assert pf["video_quality_fallback_count"] == 0
    assert pf["video_quality_skipped_count"] == 0
    assert any(
        "明细仅展示前" in w and f"共 {count} 个" in w
        for w in pf["warnings"]
    )
    # 逐文件完整选择结果仍保存在 effective_params_json。
    items = store.get_items(job["id"])
    assert len(items) == count
    for it in items:
        ep = json.loads(it["effective_params_json"])
        assert ep["video_selection_fallback"] is False
        assert ep["video_canonical_crf"] == 22


def test_preflight_cancel_propagates_to_selector_and_leaves_no_artifacts(
    tmp_path, monkeypatch
):
    root = _make_root(tmp_path)
    source = os.path.join(root, "clip.mp4")
    cancelled = threading.Event()
    seen: list = []

    def fake_select(tools, source_path, probe, **kwargs):
        cancel_check = kwargs.get("cancel_check")
        seen.append(cancel_check)
        assert callable(cancel_check)
        assert cancel_check() is False
        cancelled.set()
        assert cancel_check() is True
        raise vq.VideoQualityCancelled("已取消")

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fake_select)
    store = _store(tmp_path)
    fs = create_filesystem()
    with pytest.raises(eng.PreflightCancelled):
        create_and_prepare(
            store, fs, ToolSet(), root, mode="video", cleanup="after",
            preset="lossless", adaptive=True, extract=False, concurrency=1,
            cancel_check=cancelled.is_set,
        )
    assert seen and callable(seen[0])
    jobs = store.list_jobs(10)
    assert len(jobs) == 1
    job = store.get_job(jobs[0]["id"])
    assert job["status"] == "CANCELLED"
    assert job["error_message"] == "预检已取消"
    assert job.get("preflight_json") in (None, "")
    items = store.get_items(job["id"])
    assert len(items) == 1
    assert items[0]["state"] == "CANCELLED"
    assert items[0]["error_code"] == "CANCELLED"
    # 源文件保持不变，不产生输出、临时文件、journal 或 metadata proof。
    assert os.path.isfile(source)
    assert os.listdir(root) == ["clip.mp4"]
    assert store._conn().execute("SELECT COUNT(*) FROM journal").fetchone()[0] == 0
    assert store._conn().execute(
        "SELECT COUNT(*) FROM metadata_checks"
    ).fetchone()[0] == 0
    assert not [p for p in os.listdir(tmp_path) if p.startswith("mediaslim-vq-")]


def test_preflight_cancel_when_selector_returns_cancelled_decision(
    tmp_path, monkeypatch
):
    root = _make_root(tmp_path)
    source = os.path.join(root, "clip.mp4")
    cancelled = threading.Event()

    def fake_select(tools, source_path, probe, **kwargs):
        cancel_check = kwargs.get("cancel_check")
        assert callable(cancel_check)
        cancelled.set()
        return vq.VideoTargetDecision(
            backend="x265",
            target_mode="lossless",
            fallback=True,
            fallback_reason="cancelled",
            failed_reason="已取消",
            reason="已取消",
            cancelled=True,
        )

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fake_select)
    store = _store(tmp_path)
    fs = create_filesystem()
    with pytest.raises(eng.PreflightCancelled):
        create_and_prepare(
            store, fs, ToolSet(), root, mode="video", cleanup="after",
            preset="lossless", adaptive=True, extract=False, concurrency=1,
            cancel_check=cancelled.is_set,
        )
    job = store.list_jobs(1)[0]
    assert job["status"] == "CANCELLED"
    assert os.path.isfile(source) and os.listdir(root) == ["clip.mp4"]


def test_preflight_passes_callable_cancel_check_without_cancelling(
    tmp_path, monkeypatch
):
    root = _make_root(tmp_path)
    calls: list[dict] = []

    def fake_select(tools, source_path, probe, **kwargs):
        calls.append(kwargs)
        assert callable(kwargs.get("cancel_check"))
        assert kwargs["cancel_check"]() is False
        return _selected_decision()

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fake_select)
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, ToolSet(), root, mode="video", cleanup="keep",
        preset="lossless", adaptive=True, extract=False, concurrency=1,
        min_saving_ratio=0.0, cancel_check=lambda: False,
    )
    assert len(calls) == 1
    item = store.get_items(job["id"])[0]
    assert item["state"] == "QUEUED", item["error_message"]
    assert json.loads(item["effective_params_json"])["video_selection_fallback"] is False


def test_convert_video_uses_persisted_nvenc_tune(tmp_path, monkeypatch):
    from types import SimpleNamespace

    store = _store(tmp_path)
    fs = create_filesystem()
    root = tmp_path / "src"
    root.mkdir()
    source = root / "clip.mp4"
    source.write_bytes(_MP4_HEADER)
    job = store.create_job(
        str(root), "video", "keep", "general", 24, True, False, 1,
        video_encoder="hardware",
    )
    store.add_items(job["id"], [{
        "relative_path": "clip.mp4",
        "original_path": str(source),
        "final_output_path": str(source),
        "backup_path": None,
        "cleanup_target_path": str(source),
        "kind": "VIDEO",
        "source_size": len(_MP4_HEADER),
        "source_mtime_ns": 1,
    }])
    item = store.get_items(job["id"])[0]
    effective_params = {
        "effective": 24,
        "baseline": 24,
        "video_backend": "nvenc",
        "video_native_mode": "cq",
        "video_native_value": 31,
        "video_nvenc_tune": "hq",
    }
    store.update_item(
        item["id"], effective_params_json=json.dumps(effective_params),
    )
    item = store.get_items(job["id"])[0]
    probe = VideoProbe(
        format_name="mp4", size_bytes=len(_MP4_HEADER), duration_seconds=10.0,
        video_streams=[VideoStreamInfo(
            index=0, codec_name="h264", width=1920, height=1080,
            pixel_format="yuv420p", bit_depth=8,
            average_frame_rate=30.0, real_frame_rate=30.0,
        )],
    )
    capability = HardwareCapability(
        platform="windows", available=True, backend="nvenc",
        encoder_name="hevc_nvenc", decoder_name="nvdec", hwaccel="cuda",
        gpu_name="RTX 4070", reason="",
        conversion_ready=True, encode_ready=True,
    )
    tune_calls: list[int] = []
    monkeypatch.setattr(eng.hardware, "detect_hardware", lambda tools: capability)
    monkeypatch.setattr(
        eng.hardware, "nvenc_tune",
        lambda tools: (tune_calls.append(1), "uhq")[1],
    )
    captured: dict = {}

    def fake_run_tool_progress(cmd, timeout=None, **kwargs):
        captured["cmd"] = cmd
        return SimpleNamespace(returncode=1, stderr="simulated failure", stdout="")

    monkeypatch.setattr(eng, "run_tool_progress", fake_run_tool_progress)
    temp = str(root / ".mediaslim.test.tmp")
    eng._convert_video(
        store, fs, ToolSet(ffmpeg="ffmpeg", ffprobe="ffprobe"),
        store.get_job(job["id"]), item, temp, source_probe=probe,
    )
    cmd = captured["cmd"]
    assert cmd[cmd.index("-tune") + 1] == "hq"
    assert tune_calls == []  # 已持久化 tune，不再重新探测
    item = store.get_items(job["id"])[0]
    assert item["state"] == "FAILED" and item["error_code"] == "ENCODE_FAILED"


def test_persisted_nvenc_tune_validation_and_fallback():
    assert eng._persisted_nvenc_tune(
        {"video_backend": "nvenc", "video_nvenc_tune": "hq"}, "nvenc",
    ) == "hq"
    assert eng._persisted_nvenc_tune(
        {"video_backend": "nvenc", "video_nvenc_tune": " UHQ "}, "nvenc",
    ) == "uhq"
    # 非 nvenc 后端 / 跨后端恢复 / 旧任务 / 非法值一律忽略，由调用方重新探测。
    assert eng._persisted_nvenc_tune(
        {"video_backend": "nvenc", "video_nvenc_tune": "hq"}, "videotoolbox",
    ) is None
    assert eng._persisted_nvenc_tune(
        {"video_backend": "videotoolbox", "video_nvenc_tune": "hq"}, "nvenc",
    ) is None
    assert eng._persisted_nvenc_tune({}, "nvenc") is None
    assert eng._persisted_nvenc_tune(
        {"video_backend": "nvenc", "video_nvenc_tune": "fast"}, "nvenc",
    ) is None
    assert eng._persisted_nvenc_tune(
        {"video_backend": "nvenc", "video_nvenc_tune": 123}, "nvenc",
    ) is None


def test_preflight_responds_to_job_cancel_requested(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    source = os.path.join(root, "clip.mp4")
    store = _store(tmp_path)
    fs = create_filesystem()

    def fake_select(tools, source_path, probe, **kwargs):
        cancel_check = kwargs.get("cancel_check")
        assert callable(cancel_check)
        job = store.list_jobs(1)[0]
        assert job["status"] == "PREFLIGHTING"
        store.set_cancel(job["id"], True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if cancel_check():
                raise vq.VideoQualityCancelled("已取消")
            time.sleep(0.05)
        raise AssertionError("job cancel_requested was not observed")

    monkeypatch.setattr(eng.mediaprobe, "probe_video", _fake_video_probe)
    monkeypatch.setattr(eng.video_quality, "select_video_target", fake_select)
    with pytest.raises(eng.PreflightCancelled):
        create_and_prepare(
            store, fs, ToolSet(), root, mode="video", cleanup="after",
            preset="lossless", adaptive=True, extract=False, concurrency=1,
        )
    job = store.list_jobs(1)[0]
    assert job["status"] == "CANCELLED"
    assert os.path.isfile(source) and os.listdir(root) == ["clip.mp4"]
