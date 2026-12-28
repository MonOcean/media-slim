"""Port of ``src/MediaSlim.Core/JobStateMachine.cs`` (pure outcome/cleanup rules).

All file-system safety decisions are still re-verified at F4/F5/F8 by the
runner; these predicates only decide bookkeeping and terminal job status.
"""

from __future__ import annotations

from typing import Iterable

from .models import (
    CleanupMode,
    FileState,
    JobCounts,
    JobStatus,
)


_CONVERTED_SUCCESS = (
    FileState.COMMITTED,
    FileState.CLEANUP_PENDING,
    FileState.CLEANING,
    FileState.CLEANED,
    FileState.CLEANUP_FAILED,
)

_UNRESOLVED = (
    FileState.QUEUED,
    FileState.ENCODING,
    FileState.VERIFYING,
    FileState.COMMITTING,
    FileState.CLEANUP_PENDING,
    FileState.CLEANING,
)

_CLEANUP_PENDING_OR_ACTIVE = (FileState.CLEANUP_PENDING, FileState.CLEANING)

_TERMINAL_JOB_STATUSES = (
    JobStatus.COMPLETED,
    JobStatus.PARTIAL,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
)

_FILE_STATE_LABELS = {
    FileState.QUEUED: "排队中",
    FileState.ENCODING: "转换中",
    FileState.VERIFYING: "校验中",
    FileState.COMMITTING: "提交中",
    FileState.COMMITTED: "转换成功",
    FileState.CLEANUP_PENDING: "待清理",
    FileState.CLEANING: "清理中",
    FileState.CLEANED: "已清理",
    FileState.FAILED: "转换失败",
    FileState.SKIPPED: "已跳过",
    FileState.CLEANUP_FAILED: "清理失败（原件保留）",
    FileState.CANCELLED: "已取消",
}

_JOB_STATUS_LABELS = {
    JobStatus.DRAFT: "草稿",
    JobStatus.SCANNING: "扫描中",
    JobStatus.ANALYZING: "分析中",
    JobStatus.PREFLIGHTING: "预检中",
    JobStatus.READY: "待开始",
    JobStatus.RUNNING: "转换与校验中",
    JobStatus.CLEANING: "清理中",
    JobStatus.COMPLETED: "已完成",
    JobStatus.PARTIAL: "部分完成",
    JobStatus.FAILED: "失败",
    JobStatus.CANCELLED: "已取消",
}


def is_converted_success(state: FileState) -> bool:
    return state in _CONVERTED_SUCCESS


def is_unresolved(state: FileState) -> bool:
    return state in _UNRESOLVED


def is_cleanup_pending_or_active(state: FileState) -> bool:
    return state in _CLEANUP_PENDING_OR_ACTIVE


def is_terminal_job_status(status: JobStatus) -> bool:
    return status in _TERMINAL_JOB_STATUSES


def may_schedule_cleanup(state: FileState, mode: CleanupMode) -> bool:
    """The single gate for F7: only F6-committed files and a deleting policy."""
    return state == FileState.COMMITTED and mode != CleanupMode.KEEP_SOURCE


def determine_terminal(
    states: Iterable[FileState], cancelled: bool, queues_drained: bool
) -> JobStatus | None:
    """Determine job outcome; cancellation always wins. None means "keep waiting"."""
    if cancelled:
        return JobStatus.CANCELLED
    if not queues_drained:
        return None
    state_list = list(states)
    if any(is_unresolved(state) for state in state_list):
        return None

    converted = sum(1 for state in state_list if is_converted_success(state))
    failed = sum(1 for state in state_list if state == FileState.FAILED)
    cleanup_failed = sum(
        1 for state in state_list if state == FileState.CLEANUP_FAILED
    )

    if converted == 0 and failed > 0:
        return JobStatus.FAILED
    if converted > 0 and (failed > 0 or cleanup_failed > 0):
        return JobStatus.PARTIAL
    return JobStatus.COMPLETED


def should_cancel_on_cancel_request(state: FileState) -> bool:
    """After a cancellation request, queued (not started) files become CANCELLED."""
    return state in (FileState.QUEUED, FileState.CLEANUP_PENDING)


