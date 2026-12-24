"""Firmware patches for a Starlight board's NOR image: the dongle check (default), plus two optional Send to Wii fixes.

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

OPTIONAL PATCHES (v1.10.0, for Send to Wii; FORMAT.md "Send to Wii, traced"). On every known unit (ID byte 0x401F = 1)
a USB mount (0x04) swaps the bank instantly with no disc-change signal, eject (0x05) does nothing, and when the Wii next
restarts, the kiosk's "menu return" (five raw seeks after OSReturnToMenu) remounts bank 1 unless a menu-launched game
started a 0xAC-tick grace period (~20-35 s; USB mounts never start it).
  * sendlock: in the 0x04 completion, the 8 bytes `MOV R8,[slot]; CALLS unmount` (unmount is a no-op when 0x401F = 1)
    become `MOV R4,#0xAC; MOV [grace],R4`, so a USB mount starts the same grace period as a menu-launched game. Then
    Send to Wii + RESET on the Wii boots the sent game instead of the Starlight menu. Needs ID byte 0x401F = 1.
  * eject: the eject handler (0x05) calls the unmount body past its 0x401F test, so eject really drops the slot's disc
    line (FPGA reg 0x24 bit 12+slot) until the next mount, like a 0x401F = 0 unit. Experimental.

Only images whose code region matches a known build exactly are patched (fingerprint over the checksummed region with
the patch bytes normalised), so a different or damaged firmware is refused rather than guessed at. The output is a new
file; the input is never changed. Flash it with a hardware NOR programmer, onto THE SAME UNIT the dump came from (the ID
block at 0x4000 holds the unit's serial and flags). Untested on hardware.
"""
import hashlib, os, struct, sys

# Optional patches: name -> [(address, original bytes, new bytes)] per build. The dongle patch is built from "sites".
SENDLOCK_NEW = bytes.fromhex("e6f4ac00f6f4")            # MOV R4,#0x00AC ; MOV [grace],R4  (+ 2-byte grace address)
BUILDS = {
    "A": dict(version="0.76", units="056, 175, 628, 895, 1192", header=0x10000, flag=0xBAC3,
              sites=(0x2495C, 0x249B0, 0x24C74, 0x24CE4, 0x24D26), clears=2, fp="4ee644ce14819281",
              inner=0x20000, tail=(0x7FFED, 0x80000), pad=(0x7F000, 0x7F100), orig_ck=0x8640,
              grace=0xBC2A, slot=0xBAD4, sendlock=(0x23926, 0x2394A, 0x2396E), unmount=0x25454, eject_call=0x22AE4,
              note="HDD bring-up also waits on the flag (0x21624); the patch opens it"),
    "B": dict(version="0.70", units="085", header=0x10000, flag=0xBAC3,
              sites=(0x24650, 0x24968, 0x249D8, 0x24A1A), clears=3, fp="0915174afe3061d2",
              inner=0x20000, tail=(0x7FFAA, 0x80000), pad=(0x7F000, 0x7F100), orig_ck=0x7193,
              grace=0xBC24, slot=0xBAD4, sendlock=(0x23682,), unmount=0x2512E, eject_call=0x22928,
              note="no HDD bring-up wait in this build, so bank 1 boots without a dongle; games still need it"),
    "C": dict(version="1.40", units="1327, 1443", header=0x30000, flag=0xBAF9,
              sites=(0x360B6, 0x360DE, 0x36130, 0x363C2, 0x36432, 0x36472), clears=1, fp="b3ffa12f485071d0",
              grace=0xB83C, slot=0xB97A, sendlock=(0x358D6,), unmount=0x372DE, eject_call=0x34570,
              note="start-up sets the flag to 1 and HDD bring-up waits on it (0x32784), so without the patch the "
                   "drive never initialises; FD00.10 is 'drive init done', not a dongle check"),
    "D": dict(version="1.28", units="HT081 (Hotel)", header=0x30000, flag=0xBACD,
              sites=(0x352B8, 0x352E0, 0x35332, 0x355C4, 0x35634, 0x35674), clears=1, fp="61ead23bb39c5f7f",
              grace=0xB812, slot=0xB950, sendlock=(0x34F94,), unmount=0x365BA, eject_call=0x33C7C,
              note="as C (HDD bring-up waits at 0x3230C); FD00.10 is the drive-timeout restart bit, not a dongle check"),
}
NOR_SIZE = 0x80000
PATCHES = ("dongle", "sendlock", "eject")
LABELS = {"dongle": "dongle check", "sendlock": "Send to Wii lock", "eject": "real eject"}


class PatchError(Exception):
    pass


def _calls(target):
    return bytes([0xDA, target >> 16, target & 0xFF, (target >> 8) & 0xFF])


def _store(flag, imm):
    return bytes([0xE1, 0x08 | (imm << 4), 0xF7, 0xF8, flag & 0xFF, flag >> 8])


