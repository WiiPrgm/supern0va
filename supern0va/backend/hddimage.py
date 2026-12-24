"""HDD image mode: open a Starlight HDD image file (or an unlocked drive), inspect and edit its banks offline.

Layout (backend/hdd.py docstring): bank table of 0x200-byte title sectors at sector N (N >= 1), bank N at
0x100000 + N * 0x118C30000, banks stored encrypted (3DES-EDE-ECB, byte-swapped). Everything here works on the
file/device directly; the board is not involved. Writes need writable=True, and every change of the table is
preceded by a backup of the whole table (0x8000 bytes). Tested on synthetic images; NOT run on a real drive.
"""
import os
import stat
import struct
import time

from . import hdd as H

CHUNK = 8 << 20


class HddError(Exception):
    pass


def _call(fn, *a, **k):
    """hdd.py reports errors with SystemExit (it's also a CLI): turn those into HddError."""
    try:
        return fn(*a, **k)
    except SystemExit as e:
        raise HddError(str(e))


def device_size(path):
    with open(path, "rb") as f:
        f.seek(0, 2)
        return f.tell()


def list_drives():
    """Linux: whole disks under /sys/block (sdX), with size and model. Not partitions."""
    out = []
    base = "/sys/block"
    if not os.path.isdir(base):
        return out
    for n in sorted(os.listdir(base)):
        if not n.startswith("sd"):
            continue
        try:
            sectors = int(open(os.path.join(base, n, "size")).read())
        except (OSError, ValueError):
            continue
        model = ""
        for f in ("device/model", "device/vendor"):
            try:
                model = (open(os.path.join(base, n, f)).read().strip() + " " + model).strip()
            except OSError:
                pass
        removable = open(os.path.join(base, n, "removable")).read().strip() == "1" if os.path.exists(
            os.path.join(base, n, "removable")) else False
        out.append({"path": "/dev/" + n, "size": sectors * 512, "model": model, "removable": removable})
    return out


