from __future__ import annotations

import copy
import json
import math
import os
import subprocess
import tempfile

import pytest

import mediaslim.video_quality as vq
from mediaslim import mediaprobe, tool_selftests
from mediaslim.core.models import (
    AudioStreamInfo,
    SubtitleStreamInfo,
    VideoProbe,
    VideoStreamInfo,
)
from mediaslim.hardware import hardware_quality_params
from mediaslim.tools import ToolSet, discover_tools


@pytest.fixture(autouse=True)
def _clear_caches():
    vq.clear_metrics_support_cache()
    tool_selftests.clear_video_metrics_selftest_cache()
    yield
    vq.clear_metrics_support_cache()
    tool_selftests.clear_video_metrics_selftest_cache()


def _probe(
    *,
    width: int = 1920,
    height: int = 1080,
    duration: float = 10.0,
    fps: float = 25.0,
    bit_rate: int | None = 5_000_000,
    total_bit_rate: int | None = 5_200_000,
    size_bytes: int = 10_000_000,
    audio_bit_rate: int | None = 128_000,
    subtitle: bool = False,
    video_tags: dict[str, str] | None = None,
    pixel_format: str = "yuv420p",
    bit_depth: int = 8,
    color_primaries: str = "",
    color_transfer: str = "",
    color_space: str = "",
    color_range: str = "",
) -> VideoProbe:
    video = VideoStreamInfo(
        index=0,
        codec_name="h264",
        width=width,
        height=height,
        pixel_format=pixel_format,
        average_frame_rate=fps,
        real_frame_rate=fps,
        duration_seconds=duration,
        bit_rate=bit_rate,
        bit_depth=bit_depth,
        color_primaries=color_primaries,
        color_transfer=color_transfer,
        color_space=color_space,
        color_range=color_range,
        tags=dict(video_tags or {}),
    )
    audios = (
        [AudioStreamInfo(index=1, codec_name="aac", bit_rate=audio_bit_rate)]
        if audio_bit_rate is not None else []
    )
    subtitles = (
        [SubtitleStreamInfo(index=2, codec_name="mov_text")] if subtitle else []
    )
    return VideoProbe(
        format_name="mp4",
        size_bytes=size_bytes,
        duration_seconds=duration,
        total_bit_rate=total_bit_rate,
        video_streams=[video],
        audio_streams=audios,
        subtitle_streams=subtitles,
    )


# ---------------------------------------------------------------------------
# 抽段规划
# ---------------------------------------------------------------------------


def test_plan_segments_invalid_duration_returns_empty():
    assert vq.plan_preview_segments(0, 1920, 1080) == []
    assert vq.plan_preview_segments(-5, 1920, 1080) == []
    assert vq.plan_preview_segments(float("nan"), 1920, 1080) == []
    assert vq.plan_preview_segments(float("inf"), 1920, 1080) == []
    assert vq.plan_preview_segments(None, 1920, 1080) == []
    assert vq.plan_preview_segments("bad", 1920, 1080) == []


def test_plan_segments_resolution_budgets_and_determinism():
    segs_720 = vq.plan_preview_segments(60.0, 1280, 720)
    assert len(segs_720) == 2
    assert all(seg.duration_seconds == pytest.approx(2.0) for seg in segs_720)
    assert sum(seg.duration_seconds for seg in segs_720) == pytest.approx(4.0)
    assert segs_720 == vq.plan_preview_segments(60.0, 1280, 720)
    assert segs_720[0].start_seconds > 0
    assert segs_720[1].end_seconds <= 60.0 and segs_720[1].end_seconds < 60.0
    assert all(
        seg.start_seconds >= 0 and seg.end_seconds <= 60.0
        for seg in segs_720
    )

    segs_1080 = vq.plan_preview_segments(60.0, 1920, 1080)
    assert len(segs_1080) == 3
    assert all(seg.duration_seconds == pytest.approx(1.0) for seg in segs_1080)
    assert sum(seg.duration_seconds for seg in segs_1080) == pytest.approx(3.0)
    assert segs_1080[0].start_seconds > 0
    assert segs_1080[-1].end_seconds < 60.0

    segs_4k = vq.plan_preview_segments(60.0, 3840, 2160)
    assert len(segs_4k) == 2
    assert all(seg.duration_seconds == pytest.approx(1.0) for seg in segs_4k)
    assert sum(seg.duration_seconds for seg in segs_4k) <= 2.5
    assert segs_4k[0].start_seconds > 0
    assert segs_4k[-1].end_seconds < 60.0

    # 未知/非法尺寸按 1080p 预算保守处理。
    assert vq.plan_preview_segments(20.0, 0, 0) == vq.plan_preview_segments(20.0, 1920, 1080)


def test_plan_segments_short_and_very_short_videos():
    very_short = vq.plan_preview_segments(0.4, 320, 240)
    assert very_short == [vq.PreviewSegment(0.0, 0.4)]

    short_720 = vq.plan_preview_segments(1.2, 640, 360)
    assert len(short_720) == 1
    assert short_720[0].start_seconds == 0.0
    assert short_720[0].duration_seconds == pytest.approx(1.2)

    # 2.5s / 1080p：短于总预算 3s，但长于单段 1s -> 2 段且均在时长范围内。
    short_1080 = vq.plan_preview_segments(2.5, 1920, 1080)
    assert len(short_1080) == 2
    assert all(seg.duration_seconds == pytest.approx(min(1.0, 1.25)) for seg in short_1080)
    assert all(
        seg.start_seconds >= 0 and seg.end_seconds <= 2.5 + 1e-9
        for seg in short_1080
    )
    # 短视频 3s / 720p：总预算 4s，取 2 段（1.5s×2）。
    short_3s = vq.plan_preview_segments(3.0, 1280, 720)
    assert len(short_3s) == 2
    assert sum(seg.duration_seconds for seg in short_3s) == pytest.approx(3.0)
    assert all(
        seg.start_seconds >= 0 and seg.end_seconds <= 3.0 + 1e-9
        for seg in short_3s
    )


# ---------------------------------------------------------------------------
# 指标能力探测
# ---------------------------------------------------------------------------


def test_detect_metrics_support_parses_filters_and_handles_failures(monkeypatch):
    filters_output = (
        "Filters:\n"
        " ... libvmaf           VV->V      Calculate the VMAF between two video streams.\n"
        " TS. ssim              VV->V      Calculate the SSIM between two video streams.\n"
        " ... ssim360           VV->V      Calculate the SSIM between two 360 video streams.\n"
    )

    class _Result:
        returncode = 0
        stdout = filters_output
        stderr = ""

    calls = []

    def fake_run(cmd, timeout=120.0, **kw):
        calls.append(cmd)
        return _Result()

    monkeypatch.setattr(vq, "run_tool", fake_run)
    support = vq.detect_video_metrics_support(ToolSet(ffmpeg="ffmpeg"))
    assert support == {"vmaf": True, "ssim": True}
    assert any("-filters" in cmd for cmd in calls)
    # 缓存生效
    vq.detect_video_metrics_support(ToolSet(ffmpeg="ffmpeg"))
    assert len(calls) == 1

    vq.clear_metrics_support_cache()

    class _OnlySsim:
        returncode = 0
        stdout = " TS. ssim VV->V Calculate SSIM\n"
        stderr = ""

    monkeypatch.setattr(vq, "run_tool", lambda cmd, timeout=120.0, **kw: _OnlySsim())
    assert vq.detect_video_metrics_support(ToolSet(ffmpeg="ffmpeg")) == {
        "vmaf": False, "ssim": True,
    }

    vq.clear_metrics_support_cache()

    def boom(cmd, timeout=120.0, **kw):
        raise OSError("no ffmpeg")

    monkeypatch.setattr(vq, "run_tool", boom)
    assert vq.detect_video_metrics_support(ToolSet(ffmpeg="ffmpeg")) == {
        "vmaf": False, "ssim": False,
    }
    vq.clear_metrics_support_cache()
    assert vq.detect_video_metrics_support(ToolSet()) == {"vmaf": False, "ssim": False}


# ---------------------------------------------------------------------------
# VMAF / SSIM 解析
# ---------------------------------------------------------------------------