def edits(b, name):
    """[(address, original bytes, patched bytes)] of one patch in build b."""
    if name == "dongle":
        return [(a, _store(b["flag"], 1), _store(b["flag"], 0)) for a in b["sites"]]
    if name == "sendlock":                   # MOV R8,[slot]; CALLS unmount  ->  MOV R4,#0xAC; MOV [grace],R4
        o = bytes([0xF2, 0xF8]) + struct.pack("<H", b["slot"]) + _calls(b["unmount"])
        return [(a, o, SENDLOCK_NEW + struct.pack("<H", b["grace"])) for a in b["sendlock"]]
    if name == "eject":                      # call the unmount body past `EXTS #0,#1; MOVB RL4,[0x401F]; JMPR cc_NZ`
        return [(b["eject_call"], _calls(b["unmount"]), _calls(b["unmount"] + 10))]
    raise KeyError(name)


def _hdr(d, b, at=None):
    ck, ln = struct.unpack_from("<HI", d, b["header"] if at is None else at)
    return ck, ln


def _normalise(region, base, b):
    """Put every patchable byte back to its original value (in a bytearray covering [base, base+len))."""
    for name in PATCHES:
        for a, o, n in edits(b, name):
            if base <= a and a + len(o) <= base + len(region):
                region[a - base:a - base + len(o)] = o
    for key, val in (("tail", 0x00), ("pad", 0xFF)):
        if b.get(key):
            lo, hi = b[key]
            for x in range(max(lo, base), min(hi, base + len(region))):
                region[x - base] = val


def _fingerprint(d, b):
    ck, ln = _hdr(d, b)
    h = b["header"]
    if not 0x1000 < ln <= NOR_SIZE - h:
        return None
    region = bytearray(d[h + 6:h + ln])
    _normalise(region, h + 6, b)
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
# update of 0x20000+ never changes the 0x10000 sum. This tool does the same: a shortfall goes into the zero tail from
# 0x7FFFF down (each byte up to 0xFF), an excess comes out of unused FF padding at 0x7F000-0x7F0FF, so both headers stay
# valid and the 0x10000 checksum keeps its factory value. v1.8.0 instead rewrote the 0x10000 checksum and left 0x20000
# stale ("legacy" below): fine for a programmer, but a USB update would fail its 0x0B check. patch() converts it.


def _state(d, b, name):
    st = []
    for a, o, n in edits(b, name):
        cur = d[a:a + len(o)]
        st.append("patched" if cur == n else "original" if cur == o else "other")
    return "patched" if all(x == "patched" for x in st) else "original" if all(x == "original" for x in st) else "mixed"


def identify(d):
    """Analysis of a NOR image: build, serial, patch states, checksum state."""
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
    info = {"serial": serial, "id_version": d[0x401E], "id_401f": d[0x401F], "build": found}
    if not found:
        info["scan"] = scan(d)
        return info
    b = BUILDS[found]
    ck, ln = _hdr(d, b)
    hs = headers(d, b)
    states = {n: _state(d, b, n) for n in PATCHES}
    dstate = [("patched" if d[s:s + 6] == _store(b["flag"], 0) else "original" if d[s:s + 6] == _store(b["flag"], 1)
               else "other") for s in b["sites"]]
    info.update(b, sites_state=dstate, stored_ck=ck, calc_ck=checksum(d, b), applen=ln, headers=hs,
                headers_ok=all(st == c for _, st, c in hs), states=states,
                patched=states["dongle"] == "patched", original=states["dongle"] == "original")
    if b.get("tail"):
        info["legacy"] = (any(x != "original" for x in states.values()) and hs[0][1] == hs[0][2] and hs[1][1] != hs[1][2])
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
    """A/B: make the 0x20000 region sum to its stored checksum again with the tail (up) and padding (down) bytes."""
    tlo, thi = b["tail"]
    plo, phi = b["pad"]
    out[tlo:thi] = bytes(thi - tlo)
    out[plo:phi] = b"\xff" * (phi - plo)
    need = (_hdr(out, b, b["inner"])[0] - checksum(out, b, b["inner"])) & 0xFFFF
    changed = []
    if need < 0x8000:
        a = thi - 1
        while need:
            if a < tlo:
                raise PatchError("can't balance: the 0x20000 region is short by more than the tail can hold")
            v = min(need, 0xFF)
            out[a] = v
            changed.append((a, v))
            need -= v
            a -= 1
    else:
        over = 0x10000 - need
        a = plo
        while over:
            if a >= phi:
                raise PatchError("can't balance: the 0x20000 region is over by more than the padding can absorb")
            v = min(over, 0xFF)
            out[a] = 0xFF - v
            changed.append((a, 0xFF - v))
            over -= v
            a += 1
    return changed


