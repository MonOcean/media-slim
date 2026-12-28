"""ExifTool JSON reader used for image metadata baselines and verification."""
from __future__ import annotations

from .tools import ToolSet, run_tool


class ExifToolError(RuntimeError):
    pass


def read_image_metadata_json(tools: ToolSet, path: str) -> str:
    if not tools.exiftool:
        raise ExifToolError("缺少 ExifTool")
    r = run_tool(tools.exiftool_cmd() + ["-j", "-G1", "-a", "-n", "--", path], 120)
    if r.returncode != 0:
        # Some Windows builds return a non-zero code with useful stderr; surface it.
        raise ExifToolError(f"ExifTool failed: {(r.stderr or r.stdout or '').strip()[:800]}")
    if not (r.stdout or "").strip():
        raise ExifToolError("ExifTool returned no JSON")
    return r.stdout
