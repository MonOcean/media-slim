"""Staged, non-destructive root write/delete capability probe."""
from __future__ import annotations

import os
import time
import uuid
from dataclasses import asdict

from .ports import Filesystem, RootProbeResult


_STAGE_HINT = {
    "create-write": "当前用户需要对该源目录有“创建文件/写入”权限（不需要管理员权限）；请确认目录未被只读挂载，且没有被安全策略拦截",
    "delete-verify": "创建/写入可以成功但删除失败：通常是目录缺少删除权限，或刚创建的文件被同步/安全软件短暂占用",
}


def probe_root(fs: Filesystem, root: str, *, retries: int = 4) -> RootProbeResult:
    path = os.path.join(root, f".mediaslim.probe.{uuid.uuid4().hex}.tmp")
    stage = "create-write"
    created = False
    last_exc: OSError | None = None
    try:
        fs.write_new_file(path, b"MS")
    except OSError as exc:
        last_exc = exc
    else:
        created = True
        stage = "delete-verify"
        for attempt in range(retries):
            try:
                if fs.exists(path):
                    fs.delete_file(path)
                if not fs.exists(path):
                    return RootProbeResult(
                        succeeded=True, stage="done", path=path,
                        message="根目录写/删探针通过（创建 → 写入 → 删除 → 复核）",
                        attempts=attempt + 1,
                    )
                last_exc = OSError("delete 后探针文件仍然存在")
            except OSError as exc:
                last_exc = exc
            if attempt < retries - 1:
                time.sleep(0.15 * (1 << attempt))

    # cleanup best effort
    leftover = False
    remove_exc = None
    if last_exc is not None and created:
        for _ in range(3):
            try:
                if fs.exists(path):
                    fs.delete_file(path)
                if not fs.exists(path):
                    break
            except OSError as exc:
                remove_exc = exc
            time.sleep(0.08)
        try:
            leftover = fs.exists(path)
        except OSError:
            leftover = True

    exit_code = None
    if last_exc is not None:
        exit_code = getattr(last_exc, "winerror", None) or getattr(last_exc, "errno", None)
    err = last_exc or remove_exc or OSError("未知错误")
    code = getattr(err, "winerror", None) or getattr(err, "errno", None)
    detail = f"{type(err).__name__}: {err}"
    if code is not None:
        detail += f" (code {code})"
    hint = _STAGE_HINT.get(stage, "")
    message = (
        f"根目录写/删探针失败（{stage} 阶段，{path}）：{detail}。{hint}。"
        + (f"；探针文件仍存在，请手动检查/删除：{path}" if leftover else "")
    )
    return RootProbeResult(
        succeeded=False, stage=stage, path=path, message=message,
        error_type=type(err).__name__, error_code=code,
        attempts=retries, leftover=leftover,
    )


def result_to_dict(result: RootProbeResult) -> dict:
    return asdict(result)
