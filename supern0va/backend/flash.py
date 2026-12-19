"""Read the board's flash (and any memory) over USB with command 0x69.

0x69 (build A handler 0x23652): IN, wLength must be exactly 0x100, wValue = page.
The board copies the 256 bytes at physical address wValue << 8 into its title buffer
0xB282 and returns them. Any 24-bit address works; the NOR is 0x000000-0x07FFFF.
Caveats: it overwrites the title buffer (don't dump during a mount/write), and in
segment 0 the board's RAM (0x8000-0xBFFF) and the chip's internal area (~0xF000-0xFFFF)
may answer instead of the flash. High-speed port only. NOT yet run on hardware.
Standalone copy: starlight_usb/flows/dump_flash.py (keep both in step).
"""
import hashlib

PAGE = 0x100
FLASH_SIZE = 0x80000
# Segment-0 window answered by the C161's internal RAM and SFR/ESFR registers instead of the
# flash (seen on unit 0895: a USB dump differed from the NOR dump only at 0xED00-0xFFFF).
# Reading SFRs can have side effects, so this window is never read; the flash there is
# erased (all FF) on all nine known NOR dumps, so it is filled with FF.
SKIP = (0xE000, 0x10000)


def read_page(board, addr):
    if SKIP[0] <= addr < SKIP[1]:
        raise ValueError("0x%04X is in the chip's internal RAM/register window (0x%04X-0x%04X); reading it "
                         "can upset the board" % (addr, SKIP[0], SKIP[1] - 1))
    if addr % PAGE or not 0 <= addr <= 0xFFFF00:
        raise ValueError("address must be a multiple of 0x100 below 0x1000000")
    data = bytes(board.ctrl_in(0x69, addr >> 8, 0, PAGE))
    if len(data) != PAGE:
        raise IOError("short read at 0x%06X: %d bytes" % (addr, len(data)))
    return data


def dump(board, start=0, size=FLASH_SIZE, progress=None, cancelled=None):
    """Read [start, start+size). progress(done, total) may be called; cancelled() -> True stops."""
    out = bytearray()
    for addr in range(start, start + size, PAGE):
        if cancelled and cancelled():
            raise InterruptedError("cancelled at 0x%06X" % addr)
        if SKIP[0] <= addr < SKIP[1]:
            out += b"\xff" * PAGE          # internal RAM/registers: not read, flash is erased here
        else:
            out += read_page(board, addr)
        if progress:
            progress(addr + PAGE - start, size)
    return bytes(out)


def compare(a, b, base=0, gap=0x40):
    """Differing byte ranges between two buffers, merged when closer than `gap`. [(start, end)]"""
    n = min(len(a), len(b))
    ranges, cur = [], None
    for i in range(n):
        if a[i] != b[i]:
            if cur and i - cur[1] <= gap:
                cur[1] = i + 1
            else:
                if cur:
                    ranges.append(tuple(cur))
                cur = [i, i + 1]
    if cur:
        ranges.append(tuple(cur))
    if len(a) != len(b):
        ranges.append((n, max(len(a), len(b))))
    return [(s + base, e + base) for s, e in ranges]


def summary(data):
    return "%d bytes, SHA-1 %s" % (len(data), hashlib.sha1(data).hexdigest())
