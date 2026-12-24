"""USB transport used by the GUI (copied from starlight_usb/usbcore.py; keep both in step).
Raises RuntimeError instead of exiting. NOT yet run on hardware."""
import sys

VID = 0x1398
PID_HS, PID_DEV = 0x000A, 0x0051
BULK_OUT = 0x02
IN, OUT = 0xC0, 0x40


def num(x):
    return int(x, 0)


class Board:
    def __init__(self, pid=PID_HS, dry_run=False, timeout=15000):
        self.dry, self.timeout, self.dev = dry_run, timeout, None
        self.trace = print            # the GUI replaces this with its log
        if dry_run:
            return
        try:
            import usb.core
            try:
                import libusb_package
                be = libusb_package.get_libusb1_backend()
            except ImportError:
                be = None
        except ImportError:
            raise RuntimeError("pyusb missing: pip install pyusb libusb-package")
        self.dev = usb.core.find(idVendor=VID, idProduct=pid, backend=be)
        if self.dev is None:
            raise RuntimeError("no Starlight board %04X:%04X found" % (VID, pid))
        try:
            self.dev.set_configuration()
        except Exception:
            pass

    def ctrl_in(self, req, value=0, index=0, length=1, timeout=None):
        self.trace("IN  bReq=0x%02X wValue=0x%04X wIndex=0x%04X wLength=%d" % (req, value, index, length))
        if self.dry:
            return None
        return bytes(self.dev.ctrl_transfer(IN, req, value, index, length, timeout or self.timeout))

    def ctrl_out(self, req, value=0, index=0, data=b"", timeout=None):
        self.trace("OUT bReq=0x%02X wValue=0x%04X wIndex=0x%04X wLength=%d data=%s" %
              (req, value, index, len(data), data[:16].hex() + ("..." if len(data) > 16 else "")))
        if self.dry:
            return len(data)
        return self.dev.ctrl_transfer(OUT, req, value, index, data, timeout or self.timeout)

    def bulk_out(self, data, ep=BULK_OUT):
        if self.dry:
            return len(data)
        return self.dev.write(ep, data, self.timeout)


def show(reply, labels=None):
    """Print a reply; labels maps a 1-byte status to text."""
    if reply is None:
        print("(dry run)")
        return None
    if labels is not None and len(reply) == 1:
        print("status %d: %s" % (reply[0], labels.get(reply[0], "unknown")))
    else:
        print("reply (%d bytes): %s" % (len(reply), reply.hex()))
    return reply
