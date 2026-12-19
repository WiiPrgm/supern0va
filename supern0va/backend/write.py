"""Write a game: build an encrypted bank from an ISO, then stream it to the board over USB.

Build (no board needed):
  encrypted disc, no header/tail  -> add the 0x8000 SDK header (data CRC from the decrypted disc) and the
                                     0x18000 zero tail (also written on the fly by Write, no temp file)
  debug-signed ISO (SES / RVT-H)  -> hdd.build_bank directly
  retail ISO                      -> rvthtool extract --recrypt=debug, strip update partition, build_bank
  prepared .bank file             -> used as-is (needs a title, or one is made from --name)
Write (board unlocked, state 6), traced in build A 0056:
  0x0E arm   IN 1, wValue = bank (< bank count). Zeroes the bank's title sector, sets the write LBA.
             replies: deferred 0 = armed, 1 = bank >= bank count, 2 = bank mounted (ejected and retried), 3 = locked/not ready
  bulk OUT 0x02, the encrypted bank in 128 KiB blocks (the FPGA sums a CRC-16 per block)
  0x0D       OUT 0x100: the first 256 bytes of the title sector (staging buffer 0xB758)
  0x0F finish IN 1: 0 = title written, 1 = name empty (staging byte 4 is 0), 2 = block-sum mismatch / error,
             3 = nothing armed, 4 = block-count mismatch
Standalone equivalents: retail2starlight.py, starlight.py build, starlight_usb/flows/write_bank.py.
NOT yet run on hardware.
"""
import os, shutil, struct
from . import hdd, retail

BLOCK = hdd.UNIT                      # 0x20000
ARM = {0: "armed", 1: "bank number >= bank count", 2: "bank is mounted on the Wii (eject it first)", 3: "board locked or not ready"}
FINISH = {0: "title written", 1: "title name empty", 2: "block sum mismatch or write error",
          3: "no write armed", 4: "block count mismatch"}


class Abort(Exception):
    pass