def test_parse_vmaf_json_pooled_mean_and_sliding_window():
    scores = [90.0, 96.0, 94.0, 95.0, 92.0, 98.0]
    payload = {
        "version": "2.3.1",
        "fps": 123.4,  # 处理速度，不应被当作视频帧率
        "frames": [
            {"frameNum": i, "metrics": {"vmaf": score}}
            for i, score in enumerate(scores)
        ],
        "pooled_metrics": {"vmaf": {"mean": 94.5, "harmonic_mean": 94.2}},
    }
    metrics = vq.parse_vmaf_json(json.dumps(payload), fps=3.0, window_seconds=1.0)
    assert metrics.metric == "vmaf"
    assert metrics.frames == 6
    assert metrics.mean == pytest.approx(94.5)
    assert metrics.harmonic_mean == pytest.approx(94.2)
    # fps=3 -> 窗口 3 帧：均值 [93.333, 95, 93.667, 95]，最低 93.333 起始帧 0。
    assert metrics.min_window == pytest.approx((90 + 96 + 94) / 3.0)
    assert metrics.min_window_start_frame == 0
    assert metrics.min_frame == 90.0 and metrics.max_frame == 98.0
    assert metrics.fps == 3.0


def test_parse_vmaf_json_compatibility_variants():
    # 帧乱序 + vmaf_v0.6.1 键 + 无 pooled -> 按 frameNum 排序并算算术均值。
    payload = {
        "frames": [
            {"frameNum": 1, "metrics": {"vmaf_v0.6.1": 92.0}},
            {"frameNum": 0, "metrics": {"vmaf_v0.6.1": 94.0}},
        ]
    }
    metrics = vq.parse_vmaf_json(payload, fps=2.0)
    assert metrics.mean == pytest.approx(93.0)
    assert metrics.min_window == pytest.approx(93.0)
    assert metrics.frames == 2

    # aggregate_metrics 字段回退 + bytes 输入。
    aggregate_payload = {
        "frames": [
            {"frameNum": 0, "metrics": {"vmaf": 90.0}},
            {"frameNum": 1, "metrics": {"vmaf": 100.0}},
        ],
        "aggregate_metrics": {"vmaf": {"mean": 96.0}},
    }
    metrics2 = vq.parse_vmaf_json(json.dumps(aggregate_payload).encode(), fps=1.0)
    assert metrics2.mean == pytest.approx(96.0)
    assert metrics2.min_window == pytest.approx(90.0)
    assert metrics2.min_window_start_frame == 0

    # result 包裹层兼容。
    wrapped = {"result": copy.deepcopy(aggregate_payload)}
    assert vq.parse_vmaf_json(wrapped, fps=1.0).mean == pytest.approx(96.0)


def test_parse_vmaf_json_ignores_pooled_values_contradicting_frame_scores():
    # 回归：部分 ffmpeg/libvmaf 版本会产出与逐帧分数矛盾的 pooled 值（帧分
    # 97-100 而 pooled mean/harmonic ≈ 2.0）。逐帧分数是权威数据，异常 pooled
    # 值必须被忽略，否则选择器会误判 quality_threshold_unmet 并回退。
    scores = [99.9] * 50
    scores[24] = 97.428381
    scores[-1] = 100.0
    payload = {
        "frames": [
            {"frameNum": i, "metrics": {"vmaf": score}}
            for i, score in enumerate(scores)
        ],
        "pooled_metrics": {
            "vmaf": {"mean": 2.048323, "harmonic_mean": 1.961362}
        },
    }
    metrics = vq.parse_vmaf_json(payload, fps=25.0, window_seconds=1.0)
    assert metrics.frames == 50
    assert metrics.mean == pytest.approx(sum(scores) / len(scores))
    assert metrics.mean >= 99.0
    assert metrics.harmonic_mean is None
    assert metrics.min_window >= 99.0
    assert metrics.min_frame == pytest.approx(97.428381)
    assert metrics.max_frame == pytest.approx(100.0)
    assert metrics.min_window_start_frame == 0


def test_parse_vmaf_json_keeps_consistent_pooled_values_and_checks_pooled_out_of_range():
    scores = [90.0, 96.0, 94.0, 95.0, 92.0, 98.0]
    payload = {
        "frames": [
            {"frameNum": i, "metrics": {"vmaf": score}}
            for i, score in enumerate(scores)
        ],
        "pooled_metrics": {"vmaf": {"mean": 120.0, "harmonic_mean": -5.0}},
    }
    metrics = vq.parse_vmaf_json(payload, fps=3.0, window_seconds=1.0)
    assert metrics.mean == pytest.approx(sum(scores) / len(scores))
    assert metrics.harmonic_mean is None


def test_parse_vmaf_json_malformed_raises_value_error():
    with pytest.raises(ValueError):
        vq.parse_vmaf_json("{bad json")
    with pytest.raises(ValueError):
        vq.parse_vmaf_json({"frames": []})
    with pytest.raises(ValueError):
        vq.parse_vmaf_json({"frames": [{"metrics": {"adm": 1.0}}]})
    with pytest.raises(ValueError):
        vq.parse_vmaf_json({"frames": [{"metrics": {"vmaf": "nan"}}]})
    with pytest.raises(ValueError):
        vq.parse_vmaf_json({"frames": [{"metrics": {"vmaf": float("inf")}}]})
    with pytest.raises(ValueError):
        vq.parse_vmaf_json(123)  # type: ignore[arg-type]


def test_min_sliding_window_helper():
    best, start = vq.min_sliding_window([4.0, 1.0, 1.0, 4.0], 2)
    assert best == pytest.approx(1.0) and start == 1
    # 窗口大于帧数时整段为一个窗口。
    best2, start2 = vq.min_sliding_window([1.0, 3.0, 5.0], 10)
    assert best2 == pytest.approx(3.0) and start2 == 0
    # 窗口 1 帧取最低单帧。
    best3, start3 = vq.min_sliding_window([5.0, 2.0, 4.0], 1)
    assert best3 == pytest.approx(2.0) and start3 == 1
    with pytest.raises(ValueError):
        vq.min_sliding_window([], 1)
    with pytest.raises(ValueError):
        vq.min_sliding_window([1.0, float("nan")], 1)


def test_parse_ssim_stats_per_frame_and_summary():
    # Y 与 All 刻意不同，确认取 All 字段；fps=2 -> 2 帧窗口。
    text = "\n".join([
        "n:1 Y:0.980000 U:0.990000 V:0.995000 All:0.985000 (18.2)",
        "n:2 Y:0.995000 U:0.999000 V:0.999000 All:0.990000 (20.0)",
        "n:3 Y:0.999000 U:0.999000 V:0.999000 All:0.999000 (30.0)",
        "n:4 Y:0.970000 U:0.990000 V:0.990000 All:0.980000 (17.0)",
    ])
    metrics = vq.parse_ssim_stats(text, fps=2.0, window_seconds=1.0)
    assert metrics.metric == "ssim"
    assert metrics.frames == 4
    assert metrics.mean == pytest.approx((0.985 + 0.990 + 0.999 + 0.980) / 4.0)
    # 2 帧窗口：(0.985+0.990)/2=0.9875, (0.990+0.999)/2=0.9945, (0.999+0.980)/2=0.9895
    assert metrics.min_window == pytest.approx(0.9875)
    assert metrics.min_window_start_frame == 0
    assert metrics.min_frame == pytest.approx(0.980)
    assert metrics.max_frame == pytest.approx(0.999)

    # 乱序 n 也要按 n 排序。
    unordered = "n:2 Y:0.0 All:0.900000 (1)\nn:1 Y:0.0 All:0.980000 (1)\n"
    metrics_u = vq.parse_ssim_stats(unordered, fps=10.0)
    assert metrics_u.frames == 2
    assert metrics_u.mean == pytest.approx((0.980 + 0.900) / 2.0)

    # 只有摘要行时回退：frames=0，min_window == mean。
    summary = "[Parsed_ssim_2 @ 0x1] SSIM Y:0.991000 (20.5) U:0.99 V:0.99 All:0.990500 (20.2)\n"
    metrics_s = vq.parse_ssim_stats(summary, fps=25.0)
    assert metrics_s.mean == pytest.approx(0.9905)
    assert metrics_s.min_window == pytest.approx(0.9905)
    assert metrics_s.frames == 0

    with pytest.raises(ValueError):
        vq.parse_ssim_stats("")
    with pytest.raises(ValueError):
        vq.parse_ssim_stats("no stats here")


# ---------------------------------------------------------------------------
# ffmpeg 参数构造
# ---------------------------------------------------------------------------