class HddImage:
    def __init__(self, path, writable=False, backup_dir=None):
        self.path, self.writable = path, writable
        st = os.stat(path)
        self.is_device = stat.S_ISBLK(st.st_mode)
        try:
            self.size = device_size(path)
            table = H.read_at(path, 0, H.TABLE_SIZE)
        except OSError as e:
            raise HddError("can't read %s (%s). A Starlight drive is ATA-password locked until it's unlocked; "
                           "an image file needs read permission." % (path, e))
        if self.size < H.TABLE_SIZE:
            raise HddError("%s is too small for a Starlight drive (no bank table)" % path)
        ents = [H.Entry(i, table[i * H.ENTRY_SIZE:(i + 1) * H.ENTRY_SIZE]) for i in range(1, H.MAX_ENTRIES + 1)]
        used = [e for e in ents if e.used]
        blank = not any(table[H.ENTRY_SIZE:])
        junk = [e.n for e in ents if not e.used and any(e.raw)]
        if not used and not blank:
            raise HddError("%s doesn't look like a Starlight drive: no 'SES:' title sectors and the table area isn't "
                           "blank (a locked drive or a different disk?)" % path)
        self.junk_slots = junk
        if writable:
            try:
                open(path, "r+b").close()
            except OSError as e:
                raise HddError("can't open %s for writing: %s" % (path, e))
        self.backup_dir = backup_dir

    # ------------------------------------------------------------ reading
    def entries(self):
        return H.read_table(self.path)

    def entry(self, n):
        if not 1 <= n <= H.MAX_ENTRIES:
            raise HddError("bank number must be 1-%d" % H.MAX_ENTRIES)
        return self.entries()[n - 1]

    def slots_that_fit(self):
        """Highest slot whose full-size bank (with TPLs) fits in the image/drive."""
        n = 0
        while n + 1 <= H.MAX_ENTRIES and H.bank_offset(n + 1) + H.BANK_TPL <= self.size:
            n += 1
        return n

    def notes(self, e, ents=None):
        out = []
        if not e.used:
            prev = (ents or self.entries())[e.n - 2] if e.n > 1 else None
            if prev is not None and prev.used and prev.is_dl:
                return ["second layer of slot %d" % prev.n]
            return ["junk in an unused title sector"] if any(e.raw) else []
        if H.bank_offset(e.n) + e.length > self.size:
            out.append("BEYOND END OF %s" % ("DRIVE" if self.is_device else "IMAGE"))
        if e.n == 1:
            out.append("menu")
        if e.has_tpl:
            out.append("box art")
        if e.is_dl:
            out.append("dual-layer (uses slot %d)" % (e.n + 1))
        if e.legacy_dl_tpl:
            out.append("old dual-layer art layout")
        if any(e.token):
            out.append("token-protected")
        if not e.blocksum:
            out.append("block sum blank")
        if not e.units:
            out.append("block count blank")
        elif e.length < H.BANK_NO_TPL and e.n != 1:
            out.append("short (%d MiB)" % (e.length >> 20))
        return out

    def info(self, n):
        e = self.entry(n)
        if not e.used:
            raise HddError("bank %d is empty" % n)
        B = H.bank_offset(n)
        r = {"bank": n, "name": e.name, "offset": B, "length": e.length, "units": e.units, "blocksum": e.blocksum,
             "flags": e.flags, "bank_byte": e.slot, "token": e.token.hex() if any(e.token) else None,
             "notes": self.notes(e)}
        try:
            r["sdk"] = H.parse_sdk_header(H.decrypt(H.read_at(self.path, B, H.PRE_SIZE)))
        except Exception as ex:
            r["sdk_error"] = str(ex)
        try:
            v = H.DiscView(self.path, B + H.PRE_SIZE, encrypted=True)
            r["disc"] = v.header()
            try:
                r["partitions"] = v.partitions() if r["disc"]["magic_ok"] else []
            except Exception as ex:
                r["partitions_error"] = str(ex)
        except Exception as ex:
            r["disc_error"] = str(ex)
        if e.has_tpl:
            r["tpl"] = {}
            for nm, o in (("box", e.tpl_off), ("rating", e.tpl_off + H.TPL1_SIZE)):
                r["tpl"][nm] = H.decrypt(H.read_at(self.path, B + o, 8))[:4] == H.TPL_MAGIC
        return r

    def verify(self, n, jobs=None):
        """Block sum and count of the bank's data vs the table: (ok, computed sum, computed count, entry)."""
        e = self.entry(n)
        if not e.used or not e.units:
            raise HddError("bank %d is empty or has no block count" % n)
        if H.bank_offset(n) + e.length > self.size:
            raise HddError("bank %d runs past the end of the image" % n)
        total, count = _call(H.block_sum_file, self.path, H.bank_offset(n), e.length, jobs)
        return (total == e.blocksum or not e.blocksum) and count == e.units, total, count, e

    def extract(self, n, out_prefix, progress=None, cancelled=None):
        """.irvl (the 0x200-byte title sector) + .grvl (the bank exactly as stored, art included)."""
        e = self.entry(n)
        if not e.used or not e.units:
            raise HddError("bank %d is empty or has no block count" % n)
        with open(out_prefix + ".irvl", "wb") as f:
            f.write(e.raw)
        self._copy(H.bank_offset(n), e.length, out_prefix + ".grvl", progress, cancelled)
        return out_prefix + ".irvl", out_prefix + ".grvl"

    def _copy(self, off, length, dest, progress, cancelled):
        with open(self.path, "rb") as src, open(dest, "wb") as out:
            src.seek(off)
            done = 0
            while done < length:
                if cancelled and cancelled():
                    raise HddError("cancelled")
                d = src.read(min(CHUNK, length - done))
                if not d:
                    d = bytes(min(CHUNK, length - done))     # sparse image shorter than the table says
                out.write(d)
                done += len(d)
                if progress:
                    progress(done, length)

    def export_art(self, n, out_dir):
        """Box art and rating screen as .tpl (+ .png when numpy and Pillow are installed)."""
        e = self.entry(n)
        if not e.used or not e.has_tpl:
            raise HddError("bank %d has no box art" % n)
        B = H.bank_offset(n)
        os.makedirs(out_dir, exist_ok=True)
        made = []
        for nm, o, size in (("box", e.tpl_off, H.TPL1_SIZE), ("rating", e.tpl_off + H.TPL1_SIZE, H.TPL2_SIZE)):
            d = H.decrypt(H.read_at(self.path, B + o, size))
            if d[:4] != H.TPL_MAGIC:
                continue
            w, h, fmt, doff, mips = H.parse_tpl(d)
            end = doff + sum(((max(w >> i, 1) + 3) & ~3) * ((max(h >> i, 1) + 3) & ~3) * 4 for i in range(mips))
            p = os.path.join(out_dir, "bank%02d_%s" % (n, nm))
            with open(p + ".tpl", "wb") as f:
                f.write(d[:end])
            made.append(p + ".tpl")
            try:
                from PIL import Image
                Image.fromarray(H.rgba8_decode(d[doff:], w, h), "RGBA").save(p + ".png")
                made.append(p + ".png")
            except Exception:
                pass
        return made

    # ------------------------------------------------------------ writing
    def _need_write(self):
        if not self.writable:
            raise HddError("opened read-only: tick 'Allow changes' first")

    def backup_table(self):
        """Copy the whole 0x8000-byte table next to the image (drives: the backup folder). Returns the path."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if self.is_device or not os.access(os.path.dirname(os.path.abspath(self.path)) or ".", os.W_OK):
            d = self.backup_dir or os.path.join(os.path.expanduser("~"), "supern0va-table-backups")
            os.makedirs(d, exist_ok=True)
            dest = os.path.join(d, "%s-table-%s.bin" % (os.path.basename(self.path), stamp))
        else:
            dest = os.path.abspath(self.path) + ".table-%s.bin" % stamp
        base, k = dest[:-4], 1
        while os.path.exists(dest):
            dest, k = "%s-%d.bin" % (base, k), k + 1
        with open(dest, "wb") as f:
            f.write(H.read_at(self.path, 0, H.TABLE_SIZE))
        return dest

    def _write_entries(self, changes, backup=True):
        """changes: {slot: 0x200 bytes}. Backs up the table first; returns the backup path."""
        self._need_write()
        bak = self.backup_table() if backup else None
        with open(self.path, "r+b") as f:
            for n, raw in sorted(changes.items()):
                assert len(raw) == H.ENTRY_SIZE and 1 <= n <= H.MAX_ENTRIES
                f.seek(n * H.ENTRY_SIZE)
                f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        return bak

    def delete(self, n):
        e = self.entry(n)
        if not e.used and not any(e.raw):
            raise HddError("bank %d is already empty" % n)
        return self._write_entries({n: bytes(H.ENTRY_SIZE)})

    def rename(self, n, name):
        e = self.entry(n)
        if not e.used:
            raise HddError("bank %d is empty" % n)
        name = name.strip()
        if not name:
            raise HddError("empty name")
        full = name if name.startswith("SES:") else "SES:" + name
        nb = full.encode("ascii", "replace")
        if len(nb) > 0x43:
            raise HddError("name too long: %d bytes including 'SES:' (max 67)" % len(nb))
        t = bytearray(e.raw)
        t[0:0x44] = nb + bytes(0x44 - len(nb))
        return self._write_entries({n: bytes(t)})

    def clear_token(self, n):
        e = self.entry(n)
        if not e.used or not any(e.token):
            raise HddError("bank %d has no start token" % n)
        t = bytearray(e.raw)
        t[0x44:0x4C] = bytes(8)
        return self._write_entries({n: bytes(t)})

    def set_checks(self, n, blocksum=None, count=None):
        e = self.entry(n)
        if not e.used:
            raise HddError("bank %d is empty" % n)
        t = bytearray(e.raw)
        if blocksum is not None:
            struct.pack_into("<I", t, 0x4C, blocksum & 0xFFFFFFFF)
        if count is not None:
            struct.pack_into("<I", t, 0x50, count)
        return self._write_entries({n: bytes(t)})

    def checks_from_irvl(self, n, irvl):
        """Put the block sum, block count and art flag back from the bank's .irvl."""
        src = open(irvl, "rb").read()
        if len(src) < H.ENTRY_SIZE or src[:4] != b"SES:":
            raise HddError("%s isn't a title sector (.irvl)" % irvl)
        bs, cnt = struct.unpack_from("<II", src, 0x4C)
        e = self.entry(n)
        if not e.used:
            raise HddError("bank %d is empty" % n)
        t = bytearray(e.raw)
        struct.pack_into("<II", t, 0x4C, bs, cnt)
        t[0x57] = src[0x57]
        return self._write_entries({n: bytes(t)}), bs, cnt

    def recompute_blocksum(self, n, jobs=None):
        e = self.entry(n)
        if not e.used or not e.units:
            raise HddError("bank %d has no block count; restore it from the .irvl first" % n)
        total, count = _call(H.block_sum_file, self.path, H.bank_offset(n), e.length, jobs)
        return self.set_checks(n, blocksum=total), total

    def plan_write(self, n, grvl, irvl=None, force=False):
        """Checks for write_bank; returns a dict describing what will happen (raises HddError)."""
        if not 1 <= n <= H.MAX_ENTRIES:
            raise HddError("bank number must be 1-%d" % H.MAX_ENTRIES)
        size = os.path.getsize(grvl)
        if size % H.UNIT or not size:
            raise HddError("a .grvl is a whole number of 0x20000-byte blocks; %s is %#x bytes" % (grvl, size))
        if size > 2 * H.BANK_STRIDE:
            raise HddError(".grvl is larger than two bank slots")
        dual = size > H.BANK_STRIDE
        ents = self.entries()
        cur = ents[n - 1]
        if dual and n + 1 > H.MAX_ENTRIES:
            raise HddError("no slot after %d for the second layer" % n)
        busy = [x for x in ([cur] + ([ents[n]] if dual else [])) if x.used]
        if busy and not force:
            raise HddError("%s %s %s. Tick 'Overwrite' to replace %s." % (
                " and ".join("slot %d" % x.n for x in busy), "holds" if len(busy) == 1 else "hold",
                " and ".join('"%s"' % x.name for x in busy), "it" if len(busy) == 1 else "them"))
        if n > 1 and ents[n - 2].used and ents[n - 2].is_dl:
            raise HddError("slot %d is the second layer of the dual-layer bank in slot %d" % (n, n - 1))
        end = H.bank_offset(n) + size
        if self.is_device and end > self.size:
            raise HddError("the drive is too small: slot %d needs %#x bytes, the drive has %#x" % (n, end, self.size))
        t = None
        if irvl:
            t = open(irvl, "rb").read()[:H.ENTRY_SIZE]
            if len(t) < H.ENTRY_SIZE or t[:4] != b"SES:":
                raise HddError("%s isn't a title sector (.irvl)" % irvl)
            cnt = struct.unpack_from("<I", t, 0x50)[0]
            if cnt and cnt * H.UNIT != size:
                raise HddError("the .irvl says %#x blocks, the .grvl has %#x" % (cnt, size // H.UNIT))
        return {"bank": n, "size": size, "dual": dual, "grows": not self.is_device and end > self.size,
                "end": end, "overwrites": [(x.n, x.name) for x in busy], "irvl": t}

    def write_bank(self, n, grvl, irvl=None, name=None, force=False, progress=None, cancelled=None):
        """Write a .grvl into slot n (and n+1 if dual-layer), then its title sector. The title sectors are cleared
        first, so a cancelled write leaves an empty slot, never a title over half-written data. The block sum is
        computed while copying; with an .irvl it must match the .irvl's, otherwise no title is written."""
        self._need_write()
        p = self.plan_write(n, grvl, irvl, force)
        if p["irvl"] is None and not name:
            raise HddError("give a name (or the bank's .irvl)")
        clear = {n: bytes(H.ENTRY_SIZE)}
        if p["dual"]:
            clear[n + 1] = bytes(H.ENTRY_SIZE)
        bak = self._write_entries(clear)
        summer = H.BlockSummer()
        size = p["size"]
        with open(grvl, "rb") as src, open(self.path, "r+b") as out:
            out.seek(H.bank_offset(n))
            done = 0
            while done < size:
                if cancelled and cancelled():
                    raise HddError("cancelled after %#x of %#x bytes; slot %d is left empty (its title was cleared)" % (
                        done, size, n))
                d = src.read(min(CHUNK, size - done))
                if not d:
                    raise HddError("%s ended early" % grvl)
                out.write(d)
                summer.feed(d)
                done += len(d)
                if progress:
                    progress(done, size)
            out.flush()
            os.fsync(out.fileno())
        total, count = summer.result()
        if p["irvl"] is not None:
            t = bytearray(p["irvl"])
            want = struct.unpack_from("<I", t, 0x4C)[0]
            if want and want != total:
                raise HddError("the data's block sum %#010x isn't the .irvl's %#010x: the .grvl doesn't belong to this "
                               ".irvl. Slot %d is left empty." % (total, want, n))
            t[0x60] = n & 0xFF
        else:
            tmpl = next((x.raw for x in self.entries() if x.used and x.n != 1), None)
            t = bytearray(_call(H.make_title_sector, name, n, total, count, H.length_has_tpl(size), tmpl))
        self._write_entries({n: bytes(t)}, backup=False)      # backed up before the title was cleared
        return {"bank": n, "blocksum": total, "count": count, "backup": bak, "dual": p["dual"],
                "name": bytes(t[:0x44]).split(b"\0")[0].decode("ascii", "replace")}

    def replace_art(self, n, box=None, rating=None):
        """Add or replace the TPLs (image file or .tpl) of a bank already on the drive; fixes block sum/count."""
        self._need_write()
        if not box and not rating:
            raise HddError("choose a box art and/or rating image")
        bak = self.backup_table()
        import argparse
        a = argparse.Namespace(hdd=self.path, bank=n, tpl1=box, tpl2=rating, yes=True, fit=None, background="white")
        _call(H.cmd_tpl_write, a)
        return bak
