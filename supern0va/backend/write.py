"""Write a game: build a .grvl (encrypted bank) and .irvl (title sector), extract them from an HDD image,
and stream them to the board over USB.

File types (both exactly as stored on a Starlight drive):
  .grvl  the bank: encrypted 0x8000 SDK header + disc + 0x18000 tail [+ box art / rating TPLs]
  .irvl  the bank's 0x200-byte title sector from the table at the start of the drive (not encrypted)

Build (no board needed). Sources must be debug-signed ("dev signed"); retail discs are refused with an
explanation, because they have to be re-signed first (rvthtool extract --recrypt=debug, or retail2starlight.py):
  plain debug-signed ISO           -> hdd.build_bank
  scrambled (3DES) disc, no header -> add the SDK header (data CRC from the decrypted disc) and the tail
  scrambled disc + header, no tail -> add the tail
  .grvl / .bank                    -> new .irvl; with TPLs ticked, a new .grvl with the art appended (replacing any)
HDD image: .irvl = table entry N (N * 0x200), .grvl = N's bank at 0x100000 + N * 0x118C30000, its stored length.
Write (board unlocked, state 6), traced in build A 0056:
  0x0E arm   IN 1, wValue = bank (< bank count). Zeroes the bank's title sector, sets the write LBA.
             replies: deferred 0 = armed, 1 = bank >= bank count, 2 = bank mounted (ejected and retried), 3 = locked/not ready
  bulk OUT 0x02, the encrypted bank in 128 KiB blocks (the FPGA sums a CRC-16 per block)
  0x0D       OUT 0x100: the first 256 bytes of the title sector (staging buffer 0xB758)
  0x0F finish IN 1: 0 = title written, 1 = name empty (staging byte 4 is 0), 2 = block-sum mismatch / error,
             3 = nothing armed, 4 = block-count mismatch
Standalone equivalents: starlight.py build/rawextract, starlight_usb/flows/write_bank.py.
"""
import os, re, struct
from . import hdd

BLOCK = hdd.UNIT                      # 0x20000
ARM = {0: "armed", 1: "bank number >= bank count", 2: "bank is mounted on the Wii (eject it first)", 3: "board locked or not ready"}
FINISH = {0: "title written", 1: "title name empty", 2: "block sum mismatch or write error",
          3: "no write armed", 4: "block count mismatch"}


class Abort(Exception):
    pass


RESIGN = ("This scrambled disc is retail-signed (%s). Starlight units only boot debug-signed discs; load the plain "
          "retail ISO instead, and Build re-signs it with the debug keys.")


def signing(view):
    """'debug', 'retail' or 'unknown' from the game partitions' ticket issuer."""
    try:
        games = [p for p in view.partitions() if p["type"] == 0]
    except Exception:
        return "unknown", []
    if not games:
        return "unknown", []
    if all("CA00000002" in p["issuer"] for p in games):
        return "debug", games
    if any("CA00000001" in p["issuer"] for p in games):
        return "retail", games
    return "unknown", games


def inspect(path):
    """What kind of source this is: {'kind': 'bank'|'enc_disc'|'enc_nopad'|'iso_debug'|'iso_retail', 'scrambled', 'sig', 'dual', ...}.
    iso_retail: plain retail-signed ISO; Build re-signs it with the debug keys (resign.py).
    bank     : a .grvl (encrypted SDK header + disc + tail [+ TPLs], whole 128 KiB blocks)
    enc_disc : scrambled (3DES) disc with no 0x8000 SDK header (the 0x18000 tail may or may not be there)
    enc_nopad: scrambled SDK header + disc, but no 0x18000 tail
    Retail-signed scrambled discs raise Abort(RESIGN)."""
    size = os.path.getsize(path)
    head = hdd.read_at(path, 0, 0x80)
    info = _encrypted_kind(path, size)
    if info:
        info["scrambled"] = True
        sig, games = signing(hdd.DiscView(path, info["disc_at"], encrypted=True))
        info["sig"] = sig
        info["ios"] = [p["ios"] for p in games]
        if sig == "retail":
            raise Abort(RESIGN % os.path.basename(path))
        return info
    if head[0x18:0x1C] != hdd.WII_MAGIC:
        raise Abort("not a Wii disc image, a scrambled Starlight disc or a .grvl (%d bytes = 0x%X; plain or scrambled "
                    ".iso/.img/.grvl only, convert WBFS/RVZ first)" % (size, size))
    v = hdd.DiscView(path)
    h = v.header()
    sig, parts = signing(v)
    if not parts:
        raise Abort("no game partition on this disc")
    if sig not in ("debug", "retail"):
        raise Abort("can't tell how this disc is signed (game partition issuer: %s)" % ", ".join(p["issuer"] for p in parts))
    dual = size > hdd.DISC_SIZE + hdd.SL_SLACK or any(p["data_off"] + p["data_size"] > hdd.DISC_SIZE for p in parts)
    return {"kind": "iso_debug" if sig == "debug" else "iso_retail", "scrambled": False, "sig": sig,
            "ios": [p["ios"] for p in parts], "dual": dual, "id": h["id"], "title": h["title"],
            "size": size, "parts": parts}


