from __future__ import annotations

import re
import threading
import time

import pytest

import mediaslim.hardware as hw
from mediaslim.hardware import (
    HardwareCapability,
    clear_hardware_cache,
    detect_hardware,
    hardware_quality_params,
    is_supported_apple_chip,
    is_supported_nvidia_gpu,
    normalize_video_encoder,
)
from mediaslim.tools import ToolSet


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_hardware_cache()
    yield
    clear_hardware_cache()


def test_support_list_patterns():
    assert is_supported_nvidia_gpu("NVIDIA GeForce RTX 3060 Laptop GPU")
    assert is_supported_nvidia_gpu("NVIDIA GeForce RTX 4070 Ti SUPER")
    assert is_supported_nvidia_gpu("NVIDIA GeForce RTX 5070")
    assert not is_supported_nvidia_gpu("NVIDIA GeForce RTX 2080 Ti")
    assert not is_supported_nvidia_gpu("NVIDIA GeForce GTX 1660 SUPER")
    assert not is_supported_nvidia_gpu("NVIDIA RTX A4000")
    assert is_supported_apple_chip("Apple M1")
    assert is_supported_apple_chip("Apple M2 Pro")
    assert is_supported_apple_chip("Apple M4 Max")
    assert not is_supported_apple_chip("Apple M0")
    assert not is_supported_apple_chip("Intel(R) Core(TM) i7")
    assert normalize_video_encoder(None) == "software"
    assert normalize_video_encoder("HARDWARE") == "hardware"
    with pytest.raises(ValueError):
        normalize_video_encoder("auto")


def test_detect_nvidia_success_and_reason_cases(monkeypatch):
    monkeypatch.setattr(hw.sys, "platform", "win32")
    monkeypatch.setattr(hw, "_list_nvidia_gpu_names", lambda: ["NVIDIA GeForce RTX 4070"])
    monkeypatch.setattr(hw, "_ffmpeg_encoders", lambda ffmpeg: {"hevc_nvenc"})
    monkeypatch.setattr(hw, "_ffmpeg_hwaccels", lambda ffmpeg: {"cuda"})
    monkeypatch.setattr(hw, "_selftest_encode", lambda tools, backend: (True, ""))
    cap = detect_hardware(ToolSet(ffmpeg="ffmpeg", ffprobe="ffprobe"))
    assert isinstance(cap, HardwareCapability)
    assert cap.available is True and cap.backend == "nvenc"
    assert cap.encoder_name == "hevc_nvenc"
    assert "RTX 4070" in cap.gpu_name
    assert cap.conversion_ready == hw.HARDWARE_CONVERSION_ENABLED
    assert cap.encode_ready == hw.HARDWARE_ENCODE_ENABLED

    clear_hardware_cache()
    monkeypatch.setattr(hw, "_list_nvidia_gpu_names", lambda: ["NVIDIA GeForce RTX 2080"])
    cap_old = detect_hardware(ToolSet(ffmpeg="ffmpeg"))
    assert not cap_old.available and "RTX 30" in cap_old.reason

    clear_hardware_cache()
    monkeypatch.setattr(hw, "_list_nvidia_gpu_names", lambda: ["NVIDIA GeForce RTX 3060"])
    monkeypatch.setattr(hw, "_ffmpeg_encoders", lambda ffmpeg: set())
    cap_no_encoder = detect_hardware(ToolSet(ffmpeg="ffmpeg"))
    assert not cap_no_encoder.available and "hevc_nvenc" in cap_no_encoder.reason

    clear_hardware_cache()
    monkeypatch.setattr(hw, "_ffmpeg_encoders", lambda ffmpeg: {"hevc_nvenc"})
    monkeypatch.setattr(hw, "_selftest_encode", lambda tools, backend: (False, "driver missing"))
    cap_selftest = detect_hardware(ToolSet(ffmpeg="ffmpeg"))
    assert not cap_selftest.available and "自检失败" in cap_selftest.reason
    assert "driver missing" in cap_selftest.reason


