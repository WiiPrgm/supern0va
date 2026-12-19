#!/usr/bin/env python3
"""supern0va - launch with:  python run.py   (needs: pip install -r requirements.txt)

--dev          also show unimplemented buttons and pages
--no-connect   do not look for a board on start"""
import os, sys


APT = {  # missing library -> Debian/Ubuntu package
    "libxcb-cursor.so.0": "libxcb-cursor0", "libxkbcommon-x11.so.0": "libxkbcommon-x11-0",
    "libxcb-icccm.so.4": "libxcb-icccm4", "libxcb-keysyms.so.1": "libxcb-keysyms1",
    "libxcb-shape.so.0": "libxcb-shape0", "libxcb-randr.so.0": "libxcb-randr0",
    "libxcb-xinerama.so.0": "libxcb-xinerama0", "libxcb-xinput.so.0": "libxcb-xinput0",
    "libxcb-xkb.so.1": "libxcb-xkb1", "libxcb-render-util.so.0": "libxcb-render-util0",
    "libxcb-image.so.0": "libxcb-image0", "libxcb-sync.so.1": "libxcb-sync1",
    "libxcb-xfixes.so.0": "libxcb-xfixes0", "libxcb-shm.so.0": "libxcb-shm0",
    "libxcb-render.so.0": "libxcb-render0", "libxcb-util.so.1": "libxcb-util1",
    "libEGL.so.1": "libegl1", "libGL.so.1": "libgl1", "libfontconfig.so.1": "libfontconfig1",
    "libdbus-1.so.3": "libdbus-1-3", "libX11-xcb.so.1": "libx11-xcb1",
}


def missing_xcb_libs():
    """Libraries Qt's X11 plugin needs that the system lacks (via ldd)."""
    import glob, importlib.util, subprocess
    spec = importlib.util.find_spec("PySide6")
    if not spec or not spec.submodule_search_locations:
        return []
    qt = os.path.join(list(spec.submodule_search_locations)[0], "Qt")
    files = glob.glob(os.path.join(qt, "plugins", "platforms", "libqxcb.so")) + \
        glob.glob(os.path.join(qt, "lib", "libQt6XcbQpa.so*"))
    missing = set()
    for f in files:
        try:
            out = subprocess.run(["ldd", f], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return []
        missing |= {l.split()[0] for l in out.splitlines() if "not found" in l}
    return sorted(missing)


def linux_qt_precheck():
    """Qt 6.5+ aborts (core dump) on X11 if any library its xcb plugin needs is missing.
    Check first: fall back to Wayland if possible, otherwise say which packages to install."""
    if not sys.platform.startswith("linux") or os.environ.get("QT_QPA_PLATFORM"):
        return
    missing = missing_xcb_libs()
    if not missing:
        return
    if os.environ.get("WAYLAND_DISPLAY"):
        os.environ["QT_QPA_PLATFORM"] = "wayland"
        print("X11 libraries missing (%s); using Wayland instead." % ", ".join(missing))
        return
    pkgs = " ".join(APT.get(m, m) for m in missing)
    sys.exit("Qt's X11 plugin needs these system libraries: %s\n"
             "Debian/Ubuntu:  sudo apt install %s\n"
             "Fedora: sudo dnf install xcb-util-cursor xcb-util-wm xcb-util-keysyms xcb-util-image "
             "xcb-util-renderutil libxkbcommon-x11\n"
             "Arch:   sudo pacman -S xcb-util-cursor xcb-util-wm xcb-util-keysyms xcb-util-image "
             "xcb-util-renderutil libxkbcommon-x11" % (", ".join(missing), pkgs))


if __name__ == "__main__":
    linux_qt_precheck()
    from supern0va.app import main
    sys.exit(main())