def _encrypted_kind(path, size):
    """Detect 3DES-encrypted sources by decrypting their start (any length, so short menu banks work too):
      bank     : encrypted SDK header (FF FF ...) + disc, whole 128 KiB blocks -> written as-is
      enc_nopad: encrypted SDK header + disc, not block-aligned / missing the 0x18000 tail -> tail added
      enc_disc : encrypted disc only, no SDK header -> header (new data CRC) and tail added"""
    if size < 0x8100 or size % 8:
        return None
    first = hdd.decrypt(hdd.read_at(path, 0, 0x80))
    has_hdr = first[:2] == b"\xff\xff" and hdd.decrypt(hdd.read_at(path, hdd.PRE_SIZE, 0x80))[0x18:0x1C] == hdd.WII_MAGIC
    if has_hdr:
        disc_at = hdd.PRE_SIZE
    elif first[0x18:0x1C] == hdd.WII_MAGIC:
        disc_at = 0
    else:
        return None
    h = hdd.decrypt(hdd.read_at(path, disc_at, 0x80))
    rest = size - disc_at
    if rest in (hdd.DISC_SIZE + hdd.PAD_SIZE, hdd.DL_DISC_SIZE + hdd.PAD_SIZE):
        disc_len, full, pad = rest - hdd.PAD_SIZE, True, 0  # full disc WITH its 0x18000 tail, only the header missing
    else:
        disc_len = rest
        full = disc_len in (hdd.DISC_SIZE, hdd.DL_DISC_SIZE)
        body = hdd.PRE_SIZE + disc_len
        pad = hdd.PAD_SIZE if full else (-body) % BLOCK    # full disc: 0x18000 tail; short (menu): fill the last block
    if has_hdr and pad == 0 and size % BLOCK == 0:
        kind = "bank"
    elif has_hdr:
        kind = "enc_nopad"
    else:
        kind = "enc_disc"
    return {"kind": kind, "dual": disc_len >= hdd.DL_DISC_SIZE, "size": size,
            "has_tpl": kind == "bank" and hdd.length_has_tpl(size), "disc_at": disc_at, "pad": pad,
            "disc_len": disc_len, "has_tail": rest != disc_len,
            "short": not full, "id": h[:6].decode("ascii", "replace"),
            "title": h[0x20:0x60].split(b"\0")[0].decode("ascii", "replace")}


def enc_data_crc(path, info, progress=None, cancelled=None):
    """SDK header data CRC: CRC-16 of the PLAIN disc, so the encrypted disc is decrypted once."""
    import binascii
    disc_len = info.get("disc_len", info["size"] - info["disc_at"])   # the disc only, never the tail
    c, done, CH = 0, 0, hdd.CHUNK
    with open(path, "rb") as f:
        f.seek(info["disc_at"])
        while done < disc_len:
            if cancelled and cancelled():
                raise Abort("cancelled while computing the checksum")
            d = f.read(min(CH, disc_len - done))
            c = binascii.crc_hqx(hdd.decrypt(d), c)
            done += len(d)
            if progress:
                progress(done, disc_len, "checksum")
    return c


