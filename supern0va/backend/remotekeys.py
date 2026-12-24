"""Menu patch (3.00 only): turn on the menu's own Wii Remote shortcuts.

3.00's main loop (0x8000A774) holds a button check that is switched off: the flag it tests, at 0x8013D250
(-0x7930(r13), .sbss), is never written, so it is always 0. Read from the code (every frame, Wii Remote 1, KPAD hold
at 0x800EBD20):
    - + 1 + 2   held for 91 frames (about 1.5 s)  -> boot bank 20
    - + 1       held for 91 frames                -> boot bank 21
    - + 2       held for 91 frames                -> boot bank 22
Each uses the same ladder seek as a normal pick (0x8000A6B4, argument = bank - 2), waits 10 frames, then calls
OSReturnToMenu. Releasing - or +, or both 1 and 2, resets the counts.

The patch changes only that check's flag load to `li r0,1`. The flag's two other reads (rating-screen timing and
a fade-out after a pick) are left as they are. Optionally the three target banks are changed (the `li r3,N`
before each ladder call).
"""
import struct

try:
    from .wadpatch import dol_file_offset
except ImportError:                                  # standalone copy (starlight_tools)
    def dol_file_offset(dolh, addr):
        off = struct.unpack(">18I", dolh[0:72]); adr = struct.unpack(">18I", dolh[72:144]); sz = struct.unpack(">18I", dolh[144:216])
        for i in range(18):
            if sz[i] and adr[i] <= addr < adr[i] + sz[i]:
                return off[i] + addr - adr[i]
        raise ValueError("0x%08X is not in the DOL" % addr)

VERSION = "3.00"
FLAG_LOAD = 0x8000ABF8                       # lwz r0,-0x7930(r13)
LADDER = {"-+12": 0x8000AC90, "-+1": 0x8000ACFC, "-+2": 0x8000AD5C}   # li r3,0x12 / 0x13 / 0x14
DEFAULT = {"-+12": 20, "-+1": 21, "-+2": 22}
ORIG = {FLAG_LOAD: 0x800D86D0, LADDER["-+12"]: 0x38600012, LADDER["-+1"]: 0x38600013, LADDER["-+2"]: 0x38600014}
LI_R0_1 = 0x38000001
BANKS = (2, 28)                              # the board's ladder
LABELS = {"-+12": "- + 1 + 2", "-+1": "- + 1", "-+2": "- + 2"}


def _word(dol, addr):
    o = dol_file_offset(dol, addr)
    return struct.unpack(">I", dol[o:o + 4])[0]


def state(dol):
    """'stock', 'patched' (with the banks) or None (not a 3.00 main.dol we know)."""
    try:
        flag = _word(dol, FLAG_LOAD)
        li = {k: _word(dol, a) for k, a in LADDER.items()}
    except (ValueError, struct.error):
        return None
    if any(v >> 16 != 0x3860 for v in li.values()) or flag not in (ORIG[FLAG_LOAD], LI_R0_1):
        return None
    banks = {k: (v & 0xFFFF) + 2 for k, v in li.items()}
    return ("patched" if flag == LI_R0_1 else "stock"), banks


def patch_for(dol, banks=None):
    """[(offset in main.dol, 4 new bytes)] that switch the shortcuts on. banks: {'-+12','-+1','-+2'} -> bank 2-28
    (missing keys keep the menu's 20 / 21 / 22). Checks the stock instructions first."""
    st = state(dol)
    if st is None:
        raise ValueError("main.dol isn't the stock 3.00 menu (the Wii Remote shortcut code isn't at 0x%08X)" % FLAG_LOAD)
    want = dict(DEFAULT)
    for k, b in (banks or {}).items():
        if k not in LADDER:
            raise ValueError("unknown shortcut %r (use %s)" % (k, ", ".join(LADDER)))
        if not BANKS[0] <= int(b) <= BANKS[1]:
            raise ValueError("shortcut %s: bank %s is outside the board's ladder (%d-%d)" % (LABELS[k], b, *BANKS))
        want[k] = int(b)
    out = [(dol_file_offset(dol, FLAG_LOAD), struct.pack(">I", LI_R0_1))]
    for k, a in LADDER.items():
        out.append((dol_file_offset(dol, a), struct.pack(">I", 0x38600000 | (want[k] - 2))))
    return out, want


def apply(dol, banks=None):
    """A patched copy of main.dol's bytes."""
    b = bytearray(dol)
    edits, want = patch_for(dol, banks)
    for o, w in edits:
        b[o:o + 4] = w
    return bytes(b), want


def describe(want):
    return ", ".join("%s -> bank %d" % (LABELS[k], want[k]) for k in LADDER)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Switch on the 3.00 menu's own Wii Remote shortcuts in an extracted "
                                             "main.dol (hold - + and 1, 2 or both for 1.5 s to boot a bank).")
    ap.add_argument("dol", help="3.00 main.dol (not changed)")
    ap.add_argument("out", nargs="?", help="patched copy to write (omit to only show the state)")
    ap.add_argument("--banks", default="20,21,22", help="banks for - + 1 + 2, - + 1, - + 2 (default 20,21,22)")
    a = ap.parse_args(argv)
    dol = open(a.dol, "rb").read()
    st = state(dol)
    if st is None:
        raise SystemExit("%s isn't the stock 3.00 main.dol" % a.dol)
    print("%s: shortcuts %s (%s)" % (a.dol, "on" if st[0] == "patched" else "off", describe(st[1])))
    if not a.out:
        return
    if __import__("os").path.abspath(a.out) == __import__("os").path.abspath(a.dol):
        raise SystemExit("write to a new file; the original is kept")
    try:
        b = [int(x) for x in a.banks.split(",")]
        new, want = apply(dol, dict(zip(LADDER, b)) if len(b) == 3 else None)
    except ValueError as e:
        raise SystemExit(str(e))
    if len(b) != 3:
        raise SystemExit("--banks takes three numbers")
    open(a.out, "wb").write(new)
    print("wrote %s: shortcuts on, %s" % (a.out, describe(want)))


if __name__ == "__main__":
    main()
