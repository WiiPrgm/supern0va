"""Flash a NOR image's application area over USB, with the boards' own update protocol (traced, NOT run on hardware).

Protocol (the same vendor requests as the LodgeNet GameCube unit's BeginFlashUpdate / ProgramFlashBlock /
EndFlashUpdate), traced in all four builds (FORMAT.md, "Firmware update over USB"):

  0x09  IN  wValue 0x1234, wLength 1   app hands over to the updater, which erases the update area (AMD sector
                                       erase) and only then answers: 0 = erased, 1 = erase failed. Other wValue
                                       -> 2 and nothing happens. Sent again in update mode it erases again and
                                       restarts the write pointer, so a failed attempt is retried from the start.
  0x0A  OUT wLength <= 0x100           programs the data at the write pointer, then advances it. wValue (the
                                       LodgeNet block number) is ignored: blocks must go in order, none skipped.
                                       A failed write (DQ5 timeout) or a write outside the area STALLs.
  0x0B  IN  wLength 1                  checks the area's checksum header: 0 = OK, the new app starts at once;
                                       1 = mismatch, the board stays in update mode.
  0x02  IN  wLength 1                  in update mode: 9 (A/B updater) or 3 (boot loader). The app never answers 3/9.
  0x19  IN  wLength 0x10               first 16 bytes of the ID block (serial), in the A/B updater and C/D loader.
  0x69  IN  wLength 0x100              A/B updater only: read 256 bytes at wValue << 8 (used to verify every block).

Who answers, and what it writes:
  A/B (0.76/0.70), after the app's 0x09: the updater stage at 0x10000-0x1FFFF (inside the app image, never erased)
      erases and writes 0x20000-0x7FFFF; 0x0B checks the header at 0x20000. At power-on the boot loader checks the
      header at 0x10000 (covers 0x10006-0x7FFFF), so the image must keep both valid (nodongle.py balances A/B).
  A/B boot loader (power-on, when the 0x10000 check fails): the C161's on-chip USB (1398:0051, full speed), erases
      and writes 0x10000-0x7FFFF, checks 0x10000. Whether that port reaches a connector is unknown.
  C/D (1.40/1.28): the boot loader at 0x0000-0x607D, both after 0x09 (port stays 1398:000A) and at power-on when the
      0x30000 check fails (it loads the FPGA from 0x10000-0x2FFFF itself and enumerates as 1398:0051, high speed).
      It erases and writes 0x30000-0x7FFFF and checks 0x30000. No 0x69.
"""
import struct
import time

try:
    from . import nodongle as nd
except ImportError:                     # standalone copy (starlight_usb/flash/usbflash.py, repo-root nodongle.py)
    import nodongle as nd

BLOCK = 0x100
MAGIC = 0x1234
NOR_SIZE = 0x80000
ERASE_TIMEOUT_MS = 120000          # up to 6 x 64 KiB sector erases
BLOCK_TIMEOUT_MS = 10000
FINISH_TIMEOUT_MS = 30000
SKIP = (0xE000, 0x10000)           # not read over USB (chip RAM/SFR window); erased (FF) on every known dump

TARGETS = {
    "AB-updater": dict(start=0x20000, header=0x20000, state=9, readback=True, id19=True,
                       who="0.76/0.70 updater stage (0x10000-0x1FFFF of the app image)"),
    "AB-boot": dict(start=0x10000, header=0x10000, state=3, readback=False, id19=False,
                    who="0.76/0.70 boot loader on the C161 on-chip USB (1398:0051)"),
    "CD-boot": dict(start=0x30000, header=0x30000, state=3, readback=False, id19=True,
                    who="1.40/1.28 boot loader"),
}
GROUP = {"A": "AB", "B": "AB", "C": "CD", "D": "CD"}
UPDATE_STATES = (3, 9)


class FlashError(Exception):
    pass