def test_reference_extract_args_are_frame_accurate_lossless_and_video_only():
    tools = ToolSet(ffmpeg="/bin/ffmpeg")
    probe = _probe(width=1920, height=1080)
    segment = vq.PreviewSegment(1.25, 1.5)
    args = vq.build_reference_extract_args(
        tools, "/src/video.mp4", "/tmp/ref.mkv", segment, probe,
    )
    assert args[0] == "/bin/ffmpeg"
    assert "copy" not in args and not any("copy" in token for token in args)
    assert "-c:v" in args and args[args.index("-c:v") + 1] == "ffv1"
    assert args[args.index("-ss") + 1] == "1.250000"
    assert args[args.index("-t") + 1] == "1.500000"
    assert args.index("-ss") < args.index("-i")
    assert "-map" in args and args[args.index("-map") + 1] == "0:v:0"
    for flag in ("-an", "-sn", "-dn"):
        assert flag in args
    assert args[args.index("-f") + 1] == "matroska"
    assert args[args.index("-fps_mode") + 1] == "passthrough"

    hdr_probe = _probe(
        width=3840, height=2160, pixel_format="yuv420p10le", bit_depth=10,
        color_primaries="bt2020", color_transfer="smpte2084", color_space="bt2020nc",
        color_range="tv",
    )
    hdr_args = vq.build_reference_extract_args(
        tools, "/src/hdr.mkv", "/tmp/ref.mkv", vq.PreviewSegment(0.0, 1.0), hdr_probe,
    )
    assert hdr_args[hdr_args.index("-pix_fmt") + 1] == "yuv420p10le"
    assert "-color_primaries" in hdr_args
    assert hdr_args[hdr_args.index("-color_trc") + 1] == "smpte2084"


def test_preview_encode_args_x265_sdr_and_hdr_metadata():
    tools = ToolSet(ffmpeg="/bin/ffmpeg")
    probe = _probe(
        width=1920, height=1080,
        video_tags={"name": "Main"},
    )
    args = vq.build_preview_encode_args(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", probe,
        backend="x265", mode="crf", value=24, x265_preset="fast",
    )
    assert args[0] == "/bin/ffmpeg"
    assert args[args.index("-map") + 1] == "0:v:0"
    for flag in ("-an", "-sn", "-dn"):
        assert flag in args
    assert "-c:a" not in args
    assert args[args.index("-c:v") + 1] == "libx265"
    assert args[args.index("-preset") + 1] == "fast"
    assert args[args.index("-crf") + 1] == "24"
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"
    assert args[args.index("-x265-params") + 1] == "log-level=error"
    assert "-metadata:s:0" in args
    assert args[args.index("-metadata:s:0") + 1] == "title=Main"
    assert args[args.index("-f") + 1] == "mp4"
    assert args[args.index("-fps_mode") + 1] == "passthrough"

    hdr_probe = _probe(
        pixel_format="yuv420p10le", bit_depth=10,
        color_primaries="bt2020", color_transfer="smpte2084",
        color_space="bt2020nc", color_range="tv",
    )
    hdr_args = vq.build_preview_encode_args(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", hdr_probe,
        backend="x265", x265_preset="medium", value=18,
    )
    assert hdr_args[hdr_args.index("-crf") + 1] == "18"
    assert hdr_args[hdr_args.index("-pix_fmt") + 1] == "yuv420p10le"
    assert "hdr10=1" in hdr_args[hdr_args.index("-x265-params") + 1]
    assert hdr_args[hdr_args.index("-color_primaries") + 1] == "bt2020"
    assert hdr_args[hdr_args.index("-color_trc") + 1] == "smpte2084"
    assert hdr_args[hdr_args.index("-colorspace") + 1] == "bt2020nc"
    assert hdr_args[hdr_args.index("-color_range") + 1] == "tv"


def test_full_range_video_args_keep_full_range_filter_and_metadata():
    tools = ToolSet(ffmpeg="/bin/ffmpeg")
    probe = _probe(
        pixel_format="yuvj420p", color_range="pc",
        color_primaries="bt709", color_transfer="bt709", color_space="bt709",
    )
    ref_args = vq.build_reference_extract_args(
        tools, "/src/full.mp4", "/tmp/ref.mkv", vq.PreviewSegment(0.0, 1.0), probe,
    )
    assert ref_args[ref_args.index("-vf") + 1] == "scale=in_range=full:out_range=full"
    assert ref_args[ref_args.index("-color_range") + 1] == "pc"
    preview_args = vq.build_preview_encode_args(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", probe,
        backend="x265", x265_preset="medium", value=18,
    )
    assert preview_args[preview_args.index("-vf") + 1] == "scale=in_range=full:out_range=full"
    assert preview_args[preview_args.index("-color_range") + 1] == "pc"
    # 显式 tv 源不插入 full-range 滤镜。
    tv_probe = _probe(pixel_format="yuv420p", color_range="tv")
    tv_args = vq.build_preview_encode_args(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", tv_probe,
        backend="x265", x265_preset="medium", value=18,
    )
    assert "-vf" not in tv_args


def test_preview_encode_args_hardware_backends_and_hwaccel():
    tools = ToolSet(ffmpeg="/bin/ffmpeg")
    probe = _probe(width=1920, height=1080)

    nvenc = vq.build_preview_encode_args(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", probe,
        backend="nvenc", mode="cq", value=23, nvenc_tune="uhq",
        hwaccel="cuda",
    )
    assert nvenc[0] == "/bin/ffmpeg"
    assert nvenc.index("-hwaccel") < nvenc.index("-i")
    assert nvenc[nvenc.index("-hwaccel") + 1] == "cuda"
    assert nvenc[nvenc.index("-c:v") + 1] == "hevc_nvenc"
    assert nvenc[nvenc.index("-tune") + 1] == "uhq"
    assert nvenc[nvenc.index("-rc") + 1] == "vbr"
    assert nvenc[nvenc.index("-cq") + 1] == "23"
    assert nvenc[nvenc.index("-b:v") + 1] == "0"
    assert nvenc[nvenc.index("-pix_fmt") + 1] == "yuv420p"
    assert "-x265-params" not in nvenc
    assert "-c:a" not in nvenc and "-an" in nvenc

    vt = vq.build_preview_encode_args(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", probe,
        backend="videotoolbox", value=62, hwaccel="videotoolbox",
    )
    assert vt[vt.index("-c:v") + 1] == "hevc_videotoolbox"
    assert vt[vt.index("-q:v") + 1] == "62"
    assert vt[vt.index("-allow_sw") + 1] == "0"
    assert vt[vt.index("-realtime") + 1] == "0"
    assert vt[vt.index("-prio_speed") + 1] == "0"
    assert vt[vt.index("-pix_fmt") + 1] == "yuv420p"

    with pytest.raises(ValueError):
        vq.build_preview_encode_args(
            tools, "a", "b", probe, backend="nvenc", mode="crf", value=23,
        )
    with pytest.raises(ValueError):
        vq.build_preview_encode_args(
            tools, "a", "b", probe, backend="x265", value=60,
        )
    with pytest.raises(ValueError):
        vq.build_preview_encode_args(
            tools, "a", "b", probe, backend="x265", value=24, x265_preset="placebo",
        )
    with pytest.raises(ValueError):
        vq.build_preview_encode_args(
            tools, "a", "b", probe, backend="unknown", value=24,
        )


def test_metric_command_normalizes_timestamps_and_uses_relative_log():
    tools = ToolSet(ffmpeg="/bin/ffmpeg")
    cmd = vq.build_metric_command(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", "vmaf",
        log_path="vmaf-check.json", n_threads=4,
    )
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.startswith(
        "[0:v]settb=AVTB,setpts=N[a];[1:v]settb=AVTB,setpts=N[b];[a][b]libvmaf="
    )
    assert "log_fmt=json" in graph
    assert "log_path=vmaf-check.json" in graph
    assert "n_threads=4" in graph
    # 两侧输入 + null 输出；没有流复制。libvmaf/ssim 要求失真视频在前、参考在后。
    assert cmd.count("-i") == 2
    assert cmd[cmd.index("-i") + 1] == "/tmp/preview.mp4"
    assert cmd[cmd.index("-i", cmd.index("-i") + 1) + 1] == "/tmp/ref.mkv"
    assert "copy" not in cmd
    assert cmd[cmd.index("-f") + 1] == "null"

    ssim_cmd = vq.build_metric_command(
        tools, "/tmp/ref.mkv", "/tmp/preview.mp4", "ssim",
        log_path="ssim-check.log",
    )
    ssim_graph = ssim_cmd[ssim_cmd.index("-filter_complex") + 1]
    assert ssim_graph == (
        "[0:v]settb=AVTB,setpts=N[a];[1:v]settb=AVTB,setpts=N[b];"
        "[a][b]ssim=stats_file=ssim-check.log"
    )
    with pytest.raises(ValueError):
        vq.build_metric_filter_graph("psnr", log_path="x")
    with pytest.raises(ValueError):
        vq.build_metric_filter_graph("vmaf", log_path="")


# ---------------------------------------------------------------------------
# 体积估算
# ---------------------------------------------------------------------------


