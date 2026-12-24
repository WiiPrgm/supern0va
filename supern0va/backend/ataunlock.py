"""ATA SECURITY UNLOCK for a Starlight drive on a Linux PC (SG_IO, ATA PASS-THROUGH 16). Run as root.

The board unlocks its drive at power-on with SECURITY UNLOCK (0xF2), identifier 0 (user), password = 32 bytes
from its NOR, sent word by word as stored (build A 0x21778: NOR 0x259AE, then the copy at 0x259CE). The password
is the same in all four builds and sits right before the 3DES bank key (A/B: key - 0x40 and key - 0x20, C/D:
key - 0x20), so it's read from the user's NOR image, not shipped here. Adapted from
D:\\Lodgenet\\Claude outputs\\ata_unlock.py. NOT run on a real drive.

Safety: IDENTIFY runs first; nothing is sent if security isn't enabled, the drive isn't locked, it's FROZEN or
the attempt counter has EXPIRED. One attempt per call (a wrong password only uses up one of ~5 tries until the
drive is power-cycled). Native SATA/PATA controllers only: USB bridges usually block ATA pass-through.
"""
import ctypes
import os
import sys

try:
    from . import hdd as H
except ImportError:                      # standalone copy in starlight_tools (needs starlight.py next to it)
    import starlight as H

SG_IO = 0x2285
SG_DXFER_TO_DEV, SG_DXFER_FROM_DEV = -2, -3


class AtaError(Exception):
    pass


def password_from_nor(nor):
    """The 32-byte drive password from a board's NOR image (any build)."""
    k = nor.find(H.KEY)
    if k < 0x20:
        raise AtaError("this NOR image doesn't hold the Starlight key block")
    pw = nor[k - 0x20:k]
    if pw in (b"\xff" * 32, bytes(32)):
        raise AtaError("the key block in this NOR image is blank")
    return pw


class _Hdr(ctypes.Structure):
    _fields_ = [("interface_id", ctypes.c_int), ("dxfer_direction", ctypes.c_int),
                ("cmd_len", ctypes.c_ubyte), ("mx_sb_len", ctypes.c_ubyte),
                ("iovec_count", ctypes.c_ushort), ("dxfer_len", ctypes.c_uint),
                ("dxferp", ctypes.c_void_p), ("cmdp", ctypes.c_void_p),
                ("sbp", ctypes.c_void_p), ("timeout", ctypes.c_uint),
                ("flags", ctypes.c_uint), ("pack_id", ctypes.c_int),
                ("usr_ptr", ctypes.c_void_p), ("status", ctypes.c_ubyte),
                ("masked_status", ctypes.c_ubyte), ("msg_status", ctypes.c_ubyte),
                ("sb_len_wr", ctypes.c_ubyte), ("host_status", ctypes.c_ushort),
                ("driver_status", ctypes.c_ushort), ("resid", ctypes.c_int),
                ("duration", ctypes.c_uint), ("info", ctypes.c_uint)]


def _cdb(cmd, pio_out=False):
    """ATA PASS-THROUGH (16), one 512-byte sector: PIO data-in (IDENTIFY) or PIO data-out (UNLOCK)."""
    proto = 5 if pio_out else 4
    b2 = (0 if pio_out else 1 << 3) | (1 << 2) | 2          # T_DIR, BYT_BLOK, T_LENGTH = sector count
    return bytes([0x85, proto << 1, b2, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0x40, cmd, 0])


def _sgio(fd, cdb, direction, data):
    import fcntl
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    cmd = ctypes.create_string_buffer(cdb, len(cdb))
    sb = ctypes.create_string_buffer(64)
    h = _Hdr()
    h.interface_id, h.dxfer_direction, h.cmd_len, h.mx_sb_len = ord("S"), direction, len(cdb), 64
    h.dxfer_len, h.dxferp = len(data), ctypes.cast(buf, ctypes.c_void_p)
    h.cmdp, h.sbp, h.timeout = ctypes.cast(cmd, ctypes.c_void_p), ctypes.cast(sb, ctypes.c_void_p), 15000
    try:
        fcntl.ioctl(fd, SG_IO, h)
    except OSError as e:
        raise AtaError("the SG_IO pass-through call failed (%s): not a SATA/PATA disk, or the controller doesn't "
                       "support ATA pass-through" % e)
    ok = h.status == 0 and h.host_status == 0 and (h.driver_status & 0xF) == 0
    return ok, buf.raw, h