def target_for(build_or_group, mode, bcd_usb=None):
    """mode 'app' (the app is running; 0x09 hands over) or 'update' (0x02 said 3/9) or 'recovery' (1398:0051)."""
    g = GROUP.get(build_or_group, build_or_group)
    if mode in ("app", "update"):
        return "AB-updater" if g == "AB" else "CD-boot"
    if mode == "recovery":
        if g in ("AB", "CD"):
            return g + "-boot"
        if bcd_usb is not None:                  # 0.76/0.70 loader: USB 1.1 descriptor; 1.40/1.28: USB 2.0
            return "AB-boot" if bcd_usb < 0x0200 else "CD-boot"
    raise FlashError("can't tell which updater answers (build %s, mode %s)" % (build_or_group, mode))


def _hdr_ok(d, at):
    ck, ln = struct.unpack_from("<HI", d, at)
    if not 6 < ln <= NOR_SIZE - at:
        return False, ck, None, ln
    calc = sum(d[at + 6:at + ln]) & 0xFFFF
    return calc == ck, ck, calc, ln


def _same_outside(a, b, end):
    """a[:end] == b[:end] except the SKIP window (not readable over USB)."""
    return a[:SKIP[0]] == b[:SKIP[0]] and a[SKIP[1]:end] == b[SKIP[1]:end]


