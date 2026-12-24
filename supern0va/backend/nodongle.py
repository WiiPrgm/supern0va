"""Patch the dongle (controller-select PCB) check out of a Starlight board's NOR image.

How the check works (same design in every build, different addresses):
  * One RAM byte is the "dongle authorized" flag: 0 = serve, nonzero = refuse. 27 Wii drive-command handlers each do
    `MOVB RL4,[flag]; JMPR cc_NZ,<error 0xAC>`. Builds A, C and D also hold HDD bring-up on it: the drive-init state
    machine waits before IDENTIFY DEVICE (ATA 0xEC) while the flag is 1 and ID byte 0x401E is 2 (C/D: or 3)
    (A 0x21624, C 0x32784, D 0x3230C). Build B (0.70) shipped without that wait.
  * Only the dongle UART state machine writes it: some sites clear it (from ZEROS), the rest set it to 1 with
    `E1 18 F7 F8 lo hi` = `MOVB RL4,#1; MOVB [flag],RL4`. In builds C and D the handshake reset itself sets it to 1,
    and it runs at start-up before the main loop, so without a dongle the HDD never initialises: command 0x02 stays 0
    and every command behind the ready guard refuses.
  * The C/D `FD00.10` tests are NOT a second dongle check. In C, FD00.10 is "drive init finished" (build A's FD00.4),
    one term of the standard ready guard (unlocked, .9, !.8, .10, error 0xB832 == 0, drive state 6). In D it is the
    drive-timeout bit (0xAC ticks) that makes the main loop restart drive init. Neither reads the dongle flag; both
    only follow from the bring-up wait above, which the patch already opens.
The patch changes each `E1 18` to `E1 08` (`MOVB RL4,#0`), so the flag can never become nonzero. RL4 is overwritten or the
routine returns right after every one of those stores (checked in all four builds), nothing else writes the flag (no word
write covers it, no pointer to it), and the HDD unlock / X-Wall 3DES / serving code is untouched. The checksums stay
valid: the boot loader checks the app header at power-on (A/B 0x10000, C/D 0x30000) and stays in its update mode if it
doesn't match. C/D: the 0x30000 checksum is rewritten. A/B: see BALANCE below (both headers kept valid).

Only images whose code region matches a known build exactly are patched (fingerprint over the checksummed region with
the patch bytes normalised), so a different or damaged firmware is refused rather than guessed at. The output is a new
file; the input is never changed. Flash it with a hardware NOR programmer, onto THE SAME UNIT the dump came from (the ID
block at 0x4000 holds the unit's serial and flags). Untested on hardware.
"""
import hashlib, os, struct, sys

BUILDS = {
    "A": dict(version="0.76", units="056, 175, 628, 895, 1192", header=0x10000, flag=0xBAC3,
              sites=(0x2495C, 0x249B0, 0x24C74, 0x24CE4, 0x24D26), clears=2, fp="4ee644ce14819281",
              inner=0x20000, balance=0x7FFFF, orig_ck=0x8640,
              note="HDD bring-up also waits on the flag (0x21624); the patch opens it"),
    "B": dict(version="0.70", units="085", header=0x10000, flag=0xBAC3,
              sites=(0x24650, 0x24968, 0x249D8, 0x24A1A), clears=3, fp="0915174afe3061d2",
              inner=0x20000, balance=0x7FFFF, orig_ck=0x7193,
              note="no HDD bring-up wait in this build, so bank 1 boots without a dongle; games still need it"),
    "C": dict(version="1.40", units="1327, 1443", header=0x30000, flag=0xBAF9,
              sites=(0x360B6, 0x360DE, 0x36130, 0x363C2, 0x36432, 0x36472), clears=1, fp="b3ffa12f485071d0",
              note="start-up sets the flag to 1 and HDD bring-up waits on it (0x32784), so without the patch the "
                   "drive never initialises; FD00.10 is 'drive init done', not a dongle check"),
    "D": dict(version="1.28", units="HT081 (Hotel)", header=0x30000, flag=0xBACD,
              sites=(0x352B8, 0x352E0, 0x35332, 0x355C4, 0x35634, 0x35674), clears=1, fp="61ead23bb39c5f7f",
              note="as C (HDD bring-up waits at 0x3230C); FD00.10 is the drive-timeout restart bit, not a dongle check"),
}
NOR_SIZE = 0x80000


class PatchError(Exception):
    pass


def _hdr(d, b, at=None):
    ck, ln = struct.unpack_from("<HI", d, b["header"] if at is None else at)
    return ck, ln


def _store(flag, imm):
    return bytes([0xE1, 0x08 | (imm << 4), 0xF7, 0xF8, flag & 0xFF, flag >> 8])