def wrapped_chunks(path, info, header_enc, tpl1=None, tpl2=None):
    """The bank as stored, for an encrypted disc missing its header/tail:
    encrypted SDK header + encrypted disc (as-is) + 0x18000 zero tail [+ TPLs]. Yields bytes."""
    yield header_enc
    with open(path, "rb") as f:
        f.seek(info["disc_at"])
        while True:
            d = f.read(hdd.CHUNK)
            if not d:
                break
            yield d
    yield bytes(info.get("pad", hdd.PAD_SIZE))
    if tpl1 is not None or tpl2 is not None:
        if info.get("short"):
            raise Abort("box art can only be added to a full-size disc bank, not a short (menu) bank")
        if info["dual"]:
            left = hdd.DL_FILL_SIZE
            while left:
                n = min(left, hdd.CHUNK)
                yield bytes(n)
                left -= n
        for data, sz in ((tpl1, hdd.TPL1_SIZE), (tpl2, hdd.TPL2_SIZE)):
            data = data or b""
            if len(data) > sz:
                raise Abort("TPL is 0x%X bytes, slot holds 0x%X" % (len(data), sz))
            yield hdd.encrypt(data + bytes(sz - len(data)))


def wrapped_size(info, with_tpl):
    n = hdd.PRE_SIZE + (info["size"] - info["disc_at"]) + info.get("pad", hdd.PAD_SIZE)
    if with_tpl:
        n += (hdd.DL_FILL_SIZE if info["dual"] else 0) + hdd.TPL1_SIZE + hdd.TPL2_SIZE
    return n


def reblock(chunks):
    """Regroup a byte stream into 0x20000-byte blocks."""
    buf = b""
    for c in chunks:
        buf += c
        while len(buf) >= BLOCK:
            yield buf[:BLOCK]
            buf = buf[BLOCK:]
    if buf:
        raise Abort("stream is not a whole number of 128 KiB blocks (%d bytes left)" % len(buf))


def wrap_header(path, info, progress=None, cancelled=None, log=print):
    """Encrypted SDK header for an encrypted disc: existing one (enc_nopad) or a new one with the data CRC."""
    if info["kind"] == "enc_nopad":
        return hdd.read_at(path, 0, hdd.PRE_SIZE)
    log("[wrap] computing the data CRC (decrypting the disc once)")
    crc = enc_data_crc(path, info, progress, cancelled)
    log("[wrap] data CRC 0x%04X; new SDK header made" % crc)
    return hdd.encrypt(hdd.finalize_sdk_header(hdd.make_sdk_header(0), crc))


def load_art(path, kind):
    """TPL file as-is, or any image converted (kind 'box' 256x256, 'rating' 854x480)."""
    if not path:
        return None
    if path.lower().endswith(".tpl"):
        return open(path, "rb").read()
    return hdd.make_tpl_from_image(path, kind)


def irvl_path(grvl):
    return os.path.splitext(grvl)[0] + ".irvl"


def _write_irvl(grvl, title):
    p = irvl_path(grvl)
    with open(p, "wb") as f:
        f.write(title)
    return p


def bank_body_len(info):
    """Length of a .grvl without its TPL area (where appended art starts, before any dual-layer filler)."""
    if info.get("short"):
        raise Abort("box art can only be added to a full-size disc bank, not a short (menu) bank")
    return hdd.BANK_DL if info["dual"] else hdd.BANK_NO_TPL


def _art_chunks(info, tpl1, tpl2):
    if info["dual"]:
        left = hdd.DL_FILL_SIZE
        while left:
            n = min(left, hdd.CHUNK)
            yield bytes(n)
            left -= n
    for data, sz in ((tpl1, hdd.TPL1_SIZE), (tpl2, hdd.TPL2_SIZE)):
        data = data or b""
        if len(data) > sz:
            raise Abort("TPL is 0x%X bytes, slot holds 0x%X" % (len(data), sz))
        yield hdd.encrypt(data + bytes(sz - len(data)))


def _copy_chunks(path, off, length):
    with open(path, "rb") as f:
        f.seek(off)
        left = length
        while left:
            d = f.read(min(hdd.CHUNK, left))
            if not d:
                raise Abort("%s ends early" % path)
            left -= len(d)
            yield d