def patch(d, dongle=True, sendlock=False, eject=False):
    """Return (new image bytes, info). Applies the chosen patches (already applied ones are kept).
    Raises PatchError for unknown, damaged or mixed images, or when there's nothing to do."""
    info = identify(d)
    if not info["build"]:
        s = info.get("scan")
        hint = (" Closest match: flag 0x%04X read by %d handlers, %d '=1' stores. Not patched: only known builds are." %
                (s["flag"], s["readers"], len(s["set_sites"]))) if s else ""
        raise PatchError("unknown firmware: the code doesn't match any known build (A 0.76, B 0.70, C 1.40, D 1.28)." + hint)
    b = BUILDS[info["build"]]
    want = {"dongle": dongle, "sendlock": sendlock, "eject": eject}
    for n, st in info["states"].items():
        if st == "mixed":
            raise PatchError("build %s, but the %s bytes are in an unexpected state; not patching" % (info["build"], LABELS[n]))
    if (sendlock or eject) and info["id_401f"] != 1:
        raise PatchError("ID byte 0x401F is %d, not 1: the Send to Wii patches are for units that boot unlocked with "
                         "bank 1 mounted (0x401F = 1)" % info["id_401f"])
    todo = [n for n in PATCHES if want[n] and info["states"][n] == "original"]
    legacy = bool(info.get("legacy"))
    if not todo and not legacy:
        have = [LABELS[n] for n in PATCHES if info["states"][n] == "patched"]
        raise PatchError("nothing to do: already patched (%s)" % (", ".join(have) or "no patch chosen"))
    if not legacy and not info["headers_ok"]:
        bad = ", ".join("0x%X (stored 0x%04X, computed 0x%04X)" % h for h in info["headers"] if h[1] != h[2])
        raise PatchError("a checksum doesn't match: %s. The image is damaged or was modified; not patching" % bad)
    out = bytearray(d)
    for n in todo:
        for a, o, new in edits(b, n):
            out[a:a + len(new)] = new
    if b.get("tail"):
        struct.pack_into("<H", out, b["header"], b["orig_ck"])     # factory 0x10000 checksum (also undoes v1.8.0)
        info["balance_bytes"] = _balance(out, b)
    else:
        struct.pack_into("<H", out, b["header"], checksum(out, b))
    new = identify(bytes(out))
    if not (new["build"] == info["build"] and new["headers_ok"] and all(new["states"][n] == "patched" for n in todo)):
        raise PatchError("internal check failed after patching; nothing written")
    info.update(new_ck=new["stored_ck"], applied=todo, converted=legacy, new_states=new["states"])
    return bytes(out), info


def describe(info):
    if not info["build"]:
        return "Unknown firmware (serial %s)" % info["serial"]
    pats = ", ".join("%s %s" % (LABELS[n], info["states"][n]) for n in PATCHES)
    return ("Build %s (firmware %s, units %s), serial %s: %s%s; checksum %s" % (
        info["build"], info["version"], info["units"], info["serial"], pats,
        " (v1.8.0 form: 0x20000 checksum stale)" if info.get("legacy") else "",
        ", ".join("0x%X %s" % (a, "OK" if x == y else "MISMATCH") for a, x, y in info["headers"])))


def change_lines(info):
    """Human-readable list of what patch() changed (for the CLI and the GUI)."""
    b = BUILDS[info["build"]]
    out = []
    for n in info["applied"]:
        for a, o, new in edits(b, n):
            out.append("0x%05X  %s -> %s  (%s)" % (a, o.hex(" "), new.hex(" "), LABELS[n]))
    if info.get("balance_bytes") is not None:
        out.append("balance: %s; checksum 0x%X kept at 0x%04X, 0x%X valid" % (
            ", ".join("0x%05X = %02X" % x for x in info["balance_bytes"]) or "none needed", info["header"],
            info["new_ck"], info["inner"]))
    else:
        out.append("checksum 0x%X: 0x%04X -> 0x%04X" % (info["header"], info["stored_ck"], info["new_ck"]))
    if info.get("converted"):
        out.append("(converted a v1.8.0 patched image to the balanced form)")
    return out


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    opts = {a for a in argv[1:] if a.startswith("--")}
    if not args or opts - {"--sendlock", "--eject", "--no-dongle"}:
        print("usage: nodongle.py NOR.bin [OUT.bin] [--sendlock] [--eject] [--no-dongle]\n"
              "  default: patch out the dongle check; --sendlock / --eject: the Send to Wii patches (see the docstring).\n"
              "  Writes NOR-PATCHED.bin (NOR-NODONGLE.bin for the dongle patch alone); never changes NOR.bin.")
        return 2
    d = open(args[0], "rb").read()
    info = identify(d)
    print(describe(info))
    if not info["build"]:
        print("scan:", info.get("scan"))
    try:
        new, info = patch(d, dongle="--no-dongle" not in opts, sendlock="--sendlock" in opts, eject="--eject" in opts)
    except PatchError as e:
        print("not patched:", e)
        return 1
    only_dongle = info["applied"] in (["dongle"], [])
    out = args[1] if len(args) > 1 else os.path.splitext(args[0])[0] + ("-NODONGLE.bin" if only_dongle else "-PATCHED.bin")
    if os.path.abspath(out) == os.path.abspath(args[0]):
        print("refusing to overwrite the input")
        return 1
    open(out, "wb").write(new)
    for line in change_lines(info):
        print("  " + line)
    print("wrote", out, "- flash it to the same unit (programmer, or supern0va's Flash firmware over USB); untested on hardware")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
