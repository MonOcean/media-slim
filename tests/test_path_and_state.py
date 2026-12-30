"""Python port of tests/MediaSlim.Tests/PathAndStateTests.cs."""

import pytest

from mediaslim.core.models import (
    CleanupMode,
    FileState,
    JobStatus,
    MediaMode,
    SpaceEstimateItem,
)
from mediaslim.core.path_policy import (
    PathPolicy,
    SpaceEstimator,
    cleanup_mode_description,
    cleanup_mode_name,
    comparison_key,
    create_temp_path,
    directory_of,
    get_backup_path,
    get_final_output_path,
    get_output_paths,
    is_application_file_name,
    is_excluded_directory_name,
    is_fingerprint_database_file_name,
    is_sidecar_file_name,
    is_temp_file_name,
    is_within_or_equal,
    paths_equal,
    split_parent,
    start_button_text,
    stem_of,
)
from mediaslim.core.state_machine import (
    JobStateRules,
    compute_counts,
    determine_terminal,
    file_state_label,
    is_cleanup_pending_or_active,
    is_converted_success,
    is_terminal_job_status,
    is_unresolved,
    job_status_label,
    may_schedule_cleanup,
    should_cancel_on_cancel_request,
)


# ---------------------------------------------------------------------------
# PathPolicyTests
# ---------------------------------------------------------------------------


def test_image_output_is_same_directory_webp_and_cleanup_target_is_original():
    p = get_output_paths(r"C:\Pics\Sub\A.JPG", MediaMode.IMAGE)
    assert p.final_output_path == "C:/Pics/Sub/A.webp"
    assert p.backup_path is None
    assert p.cleanup_target_path == r"C:\Pics\Sub\A.JPG"
    assert p.is_same_name_video is False


def test_same_name_video_uses_orig_backup_and_only_backup_is_cleanup_target():
    p = get_output_paths(r"C:\Pics\A.MP4", MediaMode.VIDEO)
    assert p.is_same_name_video is True
    assert p.final_output_path == "C:/Pics/A.mp4"
    assert p.backup_path == "C:/Pics/A.orig.mp4"
    assert p.cleanup_target_path == p.backup_path
    assert paths_equal(p.final_output_path, p.cleanup_target_path) is False
    assert paths_equal(
        p.backup_path,
        get_output_paths(r"C:\Pics\a.mp4", MediaMode.VIDEO).backup_path,
    )
    # The cleanup target must name the backup, never the new output.
    assert p.cleanup_target_path != p.final_output_path


def test_different_container_video_has_no_backup():
    p = get_output_paths(r"C:\Pics\A.MOV", MediaMode.VIDEO)
    assert p.is_same_name_video is False
    assert p.backup_path is None
    assert p.cleanup_target_path == r"C:\Pics\A.MOV"
    assert p.final_output_path == "C:/Pics/A.mp4"


def test_two_sources_can_map_to_the_same_target_but_never_overwrite():
    a = get_final_output_path(r"C:\Pics\A.jpg", MediaMode.IMAGE)
    b = get_final_output_path(r"C:\Pics\A.png", MediaMode.IMAGE)
    assert a == b
    assert a == "C:/Pics/A.webp"
    # No automatic numbering: both sources map to the exact same target.
    assert get_final_output_path(r"C:\Pics\A.jpg", MediaMode.IMAGE) == "C:/Pics/A.webp"


def test_comparison_respects_separator_boundaries_and_windows_case_rules():
    assert is_within_or_equal("/A", "/A")
    assert is_within_or_equal("/A", "/A/B/C.jpg")
    assert not is_within_or_equal("/A", "/AB/C.jpg")
    assert is_within_or_equal(
        r"\\server\share\photos", r"\\SERVER\SHARE\Photos\2024\a.jpg"
    )
    assert not is_within_or_equal(r"C:\A\\", r"C:\AB")
    assert paths_equal(r"C:\Pics\A.MP4", "c:/pics/a.mp4")
    assert not paths_equal(r"C:\Pics\A", r"C:\Pics\B")