def test_estimate_output_separates_video_and_passthrough_and_marks_estimate():
    probe = _probe(
        width=1920, height=1080, duration=10.0,
        bit_rate=5_000_000, total_bit_rate=5_200_000, size_bytes=10_000_000,
        audio_bit_rate=128_000,
    )
    estimate = vq.estimate_output(probe, 10_000_000, 4_000_000)
    assert estimate.video_bitrate_bps == 4_000_000
    assert estimate.predicted_video_bytes == 5_000_000
    # 音频 128kbps * 10s / 8 = 160000；不混入视频码率。
    assert estimate.predicted_passthrough_bytes == 160_000
    expected_overhead = int(round((5_000_000 + 160_000) * vq.CONTAINER_OVERHEAD_RATIO))
    assert estimate.predicted_container_overhead_bytes == expected_overhead
    expected_output = 5_000_000 + 160_000 + expected_overhead
    assert estimate.predicted_output_bytes == expected_output
    assert estimate.predicted_saving_ratio == pytest.approx(
        (10_000_000 - expected_output) / 10_000_000
    )
    assert estimate.is_estimate is True
    assert "估算" in estimate.note and "误差" in estimate.note

    # 无音频时透传字节为 0，视频码率/字节不变。
    video_only = _probe(audio_bit_rate=None, total_bit_rate=5_000_000)
    estimate2 = vq.estimate_output(video_only, 10_000_000, 4_000_000)
    assert estimate2.predicted_video_bytes == 5_000_000
    assert estimate2.predicted_passthrough_bytes == 0
    assert estimate2.predicted_output_bytes > 5_000_000


def test_estimate_output_unknown_audio_rate_falls_back_to_total_residual():
    probe = _probe(
        duration=10.0, bit_rate=5_000_000, total_bit_rate=6_000_000,
        size_bytes=20_000_000, audio_bit_rate=None, subtitle=True,
    )
    estimate = vq.estimate_output(probe, 20_000_000, 4_000_000)
    # 总码率扣除视频码率后的 1Mbps 作为音频/字幕残留估计，不并入视频码率。
    assert estimate.predicted_video_bytes == 5_000_000
    assert estimate.predicted_passthrough_bytes == int(round(1_000_000 * 10.0 / 8.0))

    zero_source = vq.estimate_output(probe, 0, 4_000_000)
    assert zero_source.predicted_saving_ratio is None

    no_duration = _probe(duration=0.0)
    no_duration.primary_video.duration_seconds = None
    with pytest.raises(ValueError):
        vq.estimate_output(no_duration, 10_000_000, 4_000_000)
    with pytest.raises(ValueError):
        vq.estimate_output(probe, 10_000_000, 0)


# ---------------------------------------------------------------------------
# 候选搜索（注入 fake evaluator）
# ---------------------------------------------------------------------------


def _linear_evaluator(
    *,
    metric: str = "vmaf",
    intercept: float = 105.0,
    window_offset: float = 2.0,
    slope: float = 0.5,
    preview_bytes_base: int = 1_000_000,
    preview_bytes_slope: int = 10_000,
    preview_seconds: float = 4.0,
    calls: list | None = None,
):
    def evaluate(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        if calls is not None:
            calls.append(spec)
        mean = intercept - slope * spec.canonical_crf
        return vq.PreviewEvaluation(
            metrics=vq.PreviewMetrics(
                metric=metric,
                mean=mean,
                min_window=mean - window_offset,
                frames=100,
                fps=25.0,
            ),
            preview_bytes=preview_bytes_base - preview_bytes_slope * spec.canonical_crf,
            preview_seconds=preview_seconds,
        )

    return evaluate


def test_select_video_target_binary_search_and_estimates_with_fake_evaluator(tmp_path):
    probe = _probe(width=1920, height=1080, duration=10.0, size_bytes=10_000_000)
    calls: list[vq.CandidateSpec] = []
    evaluator = _linear_evaluator(calls=calls)
    decision = vq.select_video_target(
        ToolSet(), str(tmp_path / "unused.mp4"), probe,
        target_mode="lossless", backend="x265", x265_preset="fast",
        min_saving_ratio=0.10, evaluator=evaluator,
    )
    assert decision.fallback is False and decision.selected is True
    assert decision.target_mode == "lossless"
    assert decision.backend == "x265"
    assert decision.mode == "crf"
    # mean = 105 - 0.5*crf >= 96 -> crf <= 18；window = mean-2 >= 94 -> crf <= 18。
    assert decision.canonical_crf == 18
    assert decision.value == 18
    assert decision.used_metric == "vmaf"
    assert decision.mean_threshold == pytest.approx(96.0)
    assert decision.min_window_threshold == pytest.approx(94.0)
    assert decision.metrics is not None
    assert decision.metrics.mean == pytest.approx(96.0)
    assert decision.metrics.min_window == pytest.approx(94.0)
    assert decision.preview_bytes == 1_000_000 - 10_000 * 18
    assert decision.preview_seconds == pytest.approx(4.0)
    assert decision.preview_video_bitrate_bps == int(round(decision.preview_bytes * 8.0 / 4.0))
    assert decision.segments == vq.plan_preview_segments(10.0, 1920, 1080)
    assert decision.skipped is False and decision.skip_reason == ""
    assert decision.monotonicity_ok is True
    assert "估算值" in decision.reason and "误差" in decision.reason

    expected = vq.estimate_output(probe, 10_000_000, decision.preview_video_bitrate_bps)
    assert decision.predicted_output_bytes == expected.predicted_output_bytes
    assert decision.predicted_saving_ratio == pytest.approx(expected.predicted_saving_ratio)
    assert decision.predicted_video_bytes == expected.predicted_video_bytes
    assert decision.predicted_passthrough_bytes == expected.predicted_passthrough_bytes
    assert decision.estimate_is_estimate is True

    # 每个 canonical CRF 只评估一次（缓存），且候选数量受控。
    evaluated_crfs = [spec.canonical_crf for spec in calls]
    assert len(evaluated_crfs) == len(set(evaluated_crfs))
    assert len(evaluated_crfs) <= 6
    assert all(16 <= crf <= 24 for crf in evaluated_crfs)
    # 二分边界：18 通过，19 必须实测失败。
    by_crf = {c.canonical_crf: c for c in decision.candidates}
    assert by_crf[18].passed is True
    assert by_crf[19].passed is False


def test_select_video_target_low_gain_marks_skipped():
    probe = _probe(duration=10.0, size_bytes=10_000_000)
    evaluator = _linear_evaluator(
        preview_bytes_base=8_000_000, preview_bytes_slope=10_000,
    )
    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", backend="x265",
        min_saving_ratio=0.10, evaluator=evaluator,
        source_size_bytes=10_000_000,
    )
    assert decision.fallback is False and decision.skipped is True
    assert decision.skip_reason == "LOW_GAIN"
    assert decision.canonical_crf == 18
    assert decision.predicted_saving_ratio is not None
    assert decision.predicted_saving_ratio < 0.10
    assert "低收益" in decision.reason
    assert "估算误差余量" in decision.reason


def test_select_video_target_preflight_skip_keeps_safety_margin():
    """预估节省略低于门槛但高于保守跳过线时不预检跳过，避免抽段高估码率误跳过。"""
    probe = _probe(
        duration=10.0, size_bytes=10_000_000, audio_bit_rate=None,
        total_bit_rate=None,
    )
    # preview_seconds=4、duration=10：video_bytes = preview_bytes * 2.5，
    # 输出再乘 1.005 封装余量。3.75MB -> 预估节省约 5.8%；3.85MB -> 约 3.3%。
    near_threshold = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", backend="x265", min_saving_ratio=0.10,
        evaluator=_linear_evaluator(
            preview_bytes_base=3_750_000, preview_bytes_slope=0,
            preview_seconds=4.0,
        ),
        source_size_bytes=10_000_000,
    )
    assert vq.PREFLIGHT_LOW_GAIN_MARGIN == pytest.approx(0.05)
    assert near_threshold.fallback is False
    assert near_threshold.predicted_saving_ratio == pytest.approx(0.0578125)
    assert near_threshold.skipped is False
    assert near_threshold.skip_reason == ""
    assert "保守跳过线" in near_threshold.reason
    assert "继续整片编码" in near_threshold.reason

    clearly_low = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", backend="x265", min_saving_ratio=0.10,
        evaluator=_linear_evaluator(
            preview_bytes_base=3_850_000, preview_bytes_slope=0,
            preview_seconds=4.0,
        ),
        source_size_bytes=10_000_000,
    )
    assert clearly_low.fallback is False
    assert clearly_low.predicted_saving_ratio == pytest.approx(0.0326875)
    assert clearly_low.skipped is True
    assert clearly_low.skip_reason == "LOW_GAIN"
    assert "预检跳过线为 5%" in clearly_low.reason
    assert "低收益" in clearly_low.reason

    # 门槛低于安全余量时预检跳过线为 0：仅预估负节省在预检阶段跳过。
    tiny_threshold = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", backend="x265", min_saving_ratio=0.02,
        evaluator=_linear_evaluator(
            preview_bytes_base=3_900_000, preview_bytes_slope=0,
            preview_seconds=4.0,
        ),
        source_size_bytes=10_000_000,
    )
    assert tiny_threshold.predicted_saving_ratio is not None
    assert tiny_threshold.predicted_saving_ratio > 0
    assert tiny_threshold.skipped is False