def test_detect_apple_videotoolbox_success_and_intel_rejection(monkeypatch):
    monkeypatch.setattr(hw.sys, "platform", "darwin")
    monkeypatch.setattr(hw.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(hw, "_macos_chip_name", lambda: "Apple M2")
    monkeypatch.setattr(hw, "_ffmpeg_encoders", lambda ffmpeg: {"hevc_videotoolbox"})
    monkeypatch.setattr(hw, "_ffmpeg_hwaccels", lambda ffmpeg: {"videotoolbox"})
    monkeypatch.setattr(hw, "_selftest_encode", lambda tools, backend: (True, ""))
    cap = detect_hardware(ToolSet(ffmpeg="ffmpeg"))
    assert cap.available and cap.backend == "videotoolbox"
    assert cap.encoder_name == "hevc_videotoolbox"
    assert cap.gpu_name == "Apple M2"

    clear_hardware_cache()
    monkeypatch.setattr(hw.platform, "machine", lambda: "x86_64")
    cap_intel = detect_hardware(ToolSet(ffmpeg="ffmpeg"))
    assert not cap_intel.available and "Apple Silicon" in cap_intel.reason


def test_nvenc_selftest_uses_resolution_above_turing_minimum(monkeypatch):
    captured = {}

    class _Result:
        returncode = 1
        stdout = ""
        stderr = "probe-failed"

    def fake_run(cmd, timeout):
        captured["cmd"] = cmd
        return _Result()

    monkeypatch.setattr(hw, "_nvenc_tune_for_ffmpeg", lambda ffmpeg: "hq")
    monkeypatch.setattr(hw, "run_tool", fake_run)
    ok, detail = hw._selftest_encode(ToolSet(ffmpeg="ffmpeg"), "nvenc")
    assert ok is False and "probe-failed" in detail
    cmd = captured["cmd"]
    source = cmd[cmd.index("-i") + 1]
    match = re.search(r"size=(\d+)x(\d+)", source)
    assert match
    width, height = int(match.group(1)), int(match.group(2))
    # HEVC NVENC on Turing+ rejects widths below 129 with NV_ENC_ERR_INVALID_PARAM.
    assert width >= 130 and height >= 130
    assert width % 2 == 0 and height % 2 == 0


def test_nvenc_selftest_falls_back_to_hq_when_uhq_rejected(monkeypatch):
    tunes = []

    class _Result:
        def __init__(self, returncode, stderr):
            self.returncode = returncode
            self.stdout = ""
            self.stderr = stderr

    def fake_run(cmd, timeout):
        tune = cmd[cmd.index("-tune") + 1]
        tunes.append(tune)
        if tune == "uhq":
            return _Result(1, "InitializeEncoder failed: invalid param")
        with open(cmd[-1], "wb") as f:
            f.write(b"encoded")
        return _Result(0, "")

    monkeypatch.setattr(hw, "_nvenc_tune_for_ffmpeg", lambda ffmpeg: "uhq")
    monkeypatch.setattr(hw, "run_tool", fake_run)
    ok, detail = hw._selftest_encode(ToolSet(ffmpeg="ffmpeg"), "nvenc")
    assert ok is True and detail == ""
    assert tunes == ["uhq", "hq"]
    assert hw._TUNE_CACHE.get("ffmpeg") == "hq"


def test_nvenc_selftest_reports_failure_when_hq_also_fails(monkeypatch):
    tunes = []

    class _Result:
        returncode = 1
        stdout = ""
        stderr = "nvenc unavailable"

    def fake_run(cmd, timeout):
        tunes.append(cmd[cmd.index("-tune") + 1])
        return _Result()

    monkeypatch.setattr(hw, "_nvenc_tune_for_ffmpeg", lambda ffmpeg: "uhq")
    monkeypatch.setattr(hw, "run_tool", fake_run)
    ok, detail = hw._selftest_encode(ToolSet(ffmpeg="ffmpeg"), "nvenc")
    assert ok is False and "nvenc unavailable" in detail
    assert tunes == ["uhq", "hq"]
    assert "ffmpeg" not in hw._TUNE_CACHE


def test_hardware_encode_lock_serializes_threads():
    events = []

    def worker(tag):
        with hw.hardware_encode_lock():
            events.append((tag, "enter"))
            time.sleep(0.05)
            events.append((tag, "exit"))

    t1 = threading.Thread(target=worker, args=("a",))
    t2 = threading.Thread(target=worker, args=("b",))
    t1.start(); t2.start(); t1.join(); t2.join()
    # No interleaving: one worker enters and exits before the other enters.
    assert events[0][1] == "enter" and events[1][1] == "exit"
    assert events[0][0] == events[1][0]

def test_community_quality_mapping_standard_and_lossless():
    n18 = hardware_quality_params("nvenc", 18)
    assert n18["tier"] == "lossless" and n18["value"] == 20
    assert n18["standard_value"] == 21 and n18["mode"] == "cq"
    assert hardware_quality_params("nvenc", 20)["value"] == 23
    assert hardware_quality_params("nvenc", 24)["value"] == 27
    assert hardware_quality_params("nvenc", 27)["value"] == 30
    assert hardware_quality_params("nvenc", 0)["value"] == 19
    assert hardware_quality_params("nvenc", 51)["value"] == 51
    assert hardware_quality_params("nvenc", 18)["mapping_version"] == hw.HARDWARE_QUALITY_MAPPING_VERSION

    v18 = hardware_quality_params("videotoolbox", 18)
    assert v18["tier"] == "lossless" and v18["value"] == 68
    assert v18["standard_value"] == 64 and v18["mode"] == "q:v"
    assert hardware_quality_params("videotoolbox", 20)["value"] == 62
    assert hardware_quality_params("videotoolbox", 24)["value"] == 58
    assert hardware_quality_params("videotoolbox", 27)["value"] == 55
    assert hardware_quality_params("videotoolbox", 0)["value"] == 75
    assert hardware_quality_params("videotoolbox", 51)["value"] == 45
    with pytest.raises(ValueError):
        hardware_quality_params("qsv", 24)