def test_comparison_key_normalization():
    assert comparison_key(r"C:\Pics\A.MP4") == "C:/Pics/A.MP4"
    assert comparison_key("C://Pics//A.jpg") == "C:/Pics/A.jpg"
    assert comparison_key(r"C:\Pics\Sub\\") == "C:/Pics/Sub"
    assert comparison_key(r"C:\Pics\Sub\\") == comparison_key("C:/Pics/Sub")
    # Drive roots keep their trailing slash; a bare root is not trimmed either.
    assert comparison_key("C:/") == "C:/"
    assert comparison_key(r"C:\\") == "C:/"
    assert comparison_key("/") == "/"
    # UNC shares keep the double-slash prefix and are trimmed at the end only.
    assert comparison_key("\\\\server\\share\\") == "//server/share"
    assert comparison_key("\\\\server\\share\\").casefold() == comparison_key(
        "\\\\SERVER\\Share"
    ).casefold()
    # The UNC prefix is restored only for backslash UNC input (C# rule).
    assert comparison_key("//SERVER/Share") == "//SERVER/Share"
    assert comparison_key("") == ""
    assert comparison_key("   ") == ""
    assert comparison_key(None) == ""
    assert comparison_key(r"\\server\share\photos") == "//server/share/photos"


def test_excluded_names_and_application_files():
    for name in (
        "@eaDir",
        "#recycle",
        "$RECYCLE.BIN",
        "System Volume Information",
        ".Trash-1000",
    ):
        assert is_excluded_directory_name(name) is True
    assert is_excluded_directory_name("@EADIR") is True
    assert is_excluded_directory_name("$recycle.bin") is True
    assert is_excluded_directory_name(".trash-42") is True
    assert is_excluded_directory_name("Photos") is False
    assert is_excluded_directory_name("") is False
    assert is_excluded_directory_name(None) is False
    assert is_temp_file_name(".mediaslim.1234abcd-1234-1234-1234-1234abcd1234.tmp")
    assert is_temp_file_name(".MediaSlim.ABC.TMP")
    assert not is_temp_file_name("normal.tmp")
    assert not is_temp_file_name(".mediaslim..tmp")
    assert not is_temp_file_name("")
    assert is_fingerprint_database_file_name("file-fp.db")
    assert is_fingerprint_database_file_name("file-fp.db-wal")
    assert is_fingerprint_database_file_name("FILE-FP.DB-SHM")
    assert not is_fingerprint_database_file_name("file-fp.db.bak")
    assert is_application_file_name("file-fp.db-journal")
    assert not is_application_file_name("photo.jpg")
    assert is_sidecar_file_name("a.XMP")
    assert is_sidecar_file_name("a.aae")
    assert is_sidecar_file_name(".xmp")
    assert is_sidecar_file_name("a.AAE")
    assert not is_sidecar_file_name("a.xmp.bak")
    assert not is_sidecar_file_name("a.")
    assert not is_sidecar_file_name("")
    # C# class spelling remains available.
    assert PathPolicy.PathsEqual(r"C:\A", "c:/a")
    assert PathPolicy.IsSidecarFileName("a.xmp")


def test_temp_path_is_in_same_directory_and_has_unique_uuid_pattern():
    a = create_temp_path(r"C:\Pics\A.JPG")
    b = create_temp_path(r"C:\Pics\A.JPG")
    assert a != b
    assert a.startswith("C:/Pics/")
    directory, name = split_parent(a)
    assert directory == "C:/Pics"
    assert is_temp_file_name(name)
    assert name.startswith(".mediaslim.")
    assert name.endswith(".tmp")
    # The temp name never becomes a final output name by accident.
    assert name != "A.webp"
    fixed = create_temp_path(r"C:\Pics\A.JPG", "00000000-0000-0000-0000-000000000001")
    assert fixed == "C:/Pics/.mediaslim.00000000-0000-0000-0000-000000000001.tmp"
    assert create_temp_path("A.JPG").startswith(".mediaslim.")
    assert "/" not in create_temp_path("A.JPG")


def test_start_button_text_changes_with_cleanup_policy():
    assert start_button_text(CleanupMode.KEEP_SOURCE) == "开始转换（保留源文件）"
    assert start_button_text(CleanupMode.AFTER_CONVERSION) == "开始转换并清理"
    assert start_button_text(CleanupMode.ON_COMMIT) == "开始转换并清理"
    assert start_button_text(CleanupMode.KEEP_SOURCE) != start_button_text(
        CleanupMode.AFTER_CONVERSION
    )
    assert "不可恢复" in cleanup_mode_description(CleanupMode.AFTER_CONVERSION)
    assert "不可恢复" in cleanup_mode_description(CleanupMode.ON_COMMIT)
    assert "实际释放空间为 0" in cleanup_mode_description(CleanupMode.KEEP_SOURCE)
    assert cleanup_mode_name(CleanupMode.AFTER_CONVERSION) == "转换结束后统一清理"
    assert cleanup_mode_name(CleanupMode.ON_COMMIT) == "成功后立即入队清理"
    assert cleanup_mode_name(CleanupMode.KEEP_SOURCE) == "仅转换，保留源文件"
    assert start_button_text(CleanupMode.AfterConversion) == "开始转换并清理"