def _fingerprint(d, b):
    ck, ln = _hdr(d, b)
    h = b["header"]
    if not 0x1000 < ln <= NOR_SIZE - h:
        return None
    region = bytearray(d[h + 6:h + ln])
    for s in b["sites"]:
        region[s + 1 - (h + 6)] = 0x18
    if b.get("balance") is not None and h + 6 <= b["balance"] < h + ln:
        region[b["balance"] - (h + 6)] = 0x00          # the balance byte this tool may set (0 in every original)
    return hashlib.sha1(region).hexdigest()[:16]


def checksum(d, b, at=None):
    """u16 byte sum of the region a checksum header covers (+6 .. +len)."""
    h = b["header"] if at is None else at
    ck, ln = _hdr(d, b, h)
    return sum(d[h + 6:h + ln]) & 0xFFFF


def headers(d, b):
    """Every checksum header of the build: [(address, stored, computed)]. A/B have two (see BALANCE below)."""
    out = [(b["header"],) + (_hdr(d, b)[0], checksum(d, b))]
    if b.get("inner") is not None:
        out.append((b["inner"], _hdr(d, b, b["inner"])[0], checksum(d, b, b["inner"])))
    return out


# BALANCE (builds A/B). The boot loader checks the header at 0x10000 (covers 0x10006-0x7FFFF) at power-on; the
# updater stage (0x10000-0x1FFFF, never erased by a USB update) checks the header at 0x20000 (covers 0x20006-0x7FFFF)
# when a USB update finishes (0x0B). SES keeps the 0x20000 header at 00 00 and the bytes it covers summing to 0 mod
# 0x10000, using balance bytes in the zero tail at the end of the NOR (A: DA at 0x7FFEC, B: 98 at 0x7FFA9), so a USB
# update of 0x20000+ never changes the 0x10000 sum. This tool does the same: it puts the patch's byte difference
# (0x10 per site) into the last tail byte 0x7FFFF, so both headers stay valid and the 0x10000 checksum is unchanged.
# v1.8.0 instead rewrote the 0x10000 checksum and left 0x20000 stale ("legacy" below): fine for a programmer, but a
# USB update with it would fail its 0x0B check. patch() converts legacy images.


def identify(d):
    """Analysis of a NOR image: build, serial, flag, sites (patched or not), checksum state."""
    if len(d) != NOR_SIZE:
        raise PatchError("a Starlight NOR image is 512 KiB (0x80000 bytes); this file is 0x%X" % len(d))
    serial = d[0x4000:0x400E].decode("latin-1", "replace").strip("\0 \xff")
    found = None
    for name, b in BUILDS.items():
        try:
            if _fingerprint(d, b) == b["fp"]:
                found = name
                break
        except struct.error:
            pass
    info = {"serial": serial, "id_version": d[0x401E], "build": found}
    if not found:
        info["scan"] = scan(d)
        return info
    b = BUILDS[found]
    state = []
    for s in b["sites"]:
        cur = d[s:s + 6]
        state.append("patched" if cur == _store(b["flag"], 0) else "original" if cur == _store(b["flag"], 1) else "other")
    ck, ln = _hdr(d, b)
    hs = headers(d, b)
    info.update(b, sites_state=state, stored_ck=ck, calc_ck=checksum(d, b), applen=ln, headers=hs,
                headers_ok=all(st == c for _, st, c in hs),
                patched=all(x == "patched" for x in state), original=all(x == "original" for x in state))
    if b.get("balance") is not None:
        info["balance_byte"] = d[b["balance"]]
        info["legacy"] = info["patched"] and hs[0][1] == hs[0][2] and hs[1][1] != hs[1][2]   # v1.8.0 output
    return info


def scan(d):
    """For an unknown image: the byte most often tested by `MOVB RL4,[x]; JMPR cc_NZ` and its `=1` stores (info only)."""
    import collections, re
    c = collections.Counter(struct.unpack("<H", m.group(1))[0] for m in re.finditer(rb"\xF3\xF8(..)\x3D", d, re.S))
    if not c:
        return None
    flag, n = c.most_common(1)[0]
    sets = [m.start() for m in re.finditer(re.escape(_store(flag, 1)), d)]
    return {"flag": flag, "readers": n, "set_sites": sets}


def _balance(out, b):
    """A/B: set the tail balance byte so the 0x20000 region sums to its stored checksum again (both headers valid)."""
    out[b["balance"]] = 0
    need = (_hdr(out, b, b["inner"])[0] - checksum(out, b, b["inner"])) & 0xFFFF
    if need > 0xFF:
        raise PatchError("can't balance: the 0x20000 region is off by 0x%X (one byte holds at most 0xFF)" % need)
    out[b["balance"]] = need