def inspect(path):
    """What kind of source this is: {'kind': 'bank'|'enc_disc'|'enc_nopad'|'iso_debug'|'iso_retail', 'dual', ...}.
    enc_disc : 3DES-encrypted disc with no 0x8000 SDK header and no 0x18000 tail (older workflows)
    enc_nopad: encrypted SDK header + disc, but no 0x18000 tail"""
    size = os.path.getsize(path)
    head = hdd.read_at(path, 0, 0x80)
    enc = _encrypted_kind(path, size)
    if enc:
        return enc
    if head[0x18:0x1C] != hdd.WII_MAGIC:
        if size % BLOCK == 0 and size >= hdd.BANK_NO_TPL - BLOCK:
            return {"kind": "bank", "dual": size > hdd.BANK_TPL, "id": None, "title": None, "size": size}
        raise Abort("not a Wii disc image or a Starlight bank (%d bytes = 0x%X; plain or 3DES-encrypted .iso/.img/.bank "
                    "only, convert WBFS/RVZ first)" % (size, size))
    v = hdd.DiscView(path)
    h, parts = v.header(), v.partitions()
    if not any(p["type"] == 0 for p in parts):
        raise Abort("no game partition on this disc")
    debug = all("CA00000002" in p["issuer"] for p in parts if p["type"] == 0)
    dual = size > hdd.DISC_SIZE or any(p["data_off"] + p["data_size"] > hdd.DISC_SIZE for p in parts)
    return {"kind": "iso_debug" if debug else "iso_retail", "dual": dual, "id": h["id"], "title": h["title"],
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
    return {"kind": kind, "dual": disc_len >= hdd.DL_DISC_SIZE, "size": size, "disc_at": disc_at, "pad": pad,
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


def find_rvthtool(extra=None):
    here = os.path.dirname(os.path.abspath(__file__))
    prog = os.path.abspath(os.path.join(here, "..", ".."))      # folder with run.py
    root = os.path.dirname(prog)
    for c in [extra] + [os.path.join(d, n) for d in (prog, root) for n in ("rvthtool", "rvthtool.exe")] + \
             [shutil.which("rvthtool")]:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise Abort("retail ISOs need rvthtool (GerbilSoft's RVT-H Tool) to re-sign them with the debug keys. "
                "Put the rvthtool binary next to the program (or on PATH), or use a debug-signed ISO.")


def load_art(path, kind):
    """TPL file as-is, or any image converted (kind 'box' 256x256, 'rating' 854x480)."""
    if not path:
        return None
    if path.lower().endswith(".tpl"):
        return open(path, "rb").read()
    return hdd.make_tpl_from_image(path, kind)


def build(src, out, name, bank, tpl1=None, tpl2=None, rvthtool=None, log=print, progress=None):
    """Make OUT (encrypted bank) and OUT.title.bin. Returns (info, title_sector)."""
    hdd.PROGRESS_CB = progress
    info = inspect(src)
    iso = src
    tmp = None
    if info["kind"] == "bank":
        raise Abort("source is already a bank file; use Write to board directly")
    if info["kind"] in ("enc_disc", "enc_nopad"):
        log("[build] encrypted disc without %s: adding them" %
            ("header and tail" if info["kind"] == "enc_disc" else "the tail"))
        hdr = wrap_header(src, info, progress, None, log)
        bs = hdd.BlockSummer()
        total = wrapped_size(info, tpl1 is not None or tpl2 is not None)
        done = 0
        with open(out, "wb") as f:
            for blk in reblock(wrapped_chunks(src, info, hdr, tpl1, tpl2)):
                f.write(blk); bs.feed(blk); done += len(blk)
                if progress:
                    progress(done, total, "build")
        blocksum, count = bs.result()
        title = hdd.make_title_sector(name, bank, blocksum, count, tpl1 is not None or tpl2 is not None)
        with open(out + ".title.bin", "wb") as f:
            f.write(title)
        log("[build] %s: %d blocks (0x%X), block sum 0x%08X" % (out, count, count, blocksum))
        return hdd.BankInfo(done, blocksum, count, None, hdd.decrypt(hdr)), title
    if info["kind"] == "iso_retail":
        rt = find_rvthtool(rvthtool)
        tmp = out + ".debug.iso"
        log("[build] retail disc: re-signing with the debug keys (%s extract --recrypt=debug)" % rt)
        import subprocess
        if os.path.exists(tmp):
            os.remove(tmp)
        r = subprocess.run([rt, "extract", "--recrypt=debug", src, tmp], capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(tmp):
            raise Abort("rvthtool failed (exit %d): %s" % (r.returncode, (r.stderr or r.stdout)[-400:]))
        full = hdd.DL_DISC_SIZE if info["dual"] else hdd.DISC_SIZE
        if os.path.getsize(tmp) < full:
            with open(tmp, "r+b") as f:
                f.truncate(full)
        kept, zeroed = retail.strip_update(tmp, info["parts"])
        log("[build] update partition removed (%d bytes zeroed)" % zeroed)
        iso = tmp
    log("[build] encrypting %s into a %s bank" % (os.path.basename(iso), "dual-layer" if info["dual"] else "single-layer"))
    try:
        bi = hdd.build_bank(out, iso, None, tpl1, tpl2, None, jobs=1, dual_layer=info["dual"])
    finally:
        hdd.PROGRESS_CB = None
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    title = hdd.make_title_sector(name, bank, bi.blocksum, bi.count, hdd.length_has_tpl(bi.length))
    with open(out + ".title.bin", "wb") as f:
        f.write(title)
    log("[build] %s: %d blocks (0x%X), block sum 0x%08X, data CRC 0x%04X" % (out, bi.count, bi.count, bi.blocksum, bi.data_crc))
    return bi, title


def title_for_bank_file(path, name, bank):
    """Title sector for an existing bank: PATH.title.bin if present (renamed/renumbered), else computed."""
    tpath = path + ".title.bin"
    if os.path.exists(tpath):
        t = bytearray(open(tpath, "rb").read()[:hdd.ENTRY_SIZE].ljust(hdd.ENTRY_SIZE, b"\0"))
        blocksum, count = struct.unpack_from("<II", t, 0x4C)
        return hdd.make_title_sector(name, bank, blocksum, count, t[0x57] == 0x08, bytes(t))
    blocksum, count = hdd.block_sum_file(path, jobs=1)
    return hdd.make_title_sector(name, bank, blocksum, count, hdd.length_has_tpl(os.path.getsize(path)))


def write_to_board(board, bank, bank_path, title, log=print, progress=None, cancelled=None):
    """Stream a prepared bank file to the board. Returns the finish status (0 = success)."""
    size = os.path.getsize(bank_path)
    if size % BLOCK:
        raise Abort("bank file is not a whole number of 128 KiB blocks")

    def blocks():
        with open(bank_path, "rb") as f:
            for _ in range(size // BLOCK):
                yield f.read(BLOCK)
    return write_blocks(board, bank, blocks(), size, lambda bs: title, log, progress, cancelled)


def write_wrapped(board, bank, src, info, name, tpl1=None, tpl2=None, log=print, progress=None, cancelled=None):
    """Write an encrypted disc that lacks its header/tail, adding them on the fly (no temporary file)."""
    hdr = wrap_header(src, info, progress, cancelled, log)
    has_tpl = tpl1 is not None or tpl2 is not None
    size = wrapped_size(info, has_tpl)
    log("[write] streaming header + encrypted disc + tail%s (%.2f GB)" % (" + TPLs" if has_tpl else "", size / 1e9))
    return write_blocks(board, bank, reblock(wrapped_chunks(src, info, hdr, tpl1, tpl2)), size,
                        lambda bs: hdd.make_title_sector(name, bank, *bs.result(), has_tpl), log, progress, cancelled)


def write_blocks(board, bank, blocks, size, title_of, log=print, progress=None, cancelled=None):
    """0x13, 0x0E arm, bulk blocks, 0x0D title (title_of(BlockSummer) after the data), 0x0F finish."""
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
    log("[write] sent %d blocks; title: block sum 0x%08X, count 0x%X" % (bs.count, *struct.unpack_from("<II", title, 0x4C)))
    board.ctrl_out(0x0D, 0, 0, bytes(title[:0x100]))
    st = board.ctrl_in(0x0F, 0, 0, 1)[0]
    log("[write] finish (0x0F) -> %d: %s" % (st, FINISH.get(st, "unknown")))
    return st