def plan(image, target, board_nor=None, allow_same=False):
    """Check an image for flashing with `target` and return the plan. Raises FlashError with the reason.
    board_nor: the unit's current NOR (USB dump or backup). Required: what isn't rewritten must already match."""
    if len(image) != NOR_SIZE:
        raise FlashError("a NOR image is 512 KiB (0x80000 bytes); this one is 0x%X" % len(image))
    t = TARGETS[target]
    info = nd.identify(image)
    if not info["build"]:
        raise FlashError("unknown firmware: the image doesn't match a known build (A 0.76, B 0.70, C 1.40, D 1.28); "
                         "only known builds are flashed")
    if GROUP[info["build"]] + "-" != target[:3]:
        raise FlashError("this is a build %s image (%s), but the board's updater is the %s" % (
            info["build"], info["version"], t["who"]))
    if info.get("legacy"):
        raise FlashError("this is a v1.8.0 dongle-patched image: its 0x20000 checksum is stale, so the update's final "
                         "check (0x0B) would fail. Run 'Patch out dongle check' on it once to convert it.")
    for at in sorted({t["header"]} | {a for a, _, _ in info["headers"]}):
        ok, ck, calc, ln = _hdr_ok(image, at)
        if not ok:
            raise FlashError("the checksum header at 0x%X doesn't match (stored 0x%04X, computed %s); the board "
                             "would reject it" % (at, ck, "0x%04X" % calc if calc is not None else "-"))
    start = t["start"]
    last = max((i for i in range(start, NOR_SIZE) if image[i] != 0xFF), default=start)
    end = min(NOR_SIZE, (last // BLOCK + 1) * BLOCK)
    p = dict(target=target, who=t["who"], build=info["build"], version=info["version"], serial=info["serial"],
             start=start, end=end, blocks=(end - start) // BLOCK, header=t["header"], state=t["state"],
             readback=t["readback"], id19=t["id19"], image_id=image[0x4000:0x4010], patched=info["patched"])
    if board_nor is not None:
        if len(board_nor) != NOR_SIZE:
            raise FlashError("the board's NOR dump isn't 512 KiB")
        if board_nor[0x4000:0x4100] != image[0x4000:0x4100]:
            raise FlashError("the image's ID block (serial %s) isn't this unit's (%s): flash a unit only with its own "
                             "image" % (info["serial"], board_nor[0x4000:0x400E].decode("latin-1", "replace")))
        if not _same_outside(image, board_nor, start):
            bad = next(i for i in range(start) if image[i] != board_nor[i] and not SKIP[0] <= i < SKIP[1])
            raise FlashError("the image differs from the board below 0x%X (first at 0x%05X). That area isn't rewritten "
                             "by a USB update, so the result wouldn't match the image; use a programmer" % (start, bad))
        b = nd.identify(board_nor)
        if b["build"] and b["build"] != info["build"]:
            raise FlashError("the board runs build %s, the image is build %s" % (b["build"], info["build"]))
        diffs = [i for i in range(start, NOR_SIZE) if image[i] != board_nor[i]]
        if not diffs and not allow_same:
            raise FlashError("the image is identical to what the board already has: nothing to flash")
        p["changed_bytes"] = len(diffs)
        p["board_patched"] = b.get("patched")
    return p


class Flasher:
    """Runs the update on a board object with ctrl_in(req, value, index, length, timeout=) / ctrl_out(...)."""

    def __init__(self, board, log=print, progress=None, cancelled=None):
        self.b, self.log, self.progress, self.cancelled = board, log, progress, cancelled

    def _in(self, req, value=0, length=1, timeout=None):
        return bytes(self.b.ctrl_in(req, value, 0, length, timeout=timeout))

    def _check_id(self, p, when):
        idb = self._in(0x19, 0, 0x10)
        if idb != p["image_id"]:
            raise FlashError("the board's ID block (%r) isn't the image's (%r): wrong unit, stopped %s" % (
                idb, p["image_id"], when))

    def run(self, image, p, mode="app"):
        """Erase, program and finish. mode: 'app' (0x09 from the running app) or 'update'/'recovery' (the updater
        is already answering). Returns a result dict; raises FlashError (the board is then in update mode and the
        same call can be retried)."""
        t0 = time.monotonic()
        if mode != "app":
            st = self._in(0x02)
            if st[:1] != bytes([p["state"]]):
                raise FlashError("the board reports state %s, not %d (the %s)" % (st.hex(), p["state"], p["who"]))
            if p["id19"]:
                self._check_id(p, "before erasing")
        self.log("[flash] 0x09 0x1234: hand over to the %s and erase 0x%05X-0x7FFFF (up to %d s)…" % (
            p["who"], p["start"], ERASE_TIMEOUT_MS // 1000))
        try:
            r = self._in(0x09, MAGIC, 1, ERASE_TIMEOUT_MS)
        except Exception as e:
            raise FlashError("0x09 didn't complete (%s). If the board still answers 0x02 with 3 or 9 it's in update "
                             "mode: run Flash firmware again to retry." % e)
        if r[:1] != b"\x00":
            raise FlashError("erase failed (0x09 returned %s)" % r.hex())
        st = self._in(0x02)
        if st[:1] != bytes([p["state"]]):
            raise FlashError("after 0x09 the board reports state %s, expected %d (update mode); stopping" % (st.hex(), p["state"]))
        self.log("[flash] erased in %.1f s; board in update mode (0x02 = %d)" % (time.monotonic() - t0, p["state"]))
        if p["id19"]:
            self._check_id(p, "after the erase, before writing (the app area is erased: flash this unit's own image)")
        if p["readback"]:
            if self._in(0x69, p["start"] >> 8, BLOCK) != b"\xff" * BLOCK:
                raise FlashError("the first page of the update area isn't erased; stopping before writing")
        for i in range(p["blocks"]):
            if self.cancelled and self.cancelled():
                raise FlashError("cancelled after %d of %d blocks; the board stays in update mode (retry to finish)" % (
                    i, p["blocks"]))
            a = p["start"] + i * BLOCK
            blk = image[a:a + BLOCK]
            try:
                self.b.ctrl_out(0x0A, i & 0xFFFF, 0, blk, timeout=BLOCK_TIMEOUT_MS)
            except Exception as e:
                raise FlashError("writing block %d (0x%05X) failed: %s" % (i, a, e))
            if p["readback"]:
                got = self._in(0x69, a >> 8, BLOCK)
                if got != blk:
                    bad = next(k for k in range(BLOCK) if got[k] != blk[k])
                    raise FlashError("read-back of 0x%05X differs at +0x%02X (wrote %02X, read %02X); stopping" % (
                        a, bad, blk[bad], got[bad]))
            if self.progress:
                self.progress(i + 1, p["blocks"])
        self.log("[flash] %d blocks written (0x%05X-0x%05X)%s; 0x0B: checking 0x%X…" % (
            p["blocks"], p["start"], p["end"] - 1, ", each read back" if p["readback"] else "", p["header"]))
        r = self._in(0x0B, 0, 1, FINISH_TIMEOUT_MS)
        if r[:1] != b"\x00":
            raise FlashError("the board's checksum check failed (0x0B returned %s); it stays in update mode. Retry, "
                             "or flash with a programmer" % r.hex())
        self.log("[flash] 0x0B OK: checksum at 0x%X matches; the new firmware is starting (%.1f s total)" % (
            p["header"], time.monotonic() - t0))
        return {"blocks": p["blocks"], "seconds": time.monotonic() - t0}


# ---------------------------------------------------------------- simulator (tests, "simulate" in the GUI)

class SimStall(Exception):
    pass


class SimBoard:
    """A board as traced: app mode answers 0x02 = 1; 0x09 0x1234 erases the target's area (sector by sector) and
    enters update mode; 0x0A programs (flash AND semantics, DQ7 verify -> STALL), 0x0B checks the header."""

    def __init__(self, nor, target, mode="app", fail=None):
        self.nor, self.t, self.target = bytearray(nor), TARGETS[target], target
        self.mode, self.ptr, self.fail, self.blocks = mode, None, fail or {}, 0
        self.trace = lambda m: None

    def ctrl_in(self, req, value=0, index=0, length=1, timeout=None):
        if req == 0x02:
            return bytes([self.t["state"] if self.mode == "update" else 1])
        if req == 0x09:
            if value != MAGIC:
                return b"\x02"
            if self.fail.get("erase"):
                return b"\x01"
            for a in range(self.t["start"], NOR_SIZE):
                self.nor[a] = 0xFF
            self.mode, self.ptr = "update", self.t["start"]
            return b"\x00"
        if self.mode != "update":
            if req == 0x69 and self.target.startswith("AB"):   # the A/B app's flash read (C/D apps have no 0x69)
                a = value << 8
                return bytes(self.nor[a:a + 0x100])
            raise SimStall("app-mode request 0x%02X not simulated" % req)
        if req == 0x19 and self.t["id19"]:
            return bytes(self.nor[0x4000:0x4010])
        if req == 0x69 and self.t["readback"]:
            a = value << 8
            return bytes(self.nor[a:a + 0x100])
        if req == 0x0B:
            ok, _, _, _ = _hdr_ok(self.nor, self.t["header"])
            if ok:
                self.mode = "app"
            return b"\x00" if ok else b"\x01"
        raise SimStall("STALL 0x%02X" % req)

    def ctrl_out(self, req, value=0, index=0, data=b"", timeout=None):
        if self.mode != "update" or req != 0x0A or len(data) > 0x100:
            raise SimStall("STALL 0x%02X" % req)
        if self.ptr < self.t["start"] or self.ptr + len(data) > NOR_SIZE:
            raise SimStall("STALL: write outside the update area")
        self.blocks += 1
        if self.fail.get("drop") == self.blocks:             # transfer "succeeds" on the host, never reaches flash
            return len(data)
        for k, v in enumerate(data):
            a = self.ptr + k
            if self.fail.get("stuck") == a:                  # a bit that can't be programmed
                v |= 0x01
            self.nor[a] &= v
        if any(self.nor[self.ptr + k] != data[k] for k in range(len(data))):
            raise SimStall("STALL: program verify failed")
        self.ptr += len(data)
        return len(data)