def test_space_estimates_depend_on_policy_and_quality():
    items = [
        SpaceEstimateItem(1_000_000, 82, MediaMode.IMAGE),
        SpaceEstimateItem(2_000_000, 24, MediaMode.VIDEO),
    ]
    after = SpaceEstimator.Estimate(items, CleanupMode.AFTER_CONVERSION)
    immediate = SpaceEstimator.Estimate(items, CleanupMode.ON_COMMIT)
    keep = SpaceEstimator.Estimate(items, CleanupMode.KEEP_SOURCE)
    assert after.peak_bytes == after.source_bytes + after.estimated_output_bytes
    assert keep.peak_bytes == keep.estimated_output_bytes
    assert immediate.peak_bytes <= after.peak_bytes
    assert immediate.peak_bytes >= keep.peak_bytes
    assert SpaceEstimator.EstimateOutputBytes(MediaMode.IMAGE, 1000, 90) > (
        SpaceEstimator.EstimateOutputBytes(MediaMode.IMAGE, 1000, 75)
    )
    assert SpaceEstimator.EstimateOutputBytes(MediaMode.VIDEO, 1000, 18) > (
        SpaceEstimator.EstimateOutputBytes(MediaMode.VIDEO, 1000, 27)
    )
    # Non-positive sources are ignored by the estimate.
    only_positive = SpaceEstimator.Estimate(
        [SpaceEstimateItem(0, 80, MediaMode.IMAGE), SpaceEstimateItem(-5, 80, MediaMode.IMAGE)]
        + items,
        CleanupMode.KEEP_SOURCE,
    )
    assert only_positive.source_bytes == after.source_bytes
    assert SpaceEstimator.EstimateOutputBytes(MediaMode.IMAGE, 0, 80) == 0
    assert SpaceEstimator.Estimate([], CleanupMode.AFTER_CONVERSION).peak_bytes == 0


def test_space_estimator_ratio_clamps_and_outputs():
    assert SpaceEstimator.EstimatedOutputRatio(MediaMode.IMAGE, 0) == 0.10
    assert SpaceEstimator.EstimatedOutputRatio(MediaMode.IMAGE, 100) == 0.54
    assert SpaceEstimator.EstimatedOutputRatio(MediaMode.VIDEO, 51) == 0.10
    assert SpaceEstimator.EstimatedOutputRatio(MediaMode.IMAGE, 500) == 1.0
    for mode in (MediaMode.IMAGE, MediaMode.VIDEO):
        for effective in (0, 18, 24, 40, 82, 100, 200):
            ratio = SpaceEstimator.EstimatedOutputRatio(mode, effective)
            assert 0.10 <= ratio <= 1.0
    assert SpaceEstimator.EstimateOutputBytes(MediaMode.IMAGE, 1000, 90) == 480
    assert SpaceEstimator.EstimateOutputBytes(MediaMode.VIDEO, 1000, 24) == 320
    assert SpaceEstimator.estimate is SpaceEstimator.Estimate


def test_space_estimator_segmented_image_model():
    def bounds(item):
        return SpaceEstimator.ItemOutputBounds(item)

    png_lossless = SpaceEstimateItem(
        1_000_000, 95, MediaMode.IMAGE, source_kind="PNG", preset="lossless"
    )
    low, point, high = bounds(png_lossless)
    assert low < point < high
    assert 650_000 <= point <= 800_000  # ~72% of source, not the old 51%
    bmp_lossless = SpaceEstimateItem(
        1_000_000, 95, MediaMode.IMAGE, source_kind="BMP", preset="lossless"
    )
    assert bounds(bmp_lossless)[1] < bounds(png_lossless)[1] * 0.3
    png_lossy = SpaceEstimateItem(
        1_000_000, 82, MediaMode.IMAGE, source_kind="PNG", preset="general"
    )
    assert bounds(png_lossy)[1] < bounds(png_lossless)[1]
    # Re-encoding a lower-quality JPEG at q95 can exceed the source size.
    jpeg_low = SpaceEstimateItem(
        1_000_000, 95, MediaMode.IMAGE, source_kind="JPEG", jpeg_quality=75,
        preset="lossless",
    )
    assert bounds(jpeg_low)[1] > 1_200_000
    jpeg_high = SpaceEstimateItem(
        1_000_000, 95, MediaMode.IMAGE, source_kind="JPEG", jpeg_quality=89,
        preset="lossless",
    )
    assert bounds(jpeg_high)[1] < 1_000_000


