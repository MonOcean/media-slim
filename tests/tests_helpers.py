"""Small media fixtures shared by Python integration tests."""
from __future__ import annotations

import subprocess


def make_jpeg(tools, path: str) -> None:
    subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=1600x1200:rate=1", "-frames:v", "1", "-q:v", "2", path],
        check=True,
    )
    subprocess.run(
        [*tools.exiftool_cmd(), "-overwrite_original", "-Comment=", "-Make=TestCam",
         "-Model=Model X", "-XMP:Creator=tester", path],
        check=True, stdout=subprocess.DEVNULL,
    )