def patch(d):
    """Return (new image bytes, info). Raises PatchError for unknown or already patched images.
    A/B: also converts a v1.8.0 ("legacy") patched image to the balanced form."""
    info = identify(d)
    if not info["build"]:
        s = info.get("scan")
        hint = (" Closest match: flag 0x%04X read by %d handlers, %d '=1' stores. Not patched: only known builds are." %
                (s["flag"], s["readers"], len(s["set_sites"]))) if s else ""
        raise PatchError("unknown firmware: the code doesn't match any known build (A 0.76, B 0.70, C 1.40, D 1.28)." + hint)
    b = BUILDS[info["build"]]
    if info["patched"] and info.get("legacy"):
        out = bytearray(d)
        struct.pack_into("<H", out, b["header"], b["orig_ck"])     # back to the factory 0x10000 checksum
        _balance(out, b)
        new = identify(bytes(out))
        if not (new["patched"] and new["headers_ok"] and new["stored_ck"] == b["orig_ck"]):
            raise PatchError("couldn't convert this v1.8.0 image: its checksums don't work out (was it changed elsewhere?)")
        info.update(new_ck=new["stored_ck"], converted=True, balance_set=new["balance_byte"])
        return bytes(out), info
    if info["patched"]:
        raise PatchError("this image is already patched (build %s, all %d sites)" % (info["build"], len(info["sites"])))
    if not info["original"]:
        raise PatchError("build %s, but the patch sites are in an unexpected state: %s" % (info["build"], info["sites_state"]))
    if not info["headers_ok"]:
        bad = ", ".join("0x%X (stored 0x%04X, computed 0x%04X)" % h for h in info["headers"] if h[1] != h[2])
        raise PatchError("a checksum doesn't match: %s. The image is damaged or was modified; not patching" % bad)
    out = bytearray(d)
    for s in info["sites"]:
        out[s + 1] = 0x08
    if b.get("balance") is not None:
        if d[b["balance"]] != 0:
            raise PatchError("the balance byte at 0x%X isn't 0 in this image; not patching" % b["balance"])
        _balance(out, b)                       # 0x10000 sum is unchanged, so its header stays as it is
    else:
        struct.pack_into("<H", out, b["header"], checksum(out, b))
    new = identify(bytes(out))
    assert new["patched"] and new["headers_ok"] and new["build"] == info["build"]
    info["new_ck"] = new["stored_ck"]
    info["balance_set"] = new.get("balance_byte")
    return bytes(out), info


def describe(info):
    if not info["build"]:
        return "Unknown firmware (serial %s)" % info["serial"]
    st = "already patched" if info["patched"] else "original" if info["original"] else "mixed"
    return ("Build %s (firmware %s, units %s), serial %s: dongle flag 0x%04X, %d '=1' stores, %s; checksum header 0x%X "
            "%s" % (info["build"], info["version"], info["units"], info["serial"], info["flag"], len(info["sites"]),
                    st + (" (v1.8.0 form: 0x20000 checksum stale)" if info.get("legacy") else ""), info["header"],
                    ", ".join("0x%X %s" % (a, "OK" if x == y else "MISMATCH") for a, x, y in info["headers"])))


def main(argv):
    if len(argv) < 2:
        print("usage: nodongle.py NOR.bin [OUT.bin]   (writes NOR-NODONGLE.bin by default; never changes NOR.bin)")
        return 2
    d = open(argv[1], "rb").read()
    info = identify(d)
    print(describe(info))
    if not info["build"]:
        print("scan:", info.get("scan"))
    try:
        new, info = patch(d)
    except PatchError as e:
        print("not patched:", e)
        return 1
    out = argv[2] if len(argv) > 2 else os.path.splitext(argv[1])[0] + "-NODONGLE.bin"
    if os.path.abspath(out) == os.path.abspath(argv[1]):
        print("refusing to overwrite the input")
        return 1
    open(out, "wb").write(new)
    for s in info["sites"]:
        print("  0x%05X: E1 18 -> E1 08   (MOVB RL4,#1 -> #0 before MOVB [0x%04X],RL4)" % (s, info["flag"]))
    if info.get("balance_set") is not None:
        print("  balance byte 0x%X = 0x%02X; checksum 0x%X unchanged (0x%04X), 0x%X valid" % (
            info["balance"], info["balance_set"], info["header"], info["new_ck"], info["inner"]))
    else:
        print("  checksum 0x%X: 0x%04X -> 0x%04X" % (info["header"], info["stored_ck"], info["new_ck"]))
    if info.get("converted"):
        print("  (converted a v1.8.0 patched image to the balanced form)")
    print("wrote", out, "- flash it to the same unit (programmer, or supern0va's Flash firmware over USB); untested on hardware")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