def test_space_estimator_segmented_video_model():
    pixels, fps, bppf = 1920 * 1080, 30.0, 0.08
    duration = 900_000 * 8 / (bppf * pixels * fps)
    base_kwargs = dict(
        source_kind="MP4", source_codec="h264", bppf=bppf,
        pixel_count=pixels, fps=fps, duration_seconds=duration,
        passthrough_bytes=100_000, preset="lossless",
    )
    lossless = SpaceEstimateItem(
        1_000_000, 18, MediaMode.VIDEO, x265_preset="medium", **base_kwargs
    )
    low, point, high = SpaceEstimator.ItemOutputBounds(lossless)
    assert low < point < high
    # CRF18 with a typical H.264 bppf should predict little saving, not 59%.
    assert 850_000 <= point <= 1_000_000
    assert point >= 100_000  # copied audio never shrinks
    general = SpaceEstimateItem(
        1_000_000, 24, MediaMode.VIDEO, x265_preset="fast", **base_kwargs
    )
    assert SpaceEstimator.ItemOutputBounds(general)[1] < point
    fast = SpaceEstimateItem(
        1_000_000, 18, MediaMode.VIDEO, x265_preset="ultrafast", **base_kwargs
    )
    assert SpaceEstimator.ItemOutputBounds(fast)[1] > point
    hardware = SpaceEstimateItem(
        1_000_000, 18, MediaMode.VIDEO, hardware_backend="nvenc", **base_kwargs
    )
    assert SpaceEstimator.ItemOutputBounds(hardware)[1] > point
    low_bppf = SpaceEstimateItem(
        1_000_000, 18, MediaMode.VIDEO, x265_preset="medium",
        **{
            **base_kwargs,
            "bppf": 0.03,
            "duration_seconds": 900_000 * 8 / (0.03 * pixels * fps),
        },
    )
    assert SpaceEstimator.ItemOutputBounds(low_bppf)[1] > point

    estimate = SpaceEstimator.Estimate([lossless], CleanupMode.AFTER_CONVERSION)
    assert estimate.estimated_output_bytes == point
    assert estimate.estimated_output_bytes_low == low
    assert estimate.estimated_output_bytes_high == high
    assert estimate.peak_bytes == 1_000_000 + high


def test_split_parent_directory_and_stem_edges():
    assert split_parent("/a") == ("/", "a")
    assert split_parent("a") == ("", "a")
    assert split_parent(r"C:\Pics\A.JPG") == ("C:/Pics", "A.JPG")
    assert split_parent("/a/b/") == ("/a/b", "")
    assert directory_of("/a") == "/"
    assert directory_of("a.jpg") == ""
    assert directory_of(r"C:\Pics\A.JPG") == "C:/Pics"
    assert directory_of("C:/") == "C:"
    assert stem_of(r"C:\Pics\A.JPG") == "A"
    assert stem_of("A") == "A"
    assert stem_of(".hidden") == ".hidden"
    assert stem_of("A.TAR.GZ") == "A.TAR"
    assert get_final_output_path("A.JPG", MediaMode.IMAGE) == "A.webp"
    assert get_final_output_path("/A.JPG", MediaMode.IMAGE) == "/A.webp"
    assert get_backup_path("A.MP4", MediaMode.VIDEO) == "A.orig.mp4"
    assert get_backup_path("A.mp4", MediaMode.IMAGE) is None
    assert get_backup_path(r"C:\Pics\A.mp4", MediaMode.VIDEO) == "C:/Pics/A.orig.mp4"


# ---------------------------------------------------------------------------
# JobStateRulesTests
# ---------------------------------------------------------------------------


def test_all_skipped_is_completed_with_zero_converted():
    assert (
        determine_terminal([FileState.SKIPPED, FileState.SKIPPED], False, True)
        == JobStatus.COMPLETED
    )


def test_success_plus_failure_is_partial():
    assert (
        determine_terminal([FileState.COMMITTED, FileState.FAILED], False, True)
        == JobStatus.PARTIAL
    )
    assert (
        determine_terminal([FileState.CLEANED, FileState.CLEANUP_FAILED], False, True)
        == JobStatus.PARTIAL
    )
    assert (
        determine_terminal(
            [FileState.CLEANED, FileState.FAILED, FileState.FAILED], False, True
        )
        == JobStatus.PARTIAL
    )


