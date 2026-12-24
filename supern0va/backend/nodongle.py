"""Patch the dongle (controller-select PCB) check out of a Starlight board's NOR image.

How the check works (same design in every build, different addresses):
  * One RAM byte is the "dongle authorized" flag: 0 = serve, nonzero = refuse. 27 Wii drive-command handlers each do
    `MOVB RL4,[flag]; JMPR cc_NZ,<error 0xAC>`, and build A also checks it on the mount path (`CMPB RL4,#1`).
  * Only the dongle UART state machine writes it: some sites clear it (from ZEROS), the rest set it to 1 with
    `E1 18 F7 F8 lo hi` = `MOVB RL4,#1; MOVB [flag],RL4`. In builds C and D the handshake reset itself sets it to 1,
    so those boards refuse everything until a dongle answers.
The patch changes each `E1 18` to `E1 08` (`MOVB RL4,#0`), so the flag can never become nonzero. RL4 is overwritten or the
routine returns right after every one of those stores (checked in all four builds), nothing else writes the flag (no word
write covers it, no pointer to it), and the HDD unlock / X-Wall 3DES / serving code is untouched. Then the app checksum
header is repaired (the runtime doesn't check it; the USB boot loader does when programming).

Only images whose code region matches a known build exactly are patched (fingerprint over the checksummed region with
the patch bytes normalised), so a different or damaged firmware is refused rather than guessed at. The output is a new
file; the input is never changed. Flash it with a hardware NOR programmer, onto THE SAME UNIT the dump came from (the ID
block at 0x4000 holds the unit's serial and flags). Untested on hardware.
"""
import hashlib, os, struct, sys

BUILDS = {
    "A": dict(version="0.76", units="056, 175, 628, 895, 1192", header=0x10000, flag=0xBAC3,
              sites=(0x2495C, 0x249B0, 0x24C74, 0x24CE4, 0x24D26), clears=2, fp="4ee644ce14819281",
              note="also checks the flag on the mount path (0x21624)"),
    "B": dict(version="0.70", units="085", header=0x10000, flag=0xBAC3,
              sites=(0x24650, 0x24968, 0x249D8, 0x24A1A), clears=3, fp="0915174afe3061d2",
              note="mount-path check already removed by SES, so bank 1 boots without a dongle; games still need it"),
    "C": dict(version="1.40", units="1327, 1443", header=0x30000, flag=0xBAF9,
              sites=(0x360B6, 0x360DE, 0x36130, 0x363C2, 0x36432, 0x36472), clears=1, fp="b3ffa12f485071d0",
              note="the handshake reset sets the flag to 1; separate FD00.10 tests (11) are untraced"),
    "D": dict(version="1.28", units="HT081 (Hotel)", header=0x30000, flag=0xBACD,
              sites=(0x352B8, 0x352E0, 0x35332, 0x355C4, 0x35634, 0x35674), clears=1, fp="61ead23bb39c5f7f",
              note="same code as C up to 0x2FFFF; one FD00.10 test, untraced"),
}
NOR_SIZE = 0x80000


class PatchError(Exception):
    pass


def _hdr(d, b):
    ck, ln = struct.unpack_from("<HI", d, b["header"])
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
    return hashlib.sha1(region).hexdigest()[:16]


def checksum(d, b):
    ck, ln = _hdr(d, b)
    return sum(d[b["header"] + 6:b["header"] + ln]) & 0xFFFF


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
    info.update(b, sites_state=state, stored_ck=ck, calc_ck=checksum(d, b), applen=ln,
                patched=all(x == "patched" for x in state), original=all(x == "original" for x in state))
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


def patch(d):
    """Return (new image bytes, info). Raises PatchError for unknown or already patched images."""
    info = identify(d)
    if not info["build"]:
        s = info.get("scan")
        hint = (" Closest match: flag 0x%04X read by %d handlers, %d '=1' stores. Not patched: only known builds are." %
                (s["flag"], s["readers"], len(s["set_sites"]))) if s else ""
        raise PatchError("unknown firmware: the code doesn't match any known build (A 0.76, B 0.70, C 1.40, D 1.28)." + hint)
    if info["patched"]:
        raise PatchError("this image is already patched (build %s, all %d sites)" % (info["build"], len(info["sites"])))
    if not info["original"]:
        raise PatchError("build %s, but the patch sites are in an unexpected state: %s" % (info["build"], info["sites_state"]))
    if info["stored_ck"] != info["calc_ck"]:
        raise PatchError("the app checksum at 0x%X doesn't match (stored 0x%04X, computed 0x%04X): the image is damaged or "
                         "was modified; not patching" % (info["header"], info["stored_ck"], info["calc_ck"]))
    out = bytearray(d)
    for s in info["sites"]:
        out[s + 1] = 0x08
    struct.pack_into("<H", out, info["header"], checksum(out, BUILDS[info["build"]]))
    new = identify(bytes(out))
    assert new["patched"] and new["stored_ck"] == new["calc_ck"] and new["build"] == info["build"]
    info["new_ck"] = new["stored_ck"]
    return bytes(out), info


def describe(info):
    if not info["build"]:
        return "Unknown firmware (serial %s)" % info["serial"]
    st = "already patched" if info["patched"] else "original" if info["original"] else "mixed"
    return ("Build %s (firmware %s, units %s), serial %s: dongle flag 0x%04X, %d '=1' stores, %s; checksum header 0x%X "
            "%s" % (info["build"], info["version"], info["units"], info["serial"], info["flag"], len(info["sites"]), st,
                    info["header"], "OK" if info["stored_ck"] == info["calc_ck"] else "MISMATCH"))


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
    print("  checksum 0x%X: 0x%04X -> 0x%04X" % (info["header"], info["stored_ck"], info["new_ck"]))
    print("wrote", out, "- flash it to the same unit with a hardware programmer; untested on hardware")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