def test_select_video_target_hardware_backends_map_native_params():
    probe = _probe(duration=10.0)
    for backend, expected_mode in (
        ("nvenc", "cq"),
        ("videotoolbox", "q:v"),
    ):
        calls: list[vq.CandidateSpec] = []
        decision = vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", backend=backend, nvenc_tune="hq",
            min_saving_ratio=0.0, evaluator=_linear_evaluator(calls=calls),
        )
        assert decision.fallback is False
        assert decision.backend == backend
        assert decision.canonical_crf == 18
        assert decision.mode == expected_mode
        expected = hardware_quality_params(backend, 18)
        assert decision.value == expected["value"]
        assert all(spec.mode == expected_mode for spec in calls)
        assert all(spec.backend == backend for spec in calls)
        # 候选原生值必须与 hardware_quality_params 一致。
        for spec in calls:
            mapped = hardware_quality_params(backend, spec.canonical_crf)
            assert spec.value == mapped["value"]


def test_select_video_target_explicit_thresholds_range_and_custom_mode():
    probe = _probe(duration=10.0)
    # mean = 110 - 0.7*crf >= 91 -> crf <= 27.14；window = mean-2 >= 89 -> crf <= 27.14。
    evaluator = _linear_evaluator(intercept=110.0, slope=0.7, window_offset=2.0)
    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="custom",
        crf_range=(22, 28),
        mean_threshold=91.0,
        min_window_threshold=89.0,
        min_saving_ratio=0.0,
        evaluator=evaluator,
    )
    assert decision.fallback is False
    assert decision.canonical_crf == 27
    assert decision.mean_threshold == pytest.approx(91.0)
    assert decision.min_window_threshold == pytest.approx(89.0)
    assert all(22 <= c.canonical_crf <= 28 for c in decision.candidates)

    with pytest.raises(ValueError):
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="custom", evaluator=evaluator,
        )
    with pytest.raises(ValueError):
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", crf_range=(30, 20), evaluator=evaluator,
        )
    with pytest.raises(ValueError):
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", backend="bad", evaluator=evaluator,
        )
    with pytest.raises(ValueError):
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", min_saving_ratio=1.5, evaluator=evaluator,
        )


def test_select_video_target_ssim_profile_thresholds_with_fake_evaluator():
    probe = _probe(duration=10.0)
    # lossless ssim 阈值 (0.992, 0.990)
    # mean = 1.02 - 0.0012*crf -> crf 20: 0.996；window=mean-0.005 -> 0.991；crf 21: mean 0.9948，window 0.9898 失败。
    evaluator = _linear_evaluator(
        metric="ssim", intercept=1.02, slope=0.0012,
        window_offset=0.005, preview_bytes_base=900_000, preview_bytes_slope=5_000,
    )
    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", backend="x265",
        min_saving_ratio=0.0, evaluator=evaluator,
    )
    assert decision.fallback is False
    assert decision.used_metric == "ssim"
    assert decision.mean_threshold == pytest.approx(0.992)
    assert decision.min_window_threshold == pytest.approx(0.990)
    assert decision.canonical_crf == 20
    assert decision.metrics is not None
    assert decision.metrics.mean >= 0.992 - 1e-9
    assert decision.metrics.min_window >= 0.990 - 1e-9


def test_select_video_target_invalid_duration_falls_back_without_evaluating():
    probe = _probe(duration=0.0)
    probe.primary_video.duration_seconds = None
    called: list[vq.CandidateSpec] = []

    def evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        called.append(spec)
        raise AssertionError("invalid duration must not evaluate candidates")

    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", evaluator=evaluator,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "invalid_duration"
    assert decision.selected is False
    assert decision.segments == []
    assert called == []

    with pytest.raises(vq.VideoQualitySelectionError) as exc_info:
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", evaluator=evaluator, allow_fallback=False,
        )
    assert exc_info.value.reason == "invalid_duration"


def test_select_video_target_no_candidate_passes_and_allow_fallback_false():
    probe = _probe(duration=10.0)
    evaluator = _linear_evaluator(intercept=80.0, slope=0.5, window_offset=2.0)
    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", backend="x265",
        min_saving_ratio=0.0, evaluator=evaluator,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "quality_threshold_unmet"
    assert decision.failed_reason
    assert decision.selected is False
    assert decision.metrics is None
    assert decision.used_metric == "vmaf"
    assert decision.candidates and all(not c.passed for c in decision.candidates)

    with pytest.raises(vq.VideoQualitySelectionError) as exc_info:
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", backend="x265",
            min_saving_ratio=0.0, evaluator=evaluator,
            allow_fallback=False,
        )
    assert exc_info.value.reason == "quality_threshold_unmet"
    assert exc_info.value.decision is not None
    assert exc_info.value.decision.fallback is True


def test_select_video_target_cancellation_and_evaluator_errors():
    probe = _probe(duration=10.0)
    decided: list[vq.CandidateSpec] = []

    def evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        decided.append(spec)
        return _linear_evaluator()(spec)

    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", evaluator=evaluator,
        cancel_check=lambda: True,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "cancelled"
    assert decision.cancelled is True
    assert decided == []

    with pytest.raises(vq.VideoQualitySelectionError) as exc_info:
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", evaluator=evaluator,
            cancel_check=lambda: True, allow_fallback=False,
        )
    assert exc_info.value.reason == "cancelled"

    # 评估器抛超时 -> fallback reason=timeout。
    def timeout_evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        raise TimeoutError("slow")

    timed_out = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", evaluator=timeout_evaluator,
    )
    assert timed_out.fallback is True
    assert timed_out.fallback_reason == "timeout"
    assert "超时" in timed_out.failed_reason

    # 显式评估错误原因保留（如帧数不一致）。
    def mismatch_evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        raise vq.VideoQualityEvaluationError("帧数不等", reason="frame_count_mismatch")

    mismatch = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", evaluator=mismatch_evaluator,
    )
    assert mismatch.fallback is True
    assert mismatch.fallback_reason == "frame_count_mismatch"
    assert "帧数" in mismatch.failed_reason


def test_select_video_target_non_monotonic_quality_marks_warning_but_keeps_verified():
    probe = _probe(duration=10.0)

    def wobbly_evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        crf = spec.canonical_crf
        # 更高 CRF（更低质量档）反而测得更高分 -> 非单调；两者都通过阈值。
        mean = 96.0 if crf == 20 else 97.0
        return vq.PreviewEvaluation(
            metrics=vq.PreviewMetrics(
                metric="vmaf", mean=mean, min_window=mean - 1.0,
                frames=50, fps=25.0,
            ),
            preview_bytes=500_000 - crf * 1000,
            preview_seconds=2.0,
        )

    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", crf_range=(20, 21),
        mean_threshold=95.0, min_window_threshold=93.0,
        min_saving_ratio=0.0, evaluator=wobbly_evaluator,
    )
    assert decision.fallback is False
    assert decision.monotonicity_ok is False
    assert "单调性" in decision.reason
    assert decision.canonical_crf == 21
    # 选中候选本身必须实测满足阈值（即使质量序列非单调）。
    assert decision.metrics is not None
    assert decision.metrics.mean >= 95.0
    assert decision.metrics.min_window >= 93.0


# ---------------------------------------------------------------------------
# 真实合成视频集成测试
# ---------------------------------------------------------------------------


def _tools_or_skip() -> ToolSet:
    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("ffmpeg/ffprobe not available")
    return tools


def _require_encoder(tools: ToolSet, name: str) -> None:
    result = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-encoders"],
        capture_output=True, text=True,
    )
    if name not in (result.stdout or ""):
        pytest.skip(f"ffmpeg lacks {name}")


def _make_synthetic_source(
    tools: ToolSet, path: str, *,
    width: int = 640, height: int = 360,
    duration: float = 1.2, rate: int = 25,
) -> None:
    result = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={rate}:duration={duration}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "10",
        "-pix_fmt", "yuv420p", "-an", path,
    ], capture_output=True, text=True)
    if result.returncode != 0 or not os.path.isfile(path):
        pytest.skip("cannot generate synthetic source: " + (result.stderr or "")[:300])