def security_state(dev):
    """IDENTIFY DEVICE word 128 (and model/serial) of a drive. Needs root and a native controller."""
    if os.name != "posix":
        raise AtaError("ATA unlock needs Linux (SG_IO); on Windows unlock the drive with another tool")
    try:
        fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    except PermissionError:
        raise AtaError("permission denied opening %s: run supern0va as root (sudo) for drive access" % dev)
    except OSError as e:
        raise AtaError("can't open %s: %s" % (dev, e))
    try:
        ok, idn, h = _sgio(fd, _cdb(0xEC), SG_DXFER_FROM_DEV, bytes(512))
    finally:
        os.close(fd)
    if not ok:
        raise AtaError("IDENTIFY failed (status 0x%02X, host 0x%X, driver 0x%X): needs a native SATA/PATA port; "
                       "USB adapters usually block ATA pass-through" % (h.status, h.host_status, h.driver_status))
    w = lambda n: idn[2 * n] | idn[2 * n + 1] << 8
    swap = lambda b: bytes(b[i ^ 1] for i in range(len(b))).decode("ascii", "replace").strip()
    w128 = w(128)
    return {"supported": bool(w128 & 1), "enabled": bool(w128 & 2), "locked": bool(w128 & 4),
            "frozen": bool(w128 & 8), "count_expired": bool(w128 & 0x10), "level_max": bool(w128 & 0x100),
            "w128": w128, "model": swap(idn[54:94]), "serial": swap(idn[20:40])}


def unlock(dev, password, master=False):
    """One SECURITY UNLOCK attempt, only if the drive is locked and neither frozen nor out of attempts."""
    if len(password) != 32:
        raise AtaError("the password must be 32 bytes")
    st = security_state(dev)
    if not st["enabled"]:
        return dict(st, result="security isn't enabled: the drive is not locked, nothing sent")
    if not st["locked"]:
        return dict(st, result="already unlocked, nothing sent")
    if st["frozen"]:
        raise AtaError("the drive is FROZEN (the PC's BIOS froze its security at boot). Hot-plug the drive's power, "
                       "or suspend/resume the PC, then try again. Nothing sent.")
    if st["count_expired"]:
        raise AtaError("the drive's unlock attempt counter has run out. Power-cycle the drive, then try again. "
                       "Nothing sent.")
    block = bytearray(512)
    block[0] = 1 if master else 0
    block[2:34] = password
    fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
    try:
        ok, _, h = _sgio(fd, _cdb(0xF2, pio_out=True), SG_DXFER_TO_DEV, bytes(block))
    finally:
        os.close(fd)
    after = security_state(dev)
    return dict(after, sent=True, transport_ok=ok,
                result="UNLOCKED" if not after["locked"] else "still locked (wrong password, or the PC can't pass "
                                                               "the command through)")


def main(argv):
    """ataunlock.py /dev/sdX status | ataunlock.py /dev/sdX unlock NOR.bin [--master]"""
    if len(argv) < 3 or argv[2] not in ("status", "unlock") or (argv[2] == "unlock" and len(argv) < 4):
        print(main.__doc__)
        return 2
    try:
        if argv[2] == "status":
            st = security_state(argv[1])
        else:
            st = unlock(argv[1], password_from_nor(open(argv[3], "rb").read()), "--master" in argv)
    except AtaError as e:
        print("error:", e)
        return 1
    for k, v in st.items():
        print("  %-14s %s" % (k, v))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
