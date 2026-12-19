"""Find a Starlight ODEM board on USB and tell which port it is.

The board has two USB personalities (FORMAT.md, "Firmware builds" / dev port):
  1398:000A  high-speed port (the main one: banks, titles, mount, write, TEA)
  1398:0051  dev / bootloader port (C161U on-chip USB; 20 commands, no TEA)
bcdDevice on the high-speed port is the firmware version:
  0x0070 = 0.70 (build B), 0x0076 = 0.76 (build A), 0x0128 = 1.28 (Hotel, "D"),
  0x0140 = 1.40 (build C, dongle handshake before game mounts).
Standalone copy: starlight_usb/flows/connect.py. NOT yet run on hardware.
"""
VID = 0x1398
PORTS = {0x000A: "high-speed port", 0x0051: "dev port"}
BUILDS = {0x0070: ("0.70", "B"), 0x0076: ("0.76", "A"), 0x0128: ("1.28", "D (Hotel)"), 0x0140: ("1.40", "C")}


def _backend():
    try:
        import usb.core  # noqa: F401
    except ImportError:
        raise RuntimeError("pyusb missing: pip install pyusb libusb-package")
    try:
        import libusb_package
        return libusb_package.get_libusb1_backend()
    except ImportError:
        return None                      # pyusb falls back to the system libusb


def _string(dev, idx):
    if not idx:
        return None
    try:
        import usb.util
        return usb.util.get_string(dev, idx)
    except Exception:                    # no permission / no langid: not fatal
        return None


def describe(dev):
    bcd = dev.bcdDevice
    ver, build = BUILDS.get(bcd, ("%X.%02X" % (bcd >> 8, bcd & 0xFF), "unknown"))
    return {
        "pid": dev.idProduct,
        "port": PORTS.get(dev.idProduct, "unknown port"),
        "is_dev_port": dev.idProduct == 0x0051,
        "bcd": bcd,
        "firmware": ver if dev.idProduct == 0x000A else None,   # bcd meaning only known on the HS port
        "build": build if dev.idProduct == 0x000A else None,
        "bus": getattr(dev, "bus", None),
        "address": getattr(dev, "address", None),
        "manufacturer": _string(dev, dev.iManufacturer),
        "product": _string(dev, dev.iProduct),
        "serial": _string(dev, dev.iSerialNumber),
        "dev": dev,
    }


def find_boards():
    """Every Starlight board currently attached, high-speed port first."""
    import usb.core
    be = _backend()
    found = [describe(d) for d in usb.core.find(find_all=True, idVendor=VID, backend=be)
             if d.idProduct in PORTS]
    found.sort(key=lambda b: b["pid"] != 0x000A)
    return found


def summary(b):
    s = "%s (1398:%04X)" % (b["port"], b["pid"])
    if b["firmware"]:
        s += ", firmware %s, build %s" % (b["firmware"], b["build"])
    else:
        s += ", bcdDevice 0x%04X" % b["bcd"]
    if b["product"]:
        s += ', "%s"' % b["product"]
    if b["serial"]:
        s += ", serial %s" % b["serial"]
    return s