def _track_tempdirs(monkeypatch, base: str) -> list[str]:
    created: list[str] = []
    real_mkdtemp = tempfile.mkdtemp

    def fake_mkdtemp(prefix=None, dir=None):
        target_dir = base if dir is None else dir
        path = real_mkdtemp(prefix=prefix, dir=target_dir)
        created.append(path)
        return path

    monkeypatch.setattr(vq.tempfile, "mkdtemp", fake_mkdtemp)
    return created


def test_real_vmaf_selection_on_synthetic_video_and_temp_cleanup(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not support["vmaf"]:
        pytest.skip("ffmpeg lacks libvmaf")

    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    assert probe.duration_seconds > 0

    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.10,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.selected is True
    assert decision.used_metric == "vmaf"
    assert decision.mode == "crf" and decision.value == decision.canonical_crf
    assert 16 <= decision.canonical_crf <= 24
    assert decision.metrics is not None
    assert decision.metrics.metric == "vmaf"
    assert decision.metrics.frames > 0
    assert decision.metrics.mean >= decision.mean_threshold
    assert decision.metrics.min_window >= decision.min_window_threshold
    assert "SSIM" in decision.reason
    # 自动指标模式同时要求 SSIM，避免 VMAF 高运动/细纹理盲区。
    assert decision.secondary_metric == "ssim"
    assert decision.secondary_metrics is not None
    assert decision.secondary_metrics.metric == "ssim"
    assert decision.secondary_metrics.frames > 0
    assert decision.secondary_metrics.mean >= decision.secondary_mean_threshold
    assert decision.secondary_metrics.min_window >= decision.secondary_min_window_threshold
    assert decision.segments == vq.plan_preview_segments(
        probe.duration_seconds,
        probe.primary_video.width, probe.primary_video.height,
    )
    assert decision.preview_bytes > 0
    assert decision.preview_seconds > 0
    assert decision.predicted_output_bytes is not None and decision.predicted_output_bytes > 0
    assert decision.predicted_saving_ratio is not None
    assert decision.skipped is False
    assert "估算值" in decision.reason

    # 二分边界：若非上限候选，则更高一档 CRF 已实测失败。
    if decision.canonical_crf < 24:
        by_crf = {c.canonical_crf: c for c in decision.candidates}
        assert decision.canonical_crf + 1 in by_crf
        assert by_crf[decision.canonical_crf + 1].passed is False

    # 临时目录与预览文件均已清理。
    assert created and all(not os.path.exists(path) for path in created)
    leftovers = [p for p in os.listdir(tmp_path) if p.startswith("mediaslim-vq-")]
    assert leftovers == []


def test_auto_dual_metric_rejects_candidate_that_only_passes_vmaf(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": True, "ssim": True},
    )

    def fake_measure(tools, reference_path, candidate_path, metric, **kwargs):
        if metric == "vmaf":
            return vq.PreviewMetrics(
                metric="vmaf", mean=99.0, min_window=98.0, frames=30, fps=25.0,
            )
        return vq.PreviewMetrics(
            metric="ssim", mean=0.980, min_window=0.979, frames=30, fps=25.0,
        )

    monkeypatch.setattr(vq, "measure_preview_metrics", fake_measure)
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    # VMAF 全部通过，但 SSIM 未达 lossless 阈值：候选不得通过，回退基线。
    assert decision.fallback is True
    assert decision.fallback_reason == "quality_threshold_unmet"
    assert decision.used_metric == "vmaf"
    assert decision.secondary_metric == "ssim"
    assert decision.candidates and all(not c.passed for c in decision.candidates)
    assert all(c.secondary_metrics is not None for c in decision.candidates)


def test_real_ssim_fallback_when_vmaf_unavailable(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not support["ssim"]:
        pytest.skip("ffmpeg lacks ssim")

    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": False, "ssim": True},
    )
    created = _track_tempdirs(monkeypatch, str(tmp_path))

    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.10,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.used_metric == "ssim"
    assert decision.metric_fallback is True
    assert decision.metric_fallback_reason
    assert decision.mean_threshold == pytest.approx(0.992)
    assert decision.min_window_threshold == pytest.approx(0.990)
    assert decision.metrics is not None
    assert decision.metrics.metric == "ssim"
    assert decision.metrics.frames > 0
    assert decision.metrics.mean >= 0.992
    assert decision.metrics.min_window >= 0.990
    assert "SSIM" in decision.reason
    assert created and all(not os.path.exists(path) for path in created)


def test_real_no_metric_support_falls_back_gracefully(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": False, "ssim": False},
    )
    created = _track_tempdirs(monkeypatch, str(tmp_path))

    decision = vq.select_video_target(
        tools, str(source), probe, target_mode="lossless", backend="x265",
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "no_metric_support"
    assert decision.used_metric == "none"
    assert decision.metrics is None
    assert decision.selected is False
    assert decision.failed_reason
    # 未抽取参考片段，未创建临时目录。
    assert created == []

    with pytest.raises(vq.VideoQualitySelectionError) as exc_info:
        vq.select_video_target(
            tools, str(source), probe, target_mode="lossless", backend="x265",
            allow_fallback=False,
        )
    assert exc_info.value.reason == "no_metric_support"


def test_real_cancel_and_timeout_cleanup(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not support["vmaf"]:
        pytest.skip("ffmpeg lacks libvmaf")

    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source), width=320, height=240)
    probe = mediaprobe.probe_video(tools, str(source))

    # 取消：在抽取前即返回 fallback，不创建临时目录。
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    cancelled = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        cancel_check=lambda: True,
    )
    assert cancelled.fallback is True
    assert cancelled.fallback_reason == "cancelled"
    assert cancelled.cancelled is True
    assert created == []

    # 超时：候选编码超小超时 -> fallback timeout，子进程被终止且临时目录/文件清理。
    created.clear()
    timed_out = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        per_candidate_timeout=0.0001, total_budget=60.0,
    )
    assert timed_out.fallback is True
    assert timed_out.fallback_reason in ("timeout", "budget_exhausted")
    assert timed_out.selected is False
    assert timed_out.cancelled is False
    assert created
    assert all(not os.path.exists(path) for path in created)


# ---------------------------------------------------------------------------
# 工具自检
# ---------------------------------------------------------------------------


def test_video_metrics_selftest_missing_ffmpeg_is_reported_not_raised():
    report = tool_selftests.video_metrics_selftest(ToolSet())
    assert report["supported"] == {"vmaf": False, "ssim": False}
    assert report["ok"] is False
    assert "缺少 ffmpeg" in report["detail"]
    assert report["vmaf"]["ok"] is False and report["ssim"]["ok"] is False


def test_video_metrics_selftest_runs_with_available_filters():
    tools = discover_tools()
    if not tools.ffmpeg:
        pytest.skip("ffmpeg not available")
    support = vq.detect_video_metrics_support(tools)
    report = tool_selftests.video_metrics_selftest(tools)
    assert report["supported"] == support
    for metric_name in ("vmaf", "ssim"):
        entry = report[metric_name]
        if support[metric_name]:
            assert entry["supported"] is True
            assert entry["ok"] is True, entry["detail"]
            assert entry["mean"] is not None
            assert math.isfinite(entry["mean"])
            assert entry["detail"]
        else:
            assert entry["supported"] is False
            assert entry["ok"] is False
            assert entry["detail"]
    if support["vmaf"] or support["ssim"]:
        assert report["ok"] is True
    else:
        assert report["ok"] is False
    # 普通转换自检不因视频质量指标（仅用于自适应预览）被阻断。
    assert tool_selftests.validate_tools(tools, "video") == []


def test_cli_tools_json_reports_video_metrics(tmp_path, capsys, monkeypatch):
    from mediaslim import cli
    from mediaslim.hardware import HardwareCapability

    monkeypatch.setattr(cli, "discover_tools", lambda: ToolSet())
    monkeypatch.setattr(
        cli.hardware, "detect_hardware",
        lambda _tools: HardwareCapability(
            platform="macos", available=False, reason="test",
        ),
    )
    rc = cli.main(["--data-dir", str(tmp_path / "data"), "tools", "--json"])
    assert rc == 4
    data = json.loads(capsys.readouterr().out)
    assert "video_metrics" in data
    report = data["video_metrics"]
    assert report["supported"] == {"vmaf": False, "ssim": False}
    assert report["ok"] is False
    assert "缺少 ffmpeg" in report["detail"]


