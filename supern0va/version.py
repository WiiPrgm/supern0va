"""Version shown in the GUI: the program version plus the git commit, if known."""
import os, subprocess
from . import __version__

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def commit():
    """Short git commit of the checkout, or None (e.g. a copy without .git)."""
    try:
        out = subprocess.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=3)
        if out.returncode == 0:
            c = out.stdout.strip()
            dirty = subprocess.run(["git", "-C", ROOT, "status", "--porcelain", "--untracked-files=no"],
                                   capture_output=True, text=True, timeout=3).stdout.strip()
            return c + ("*" if dirty else "")   # * = files changed since that commit
    except Exception:
        pass
    return None


def label():
    c = commit()
    return f"v{__version__}" + (f" · {c}" if c else "")