def _save_stream(out, chunks, total, progress, label="build"):
    bs, done = hdd.BlockSummer(), 0
    with open(out, "wb") as f:
        for blk in reblock(chunks):
            f.write(blk); bs.feed(blk); done += len(blk)
            if progress:
                progress(done, total, label)
    return bs.result()


def build(src, out, name, bank, tpl1=None, tpl2=None, log=print, progress=None, keys=None, ios=None):
    """Make OUT (.grvl) and its .irvl. With tpl1/tpl2 the art is appended. Returns (grvl path, irvl path, title).
    For a source that is already a .grvl and no art: only the .irvl is made (OUT is ignored).
    keys = (retail common key path, debug common key path): needed for a retail-signed ISO, re-signed on the fly.
    ios: change the game partitions' IOS (plain ISOs only; the TMD is re-signed with the debug key)."""
    hdd.PROGRESS_CB = progress
    info = inspect(src)
    art = tpl1 is not None or tpl2 is not None
    if ios is not None and not info["kind"].startswith("iso_") and any(i != ios for i in info.get("ios", [])):
        raise Abort("the IOS can only be changed when building from a plain ISO")
    try:
        if info["kind"] == "bank":
            if not art:
                title = title_for_bank_file(src, name, bank, progress)
                p = _write_irvl(src, title)
                log("[build] %s is already a .grvl: made %s" % (os.path.basename(src), os.path.basename(p)))
                return src, p, title
            body = bank_body_len(info)
            log("[build] copying the bank%s and appending box art + rating" % (" (dropping its old TPLs)" if info["has_tpl"] else ""))
            total = body + (hdd.DL_FILL_SIZE if info["dual"] else 0) + hdd.TPL1_SIZE + hdd.TPL2_SIZE

            def chunks():
                yield from _copy_chunks(src, 0, body)
                yield from _art_chunks(info, tpl1, tpl2)
            blocksum, count = _save_stream(out, chunks(), total, progress)
        elif info["kind"] in ("enc_disc", "enc_nopad"):
            log("[build] scrambled disc without %s: adding them" %
                ("header and tail" if info["kind"] == "enc_disc" else "the tail"))
            hdr = wrap_header(src, info, progress, None, log)
            blocksum, count = _save_stream(out, wrapped_chunks(src, info, hdr, tpl1, tpl2), wrapped_size(info, art), progress)
        else:
            patches = None
            from . import resign
            if info["kind"] == "iso_retail":
                rk, dk = keys or (None, None)
                patches = resign.build_patches(src, resign.load_key(rk, "retail"), resign.load_key(dk, "debug"), log, ios)
            elif ios is not None:
                patches = resign.ios_patches(src, ios, log) or None
            log("[build] scrambling %s into a %s bank%s" % (os.path.basename(src), "dual-layer" if info["dual"] else "single-layer",
                                                              ", re-signed with the debug keys" if patches else ""))
            bi = hdd.build_bank(out, src, None, tpl1, tpl2, None, jobs=1, dual_layer=info["dual"], patches=patches)
            blocksum, count = bi.blocksum, bi.count
            log("[build] data CRC 0x%04X" % bi.data_crc)
    finally:
        hdd.PROGRESS_CB = None
    title = hdd.make_title_sector(name, bank, blocksum, count, art)
    p = _write_irvl(out, title)
    log("[build] %s + %s: %d blocks (0x%X), block sum 0x%08X%s" % (os.path.basename(out), os.path.basename(p), count, count,
                                                                    blocksum, ", with TPLs" if art else ""))
    return out, p, title