def test_select_video_target_auto_preset_matches_engine_defaults():
    probe = _probe(duration=10.0)
    calls: list[vq.CandidateSpec] = []
    lossless = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", x265_preset="auto",
        min_saving_ratio=0.0, evaluator=_linear_evaluator(calls=calls),
        crf_range=(20, 20),
    )
    assert lossless.x265_preset == "medium"
    general = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="general", x265_preset=None,
        min_saving_ratio=0.0, evaluator=_linear_evaluator(calls=calls),
        crf_range=(20, 20),
    )
    assert general.x265_preset == "fast"


def test_real_reference_vs_source_timestamp_normalization_has_no_framefail(tmp_path):
    """FFV1 参考片段与原视频逐帧像素一致；不同容器 timebase 下 VMAF/SSIM 不得错帧。

    回归：旧图 ``setpts=N/FRAME_RATE/TB`` 在 Matroska 1/1000 与 MP4 1/12800 之间
    产生 1ms 级浮点取整差异，framesync 会错配部分帧，VMAF 假性跌到 ~34。
    """
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    support = vq.detect_video_metrics_support(tools)
    if not (support["vmaf"] or support["ssim"]):
        pytest.skip("ffmpeg lacks libvmaf and ssim")

    source = tmp_path / "source.mp4"
    _make_synthetic_source(
        tools, str(source), width=640, height=360, duration=2.0, rate=25,
    )
    probe = mediaprobe.probe_video(tools, str(source))
    ref = tmp_path / "ref.mkv"
    seg = vq.plan_preview_segments(probe.duration_seconds, 640, 360)[0]
    result = subprocess.run(
        vq.build_reference_extract_args(tools, str(source), str(ref), seg, probe),
        capture_output=True, text=True,
    )
    assert result.returncode == 0 and ref.is_file(), result.stderr[:300]
    frames = vq.count_video_frames(tools, str(ref))
    assert frames >= 25

    if support["vmaf"]:
        metrics = vq.measure_preview_metrics(
            tools, str(ref), str(source), "vmaf",
            work_dir=str(tmp_path), fps=25.0,
        )
        assert metrics.frames == frames
        assert metrics.mean >= 99.0, metrics
        assert metrics.min_window >= 95.0, metrics
    if support["ssim"]:
        metrics = vq.measure_preview_metrics(
            tools, str(ref), str(source), "ssim",
            work_dir=str(tmp_path), fps=25.0,
        )
        assert metrics.frames == frames
        assert metrics.mean >= 0.998, metrics
        assert metrics.min_window >= 0.998, metrics


def test_real_selection_accepts_relative_source_path(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not (support["vmaf"] or support["ssim"]):
        pytest.skip("ffmpeg lacks libvmaf and ssim")

    source = tmp_path / "source.mp4"
    _make_synthetic_source(
        tools, str(source), width=640, height=360, duration=2.0, rate=25,
    )
    # 在 tmp_path 内工作并使用相对文件名，避免 Windows 上 tmp_path 与 cwd
    # 位于不同盘符时 os.path.relpath 抛 ValueError（跨盘符无法求相对路径）。
    monkeypatch.chdir(tmp_path)
    relative = source.name
    assert not os.path.isabs(relative)
    probe = mediaprobe.probe_video(tools, str(source))
    decision = vq.select_video_target(
        tools, relative, probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0, per_candidate_timeout=30.0, total_budget=90.0,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.selected is True
    assert decision.metrics is not None
    assert decision.metrics.frames == vq.count_video_frames(tools, str(source))
    assert decision.metrics.min_window >= decision.min_window_threshold


# ---------------------------------------------------------------------------
# 审查修复回归：时长口径、零帧段、VMAF 运行失败回退 SSIM、保留已验证候选、SSIM 摘要
# ---------------------------------------------------------------------------


def test_source_duration_prefers_video_stream_duration_and_estimate_uses_video_duration():
    probe = _probe(duration=10.0, audio_bit_rate=128_000)
    probe.duration_seconds = 10.0
    probe.primary_video.duration_seconds = 1.0
    assert vq._source_duration(probe) == pytest.approx(1.0)
    estimate = vq.estimate_output(probe, 10_000_000, 4_000_000)
    assert estimate.source_duration_seconds == pytest.approx(1.0)
    assert estimate.predicted_video_bytes == 500_000
    assert estimate.predicted_passthrough_bytes == 16_000
    # 视频流缺少时长时才回退容器时长。
    probe.primary_video.duration_seconds = None
    assert vq._source_duration(probe) == pytest.approx(10.0)


def test_select_video_target_no_video_stream_falls_back(tmp_path, monkeypatch):
    probe = VideoProbe(format_name="mp4", duration_seconds=5.0, size_bytes=1000)
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    calls: list[vq.CandidateSpec] = []

    def evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        calls.append(spec)
        raise AssertionError("no video stream must not evaluate candidates")

    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="lossless", evaluator=evaluator,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "no_video_stream"
    assert decision.selected is False
    assert decision.segments == []
    assert calls == []
    assert created == []

    with pytest.raises(vq.VideoQualitySelectionError) as exc_info:
        vq.select_video_target(
            ToolSet(), "/unused.mp4", probe,
            target_mode="lossless", evaluator=evaluator, allow_fallback=False,
        )
    assert exc_info.value.reason == "no_video_stream"


def test_select_video_target_keeps_verified_best_when_later_candidate_times_out():
    probe = _probe(duration=10.0)
    seen: list[int] = []
    linear = _linear_evaluator(intercept=108.0, slope=0.5, window_offset=2.0)

    def evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        seen.append(spec.canonical_crf)
        if spec.canonical_crf == 28:
            raise TimeoutError("slow candidate")
        return linear(spec)

    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="custom", crf_range=(16, 32),
        mean_threshold=95.0, min_window_threshold=93.0,
        min_saving_ratio=0.0, evaluator=evaluator,
    )
    # CRF 24 通过后 CRF 28 超时：必须保留已验证的 CRF 24，而不是回退基线。
    assert decision.fallback is False
    assert decision.selected is True
    assert decision.canonical_crf == 24
    assert decision.value == 24
    assert 24 in seen and 28 in seen
    by_crf = {c.canonical_crf: c for c in decision.candidates}
    assert by_crf[24].passed is True
    assert "后续候选评估中止" in decision.reason
    assert "保留已实测通过候选" in decision.reason


def test_select_video_target_cancellation_after_verified_candidate_aborts():
    probe = _probe(duration=10.0)
    cancelled = {"flag": False}
    linear = _linear_evaluator(intercept=108.0, slope=0.5, window_offset=2.0)

    def evaluator(spec: vq.CandidateSpec) -> vq.PreviewEvaluation:
        if spec.canonical_crf == 28:
            cancelled["flag"] = True
            raise vq.VideoQualityCancelled("已取消")
        return linear(spec)

    decision = vq.select_video_target(
        ToolSet(), "/unused.mp4", probe,
        target_mode="custom", crf_range=(16, 32),
        mean_threshold=95.0, min_window_threshold=93.0,
        min_saving_ratio=0.0, evaluator=evaluator,
        cancel_check=lambda: cancelled["flag"],
    )
    # 取消必须中止并传播，不能返回已通过候选。
    assert decision.fallback is True
    assert decision.fallback_reason == "cancelled"
    assert decision.cancelled is True
    assert decision.selected is False


def test_normalize_measured_metrics_accepts_ssim_summary_and_rejects_mismatch():
    summary = vq.PreviewMetrics(
        metric="ssim", mean=0.99, min_window=0.99, frames=0, fps=25.0,
    )
    normalized = vq._normalize_measured_metrics(summary, "ssim", 30)
    assert normalized.frames == 30
    assert normalized.mean == pytest.approx(0.99)
    assert normalized.min_window == pytest.approx(0.99)

    with pytest.raises(vq.VideoQualityEvaluationError) as exc_info:
        vq._normalize_measured_metrics(summary, "vmaf", 30)
    assert exc_info.value.reason == "metrics_failed"

    mismatch = vq.PreviewMetrics(
        metric="vmaf", mean=95.0, min_window=93.0, frames=29,
    )
    with pytest.raises(vq.VideoQualityEvaluationError) as mismatch_exc:
        vq._normalize_measured_metrics(mismatch, "vmaf", 30)
    assert mismatch_exc.value.reason == "metrics_failed"

    invalid = vq.PreviewMetrics(
        metric="ssim", mean=0.99, min_window=0.99, frames=-1,
    )
    with pytest.raises(vq.VideoQualityEvaluationError) as invalid_exc:
        vq._normalize_measured_metrics(invalid, "ssim", 30)
    assert invalid_exc.value.reason == "metrics_failed"


def test_cancel_mid_extract_cleans_temp_workdir(tmp_path, monkeypatch):
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": True, "ssim": True},
    )

    def cancel_tool(cmd, timeout, **kwargs):
        raise vq.VideoQualityCancelled("已取消")

    monkeypatch.setattr(vq, "_run_tool_progress", cancel_tool)
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x")
    probe = _probe(duration=10.0)
    decision = vq.select_video_target(
        ToolSet(ffmpeg="ffmpeg", ffprobe="ffprobe"), str(source), probe,
        target_mode="lossless", backend="x265",
        cancel_check=lambda: False,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "cancelled"
    assert decision.cancelled is True
    assert created and all(not os.path.exists(path) for path in created)


def test_real_vmaf_runtime_failure_switches_to_ssim(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    if not vq.detect_video_metrics_support(tools)["ssim"]:
        pytest.skip("ffmpeg lacks ssim")
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": True, "ssim": True},
    )
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))

    original_measure = vq.measure_preview_metrics
    calls: list[str] = []

    def fake_measure(tools_arg, reference_path, candidate_path, metric, **kwargs):
        calls.append(metric)
        if metric == "vmaf":
            raise vq.VideoQualityEvaluationError("VMAF 模型缺失", reason="metrics_failed")
        return original_measure(
            tools_arg, reference_path, candidate_path, metric, **kwargs,
        )

    monkeypatch.setattr(vq, "measure_preview_metrics", fake_measure)
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.selected is True
    assert decision.used_metric == "ssim"
    assert decision.metric_fallback is True
    assert "VMAF" in decision.metric_fallback_reason
    assert "SSIM" in decision.metric_fallback_reason
    assert decision.metrics is not None
    assert decision.metrics.metric == "ssim"
    assert decision.metrics.frames > 0
    assert calls and calls[0] == "vmaf" and "ssim" in calls
    assert "SSIM" in decision.reason
    assert created and all(not os.path.exists(path) for path in created)