def test_failure_only_is_failed_but_success_only_is_completed():
    assert (
        determine_terminal([FileState.FAILED, FileState.SKIPPED], False, True)
        == JobStatus.FAILED
    )
    assert determine_terminal([FileState.CLEANED], False, True) == JobStatus.COMPLETED
    assert determine_terminal([FileState.COMMITTED], False, True) == JobStatus.COMPLETED
    assert (
        determine_terminal([FileState.CLEANED, FileState.SKIPPED], False, True)
        == JobStatus.COMPLETED
    )


def test_terminal_is_not_decided_while_unresolved_or_queue_not_drained():
    assert determine_terminal([FileState.CLEANUP_PENDING], False, True) is None
    assert determine_terminal([FileState.CLEANING], False, True) is None
    assert determine_terminal([FileState.COMMITTING], False, True) is None
    assert determine_terminal([FileState.QUEUED], False, True) is None
    assert determine_terminal([FileState.CLEANED], False, False) is None
    assert determine_terminal([FileState.ENCODING], False, True) is None
    assert determine_terminal([FileState.VERIFYING], False, True) is None
    # No states at all with a drained queue is Completed, matching the C# rules.
    assert determine_terminal([], False, True) == JobStatus.COMPLETED


def test_cancelled_always_wins():
    assert (
        determine_terminal([FileState.CLEANED, FileState.FAILED], True, True)
        == JobStatus.CANCELLED
    )
    assert determine_terminal([], True, False) == JobStatus.CANCELLED


def test_only_f6_committed_files_may_enter_cleanup_queue():
    for state in (
        FileState.QUEUED,
        FileState.ENCODING,
        FileState.VERIFYING,
        FileState.COMMITTING,
        FileState.CLEANUP_PENDING,
        FileState.CLEANED,
        FileState.FAILED,
        FileState.SKIPPED,
        FileState.CLEANUP_FAILED,
        FileState.CANCELLED,
    ):
        assert may_schedule_cleanup(state, CleanupMode.AFTER_CONVERSION) is False
    assert may_schedule_cleanup(FileState.COMMITTED, CleanupMode.AFTER_CONVERSION)
    assert may_schedule_cleanup(FileState.COMMITTED, CleanupMode.ON_COMMIT)
    assert not may_schedule_cleanup(FileState.COMMITTED, CleanupMode.KEEP_SOURCE)
    assert not may_schedule_cleanup(FileState.CLEANUP_FAILED, CleanupMode.ON_COMMIT)
    assert not may_schedule_cleanup(FileState.CLEANING, CleanupMode.ON_COMMIT)


def test_converted_success_includes_cleanup_failed_but_not_failed():
    assert is_converted_success(FileState.CLEANUP_FAILED)
    assert is_converted_success(FileState.CLEANED)
    assert not is_converted_success(FileState.FAILED)
    assert not is_converted_success(FileState.SKIPPED)
    assert not is_converted_success(FileState.CANCELLED)
    assert is_converted_success(FileState.COMMITTED)
    assert is_converted_success(FileState.CLEANUP_PENDING)
    assert is_converted_success(FileState.CLEANING)


def test_counts_reflect_states_and_released_bytes_only_from_cleaned():
    states = [
        FileState.CLEANED,
        FileState.CLEANUP_PENDING,
        FileState.FAILED,
        FileState.SKIPPED,
        FileState.CLEANUP_FAILED,
        FileState.CANCELLED,
        FileState.COMMITTED,
    ]
    c = compute_counts(states, released_bytes=42, pending_cleanup_bytes=7)
    assert c.converted == 4  # Cleaned, CleanupPending, CleanupFailed, Committed
    assert c.cleaned == 1
    assert c.failed == 1
    assert c.skipped == 1
    assert c.cleanup_failed == 1
    assert c.cancelled == 1
    assert c.pending_cleanup == 1
    assert c.released_bytes == 42
    assert c.pending_cleanup_bytes == 7
    assert c.converted_source_bytes == 0
    c2 = compute_counts(
        states,
        released_bytes=0,
        pending_cleanup_bytes=0,
        converted_source_bytes=1234,
        converted_output_bytes=99,
    )
    assert c2.converted_source_bytes == 1234
    assert c2.released_bytes == 0