def title_for_bank_file(path, name, bank, progress=None):
    """Title sector for a .grvl: from its .irvl (or old .title.bin) if present, renamed/renumbered; else computed."""
    for tpath in (irvl_path(path), path + ".title.bin"):
        if os.path.exists(tpath):
            t = bytearray(open(tpath, "rb").read()[:hdd.ENTRY_SIZE].ljust(hdd.ENTRY_SIZE, b"\0"))
            blocksum, count = struct.unpack_from("<II", t, 0x4C)
            if count * BLOCK == os.path.getsize(path):
                return hdd.make_title_sector(name, bank, blocksum, count, t[0x57] == 0x08, bytes(t))
    bs = hdd.BlockSummer()
    size, done = os.path.getsize(path), 0
    for d in _copy_chunks(path, 0, size):
        bs.feed(d); done += len(d)
        if progress:
            progress(done, size, "block sum")
    blocksum, count = bs.result()
    return hdd.make_title_sector(name, bank, blocksum, count, hdd.length_has_tpl(size))


# ---------------------------------------------------------------- HDD image
def hdd_banks(path):
    """Used entries of an HDD image's bank table: [{'bank', 'name', 'length', 'dual', 'has_tpl', 'fits'}]."""
    size = os.path.getsize(path)
    if size < hdd.TABLE_SIZE:
        raise Abort("too small for a Starlight HDD image")
    out = []
    for e in hdd.read_table(path):
        if not e.used:
            continue
        out.append({"bank": e.n, "name": e.name[4:] if e.name.startswith("SES:") else e.name, "length": e.length,
                    "dual": e.is_dl, "has_tpl": e.has_tpl, "fits": hdd.bank_offset(e.n) + e.length <= size,
                    "blank_count": e.units == 0, "blank_sum": e.blocksum == 0})
    if not out:
        raise Abort("no banks in the table at the start of this image (is it a Starlight HDD image?)")
    return out


def safe_name(s):
    s = re.sub(r"[^\w .-]+", "", s, flags=re.UNICODE).strip(" .")
    return s or "untitled"


def hdd_extract(path, bank, outdir, log=print, progress=None, cancelled=None):
    """Write BB Name.irvl (table entry) and BB Name.grvl (the bank as stored) from an HDD image."""
    e = hdd.read_table(path)[bank - 1]
    if not e.used:
        raise Abort("bank %d is empty" % bank)
    name = e.name[4:] if e.name.startswith("SES:") else e.name
    if e.units == 0:
        raise Abort("bank %d's block count is blank (0), so its length is unknown" % bank)
    off, length = hdd.bank_offset(bank), e.length
    if off + length > os.path.getsize(path):
        raise Abort("bank %d runs past the end of the image (image too short)" % bank)
    base = os.path.join(outdir, "%02d %s" % (bank, safe_name(name)))
    with open(base + ".irvl", "wb") as f:
        f.write(e.raw)
    done = 0
    with open(base + ".grvl", "wb") as f:
        for d in _copy_chunks(path, off, length):
            if cancelled and cancelled():
                raise Abort("cancelled")
            f.write(d); done += len(d)
            if progress:
                progress(done, length, "bank %d" % bank)
    log("[hdd] bank %d \"%s\": %s.irvl + .grvl (%.2f GB%s%s)" % (bank, name, os.path.basename(base), length / 1e9,
                                                             ", dual-layer" if e.is_dl else "", ", with TPLs" if e.has_tpl else ""))
    return base + ".grvl"


