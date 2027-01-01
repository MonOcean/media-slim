"""MediaSlim Python port.

Import the submodules you need (for example ``mediaslim.core.quality``).
Package initialization is intentionally lightweight; the runtime targets
Python 3.11+ and uses the standard library only.
"""

__version__ = "0.7.12"

from functools import lru_cache
import subprocess
from pathlib import Path


@lru_cache(maxsize=1)
def _source_revision() -> str:
    root = Path(__file__).resolve().parent.parent
    if not (root / ".git").exists():
        return ""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(root),
            capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if __import__("sys").platform == "win32" else 0,
        )
        return (r.stdout or "").strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def display_version() -> str:
    revision = _source_revision()
    return f"{__version__}+{revision}" if revision else __version__