def test_state_predicates_labels_and_cancel_rules():
    assert is_unresolved(FileState.QUEUED)
    assert is_unresolved(FileState.CLEANUP_PENDING)
    assert is_unresolved(FileState.CLEANING)
    assert not is_unresolved(FileState.CLEANED)
    assert is_cleanup_pending_or_active(FileState.CLEANUP_PENDING)
    assert is_cleanup_pending_or_active(FileState.CLEANING)
    assert not is_cleanup_pending_or_active(FileState.COMMITTED)
    for status in (
        JobStatus.COMPLETED,
        JobStatus.PARTIAL,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
    ):
        assert is_terminal_job_status(status)
    assert not is_terminal_job_status(JobStatus.RUNNING)
    assert not is_terminal_job_status(JobStatus.READY)
    assert should_cancel_on_cancel_request(FileState.QUEUED)
    assert should_cancel_on_cancel_request(FileState.CLEANUP_PENDING)
    assert not should_cancel_on_cancel_request(FileState.COMMITTED)
    assert not should_cancel_on_cancel_request(FileState.ENCODING)

    assert file_state_label(FileState.QUEUED) == "排队中"
    assert file_state_label(FileState.CLEANUP_FAILED) == "清理失败（原件保留）"
    assert file_state_label(FileState.CANCELLED) == "已取消"
    assert job_status_label(JobStatus.PREFLIGHTING) == "预检中"
    assert job_status_label(JobStatus.RUNNING) == "转换与校验中"
    assert job_status_label(JobStatus.CANCELLED) == "已取消"

    # C# spelling aliases.
    assert (
        JobStateRules.DetermineTerminal([FileState.CLEANED], False, True)
        == JobStatus.COMPLETED
    )
    assert JobStateRules.MayScheduleCleanup(
        FileState.COMMITTED, CleanupMode.ON_COMMIT
    )


def test_trash_root_and_destination_policy():
    from mediaslim.core.path_policy import (
        get_trash_destination,
        get_trash_root,
        trash_relative_path,
    )
    assert get_trash_root("/data/media/A") == "/data/media/A-trash"
    assert get_trash_root("C:/Pics/A") == "C:/Pics/A-trash"
    assert get_trash_root("/") is None
    assert get_trash_root("C:/") is None
    assert get_trash_destination("/data/media/A", "sub/photo.jpg") == "/data/media/A-trash/sub/photo.jpg"
    assert get_trash_destination("/data/media/A", "clip.orig.mp4") == "/data/media/A-trash/clip.orig.mp4"
    for bad in ("", "/abs.jpg", "../escape.jpg", "a/../../b.jpg", "a//b.jpg"):
        with pytest.raises(ValueError):
            get_trash_destination("/data/media/A", bad)
    with pytest.raises(ValueError):
        get_trash_destination("/", "a.jpg")
    assert trash_relative_path("/data/media/A", "/data/media/A/sub/a.jpg") == "sub/a.jpg"
    assert trash_relative_path("/data/media/A", "/data/media/A/clip.orig.mp4") == "clip.orig.mp4"
    with pytest.raises(ValueError):
        trash_relative_path("/data/media/A", "/data/media/B/a.jpg")


def test_trash_directory_name_is_excluded():
    assert is_excluded_directory_name("A-trash") is True
    assert is_excluded_directory_name("A-TRASH") is True


def test_trash_cleanup_mode_copy_and_button():
    from mediaslim.core.path_policy import CleanupMode
    assert CleanupMode.TRASH.value == "TRASH"
    assert cleanup_mode_name(CleanupMode.TRASH) == "转换结束后移入回收站"
    assert "回收站" in cleanup_mode_description(CleanupMode.TRASH)
    assert "不会立即释放" in cleanup_mode_description(CleanupMode.TRASH)
    assert start_button_text(CleanupMode.TRASH) == "开始转换并移入回收站"
    assert may_schedule_cleanup(FileState.COMMITTED, CleanupMode.TRASH) is True


def test_unc_same_name_video_and_trash_root_rules():
    from mediaslim.core.path_policy import get_output_paths, get_trash_root
    src = r"\\NAS\photos\clip.mp4"
    out = get_output_paths(src, MediaMode.VIDEO)
    assert out.final_output_path == "//NAS/photos/clip.mp4"
    assert paths_equal(out.final_output_path, src) is True
    assert out.backup_path is not None and out.is_same_name_video is True
    assert get_trash_root(r"\\NAS\photos") is None
    assert get_trash_root(r"\\NAS\photos\A") == "//NAS/photos/A-trash"
    assert get_trash_root(r"/media/A") == "/media/A-trash"