def compute_counts(
    states: Iterable[FileState],
    released_bytes: int = 0,
    pending_cleanup_bytes: int = 0,
    converted_source_bytes: int = 0,
    converted_output_bytes: int = 0,
) -> JobCounts:
    state_list = list(states)
    return JobCounts(
        converted=sum(1 for state in state_list if is_converted_success(state)),
        cleaned=sum(1 for state in state_list if state == FileState.CLEANED),
        failed=sum(1 for state in state_list if state == FileState.FAILED),
        skipped=sum(1 for state in state_list if state == FileState.SKIPPED),
        cleanup_failed=sum(
            1 for state in state_list if state == FileState.CLEANUP_FAILED
        ),
        cancelled=sum(1 for state in state_list if state == FileState.CANCELLED),
        pending_cleanup=sum(
            1 for state in state_list if is_cleanup_pending_or_active(state)
        ),
        released_bytes=released_bytes,
        pending_cleanup_bytes=pending_cleanup_bytes,
        converted_source_bytes=converted_source_bytes,
    )


def file_state_label(state: FileState) -> str:
    try:
        return _FILE_STATE_LABELS[state]
    except KeyError:
        return str(state)


def job_status_label(status: JobStatus) -> str:
    try:
        return _JOB_STATUS_LABELS[status]
    except KeyError:
        return str(status)


class JobStateRules:
    """PascalCase namespace mirroring the C# static class (plus Python names)."""

    IsConvertedSuccess = staticmethod(is_converted_success)
    IsUnresolved = staticmethod(is_unresolved)
    IsCleanupPendingOrActive = staticmethod(is_cleanup_pending_or_active)
    IsTerminalJobStatus = staticmethod(is_terminal_job_status)
    MayScheduleCleanup = staticmethod(may_schedule_cleanup)
    DetermineTerminal = staticmethod(determine_terminal)
    ShouldCancelOnCancelRequest = staticmethod(should_cancel_on_cancel_request)
    ComputeCounts = staticmethod(compute_counts)
    FileStateLabel = staticmethod(file_state_label)
    JobStatusLabel = staticmethod(job_status_label)

    is_converted_success = staticmethod(is_converted_success)
    is_unresolved = staticmethod(is_unresolved)
    is_cleanup_pending_or_active = staticmethod(is_cleanup_pending_or_active)
    is_terminal_job_status = staticmethod(is_terminal_job_status)
    may_schedule_cleanup = staticmethod(may_schedule_cleanup)
    determine_terminal = staticmethod(determine_terminal)
    should_cancel_on_cancel_request = staticmethod(should_cancel_on_cancel_request)
    compute_counts = staticmethod(compute_counts)
    file_state_label = staticmethod(file_state_label)
    job_status_label = staticmethod(job_status_label)


# PascalCase module-level aliases (C# method names).
IsConvertedSuccess = is_converted_success
IsUnresolved = is_unresolved
IsCleanupPendingOrActive = is_cleanup_pending_or_active
IsTerminalJobStatus = is_terminal_job_status
MayScheduleCleanup = may_schedule_cleanup
DetermineTerminal = determine_terminal
ShouldCancelOnCancelRequest = should_cancel_on_cancel_request
ComputeCounts = compute_counts
FileStateLabel = file_state_label
JobStatusLabel = job_status_label


__all__ = [
    "is_converted_success",
    "is_unresolved",
    "is_cleanup_pending_or_active",
    "is_terminal_job_status",
    "may_schedule_cleanup",
    "determine_terminal",
    "should_cancel_on_cancel_request",
    "compute_counts",
    "file_state_label",
    "job_status_label",
    "JobStateRules",
    "IsConvertedSuccess",
    "IsUnresolved",
    "IsCleanupPendingOrActive",
    "IsTerminalJobStatus",
    "MayScheduleCleanup",
    "DetermineTerminal",
    "ShouldCancelOnCancelRequest",
    "ComputeCounts",
    "FileStateLabel",
    "JobStatusLabel",
]
