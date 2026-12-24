"""supern0va: manager for Starlight Fun Center (SES Wii) units (layout A: sidebar + bank table).

Release builds hide every unimplemented button and page; run with --dev (or SUPERN0VA_DEV=1) to show them.
__version__ is bumped on every change pushed to github.com/WiiPrgm/supern0va and github.com/WiiPrgm/starlight_tools,
and shown in the sidebar, the window title and the status bar.
"""
__version__ = "1.11.0"

import os as _os, sys as _sys
DEV = "--dev" in _sys.argv or _os.environ.get("SUPERN0VA_DEV") == "1"