def write_to_board(board, bank, bank_path, title, log=print, progress=None, cancelled=None, blank=(False, False)):
    """Stream a prepared bank file to the board. Returns the finish status (0 = success)."""
    size = os.path.getsize(bank_path)
    if size % BLOCK:
        raise Abort("bank file is not a whole number of 128 KiB blocks")

    def blocks():
        with open(bank_path, "rb") as f:
            for _ in range(size // BLOCK):
                yield f.read(BLOCK)
    return write_blocks(board, bank, blocks(), size, lambda bs: title, log, progress, cancelled, blank)


def write_wrapped(board, bank, src, info, name, tpl1=None, tpl2=None, log=print, progress=None, cancelled=None,
                  blank=(False, False)):
    """Write an encrypted disc that lacks its header/tail, adding them on the fly (no temporary file)."""
    hdr = wrap_header(src, info, progress, cancelled, log)
    has_tpl = tpl1 is not None or tpl2 is not None
    size = wrapped_size(info, has_tpl)
    log("[write] streaming header + encrypted disc + tail%s (%.2f GB)" % (" + TPLs" if has_tpl else "", size / 1e9))
    return write_blocks(board, bank, reblock(wrapped_chunks(src, info, hdr, tpl1, tpl2)), size,
                        lambda bs: hdd.make_title_sector(name, bank, *bs.result(), has_tpl), log, progress, cancelled, blank,
                        save_title=irvl_path(src) if any(blank) else None)


def blank_checks(title, blank=(True, True)):
    """Title sector with the block sum (+0x4C) and/or block count (+0x50) zeroed: 0 = finish skips that check."""
    t = bytearray(title)
    if blank[0]:
        t[0x4C:0x50] = bytes(4)
    if blank[1]:
        t[0x50:0x54] = bytes(4)
    return bytes(t)


def write_blocks(board, bank, blocks, size, title_of, log=print, progress=None, cancelled=None, blank=(False, False),
                 save_title=None):
    """0x13, 0x0E arm, bulk blocks, 0x0D title (title_of(BlockSummer) after the data), 0x0F finish.
    blank = (sum, count): send the title with the block sum and/or block count zeroed, so finish skips that check.
    The drive keeps the zeros: menu 4.02 lists banks by the count, and the board picks single/dual-layer from it."""
    real_of = title_of
    if any(blank):
        title_of = lambda bs: blank_checks(real_of(bs), blank)
    probe = title_of(hdd.BlockSummer())
    if probe[4] == 0:
        raise Abort("the title has no name; the board rejects that (finish status 1)")
    r = board.ctrl_in(0x13, 0x87FB, 0xA207, 1)[0]
    log("[write] unlock 0x13 -> %d" % r)
    st = board.ctrl_in(0x0E, bank, 0, 1)[0]
    log("[write] arm bank %d (0x0E) -> %d: %s" % (bank, st, ARM.get(st, "unknown")))
    if st == 2:                                   # mounted (bank 1 is auto-mounted on slot 0 at power-on)
        log("[write] bank %d is mounted on the Wii: ejecting slot 0 (0x05) and retrying" % bank)
        board.ctrl_in(0x05, 0, 0, 1)
        st = board.ctrl_in(0x0E, bank, 0, 1)[0]
        log("[write] arm bank %d (0x0E) -> %d: %s" % (bank, st, ARM.get(st, "unknown")))
    if st != 0:
        raise Abort("arm failed: " + ARM.get(st, "status %d" % st))
    total, bs = size // BLOCK, hdd.BlockSummer()
    for n, blk in enumerate(blocks):
        if cancelled and cancelled():
            board.ctrl_in(0x32, 0, 0, 1)                # reset the write session
            raise Abort("cancelled after %d of %d blocks; the bank's title is now blank (it was zeroed on arm)" % (n, total))
        board.bulk_out(blk)
        bs.feed(blk)
        if progress:
            progress((n + 1) * BLOCK, size, "write")
    title = title_of(bs)
    if save_title:                                  # keep the real values, to restore later with Write title
        if os.path.exists(save_title):
            log("[write] %s exists; not overwritten" % save_title)
        else:
            with open(save_title, "wb") as f:
                f.write(real_of(bs))
            log("[write] real title sector saved to %s" % save_title)
    log("[write] sent %d blocks (block sum 0x%08X); title: block sum 0x%08X, count 0x%X%s" % (
        bs.count, bs.result()[0], *struct.unpack_from("<II", title, 0x4C),
        "  (blanked: %s)" % " and ".join(n for n, b in zip(("block sum", "block count"), blank) if b) if any(blank) else ""))
    board.ctrl_out(0x0D, 0, 0, bytes(title[:0x100]))
    st = board.ctrl_in(0x0F, 0, 0, 1)[0]
    log("[write] finish (0x0F) -> %d: %s" % (st, FINISH.get(st, "unknown")))
    return st


# ---------------------------------------------------------------- offline verify
def sum_region(path, off, length, progress=None, cancelled=None, label="block sum"):
    """(block sum, block count) of LENGTH bytes at OFF, as the board computes it."""
    bs, done = hdd.BlockSummer(), 0
    for d in _copy_chunks(path, off, length):
        if cancelled and cancelled():
            raise Abort("cancelled")
        bs.feed(d); done += len(d)
        if progress:
            progress(done, length, label)
    return bs.result()


def check_title(title, bsum, count, length, label):
    """Problems ([str]) comparing a title sector with the data's real sum/count/length."""
    tsum, tcount = struct.unpack_from("<II", title, 0x4C)
    bad = []
    if tcount == 0:
        bad.append("%s: block count is blank (0); real 0x%X" % (label, count))
    elif tcount != count:
        bad.append("%s: block count 0x%X, data has 0x%X" % (label, tcount, count))
    if tsum == 0:
        bad.append("%s: block sum is blank (0); real 0x%08X" % (label, bsum))
    elif tsum != bsum:
        bad.append("%s: block sum 0x%08X, data gives 0x%08X" % (label, tsum, bsum))
    if (title[0x57] == 0x08) != hdd.length_has_tpl(length):
        bad.append("%s: box-art flag (+0x57) says %s, length says %s" % (
            label, "TPLs" if title[0x57] == 0x08 else "none", "TPLs" if hdd.length_has_tpl(length) else "none"))
    if title[:4] != b"SES:":
        bad.append("%s: doesn't start with 'SES:'" % label)
    return bad


def verify_grvl(path, log=print, progress=None, cancelled=None):
    """Check a .grvl: whole 128 KiB blocks, decrypts to a Starlight bank, and matches its .irvl. Returns [problems]."""
    size = os.path.getsize(path)
    bad = []
    if size % BLOCK:
        bad.append("length 0x%X is not a whole number of 128 KiB blocks" % size)
    try:
        info = inspect(path)
        if info["kind"] != "bank":
            bad.append("not a complete bank (%s): build it into a .grvl first" % info["kind"])
    except Abort as e:
        bad.append(str(e))
    bsum, count = sum_region(path, 0, size, progress, cancelled)
    log("[verify] %s: %d blocks (0x%X), block sum 0x%08X" % (os.path.basename(path), count, count, bsum))
    ip = irvl_path(path)
    if os.path.exists(ip):
        bad += check_title(open(ip, "rb").read()[:hdd.ENTRY_SIZE], bsum, count, size, os.path.basename(ip))
    else:
        log("[verify] no %s next to it: only the data was checked" % os.path.basename(ip))
    return bad


def verify_hdd_bank(img, bank, log=print, progress=None, cancelled=None):
    """Check bank N of an HDD image against its table entry. Returns [problems]."""
    e = hdd.read_table(img)[bank - 1]
    if not e.used:
        return ["bank %d is empty" % bank]
    off = hdd.bank_offset(bank)
    if off + e.length > os.path.getsize(img):
        return ["bank %d runs past the end of the image" % bank]
    t = e.raw
    if struct.unpack_from("<I", t, 0x50)[0] == 0:
        return ["bank %d: block count is blank (0), so its length is unknown and the data can't be checked" % bank]
    length = e.length
    bsum, count = sum_region(img, off, length, progress, cancelled, "bank %d" % bank)
    head = hdd.decrypt(hdd.read_at(img, off + hdd.PRE_SIZE, 0x80))
    bad = check_title(t, bsum, count, length, "bank %d" % bank)
    if head[0x18:0x1C] != hdd.WII_MAGIC:
        bad.append("bank %d: the data doesn't decrypt to a Wii disc" % bank)
    log("[verify] bank %d \"%s\": %d blocks, block sum 0x%08X: %s" % (bank, e.name, count, bsum, "OK" if not bad else "%d problem(s)" % len(bad)))
    return bad


def ios_note(ios_list):
    """Short text about the IOS a disc needs, against the ones SES games used."""
    from .resign import SES_IOS
    if not ios_list:
        return ""
    bad = [i for i in ios_list if i not in SES_IOS]
    txt = "needs IOS" + "/".join(str(i) for i in ios_list)
    if bad:
        return txt + (" — no Starlight game we've seen uses IOS%s, so the units may not have it installed "
                      "(SES games use %s)" % ("/".join(map(str, bad)), ", ".join(map(str, SES_IOS))))
    return txt + " (also used by SES games)"