def test_real_vmaf_and_ssim_runtime_failure_falls_back(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": True, "ssim": True},
    )
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    calls: list[str] = []

    def fail_measure(tools_arg, reference_path, candidate_path, metric, **kwargs):
        calls.append(metric)
        raise vq.VideoQualityEvaluationError(
            f"{metric.upper()} 指标运行失败", reason="metrics_failed",
        )

    monkeypatch.setattr(vq, "measure_preview_metrics", fail_measure)
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "metrics_failed"
    assert decision.selected is False
    # VMAF 运行失败后只重试一次 SSIM，不无限重试。
    assert calls == ["vmaf", "ssim"]
    assert created and all(not os.path.exists(path) for path in created)


def test_real_vmaf_timeout_does_not_switch_to_ssim(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": True, "ssim": True},
    )
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    calls: list[str] = []

    def timeout_measure(tools_arg, reference_path, candidate_path, metric, **kwargs):
        calls.append(metric)
        raise vq.VideoQualityEvaluationError("VMAF 执行超时", reason="timeout")

    monkeypatch.setattr(vq, "measure_preview_metrics", timeout_measure)
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    # 超时不属于指标计算失败：不切换 SSIM，避免重复耗时。
    assert decision.fallback is True
    assert decision.fallback_reason == "timeout"
    assert calls == ["vmaf"]
    assert created and all(not os.path.exists(path) for path in created)


def test_real_ssim_summary_metrics_are_accepted_by_selection(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": False, "ssim": True},
    )
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    source_frames = vq.count_video_frames(tools, str(source))

    def summary_measure(tools_arg, reference_path, candidate_path, metric, **kwargs):
        return vq.PreviewMetrics(
            metric="ssim", mean=0.999, min_window=0.999, frames=0,
            fps=float(kwargs.get("fps") or 25.0),
            window_seconds=float(kwargs.get("window_seconds") or 1.0),
        )

    monkeypatch.setattr(vq, "measure_preview_metrics", summary_measure)
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.selected is True
    assert decision.used_metric == "ssim"
    assert decision.metric_fallback is True
    assert decision.metrics is not None
    assert decision.metrics.frames == source_frames
    assert decision.metrics.mean >= decision.mean_threshold
    assert created and all(not os.path.exists(path) for path in created)


def test_real_selection_uses_video_stream_duration_with_long_audio_tail(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not (support["vmaf"] or support["ssim"]):
        pytest.skip("ffmpeg lacks libvmaf and ssim")

    source = tmp_path / "av.mp4"
    r = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=10",
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "fast", "-crf", "10",
        "-pix_fmt", "yuv420p", "-c:a", "aac", str(source),
    ], capture_output=True, text=True)
    if r.returncode != 0 or not source.exists():
        pytest.skip("cannot generate synthetic source: " + (r.stderr or "")[:300])

    probe = mediaprobe.probe_video(tools, str(source))
    assert probe.primary_video is not None
    assert probe.duration_seconds >= 9.0
    assert probe.primary_video.duration_seconds == pytest.approx(1.0, abs=0.1)

    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="general", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.selected is True
    assert decision.source_duration_seconds == pytest.approx(1.0, abs=0.15)
    assert len(decision.segments) == 1
    assert decision.segments[0].end_seconds <= 1.05
    assert decision.metrics is not None and decision.metrics.frames > 0
    assert created and all(not os.path.exists(path) for path in created)


def test_real_zero_frame_segment_is_skipped(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not (support["vmaf"] or support["ssim"]):
        pytest.skip("ffmpeg lacks libvmaf and ssim")

    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source), duration=2.0)
    probe = mediaprobe.probe_video(tools, str(source))
    monkeypatch.setattr(
        vq, "plan_preview_segments",
        lambda *a, **k: [
            vq.PreviewSegment(5.0, 0.5),
            vq.PreviewSegment(0.0, 1.0),
        ],
    )
    created = _track_tempdirs(monkeypatch, str(tmp_path))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="general", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision.fallback is False, decision.failed_reason
    assert decision.segments == [vq.PreviewSegment(0.0, 1.0)]
    assert decision.metrics is not None and decision.metrics.frames > 0

    # 所有抽段均为 0 帧：安全回退 zero_frames，不抛异常、不残留临时目录。
    monkeypatch.setattr(
        vq, "plan_preview_segments",
        lambda *a, **k: [vq.PreviewSegment(5.0, 0.5)],
    )
    decision_all_empty = vq.select_video_target(
        tools, str(source), probe,
        target_mode="general", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision_all_empty.fallback is True
    assert decision_all_empty.fallback_reason == "zero_frames"
    assert created and all(not os.path.exists(path) for path in created)


def test_real_very_short_video_handled_gracefully(tmp_path):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    support = vq.detect_video_metrics_support(tools)
    if not (support["vmaf"] or support["ssim"]):
        pytest.skip("ffmpeg lacks libvmaf and ssim")
    source = tmp_path / "tiny.mp4"
    r = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=0.04",
        "-c:v", "libx264", "-preset", "fast", "-crf", "10",
        "-pix_fmt", "yuv420p", "-an", str(source),
    ], capture_output=True, text=True)
    if r.returncode != 0 or not source.exists():
        pytest.skip("cannot generate synthetic source: " + (r.stderr or "")[:200])
    probe = mediaprobe.probe_video(tools, str(source))
    decision = vq.select_video_target(
        tools, str(source), probe,
        target_mode="general", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    if decision.fallback:
        assert decision.fallback_reason in (
            "zero_frames", "metrics_failed", "invalid_duration",
        )
    else:
        assert decision.selected is True
        assert decision.segments
        assert decision.segments[0].duration_seconds <= 0.05
        assert decision.metrics is not None and decision.metrics.frames > 0


def test_real_explicit_vmaf_runtime_failure_does_not_switch_to_ssim(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    _require_encoder(tools, "libx264")
    _require_encoder(tools, "libx265")
    monkeypatch.setattr(
        vq, "detect_video_metrics_support",
        lambda _tools: {"vmaf": True, "ssim": True},
    )
    source = tmp_path / "source.mp4"
    _make_synthetic_source(tools, str(source))
    probe = mediaprobe.probe_video(tools, str(source))
    calls: list[str] = []

    def fail_measure(tools_arg, reference_path, candidate_path, metric, **kwargs):
        calls.append(metric)
        raise vq.VideoQualityEvaluationError("VMAF 失败", reason="metrics_failed")

    monkeypatch.setattr(vq, "measure_preview_metrics", fail_measure)
    decision = vq.select_video_target(
        tools, str(source), probe, metric="vmaf",
        target_mode="lossless", backend="x265", x265_preset="ultrafast",
        min_saving_ratio=0.0,
    )
    assert decision.fallback is True
    assert decision.fallback_reason == "metrics_failed"
    assert calls == ["vmaf"]
