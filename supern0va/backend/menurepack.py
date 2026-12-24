#!/usr/bin/env python3
"""
menurepack.py (copy for supern0va; standalone original in starlight_tools) - edit the files of a Starlight menu disc (bank 1) and keep it a
valid, debug-signed Wii image: replace config.txt, add or replace BOX_/ESRB_/
SPLASH_ TPLs or any other file, remove files.

Works on any single game-partition Wii image whose TMD is signed by the debug
Root-CA00000002-CP00000007 (all SES menu discs: 1.01 Hotel/LPM, 1.02, 2.00,
3.00, Foxwoods 1.01).

What `build` does
  * Rebuilds the FST from the edited file tree (new files are inserted in
    case-insensitive order among their siblings, as Nintendo's mastering does).
  * A replaced file stays where it is if it fits in its old extent (up to the
    next used byte); otherwise it, and every new file, is appended after the
    last used byte, 32 KiB aligned. The FST stays in place if it fits,
    otherwise it is moved to the end and boot.bin 0x424/0x428/0x42C
    (offset, size, max size; all >>2) are patched.
  * If the data outgrows the partition, the partition is grown: new clusters
    are zero-filled, the partition header's data size (0x2BC) and the TMD
    content size are raised. (The game partition is the last thing on SES
    menu discs; growth overwrites mastering filler only.)
  * Re-hashes every touched 2 MiB group (H0/H1/H2; clusters missing from a
    partial last group are hashed as zero-filled clusters, which is what the
    mastered discs do), updates H3, the TMD content hash, and re-signs the TMD
    with the debug CP00000007 key (drivemode102.py's signer).

Commands
  ls ISO                                   list the partition's files
  extract ISO DISCPATH OUT                 copy one file out ("config.txt", "files/BOX_x.tpl", "sys/main.dol")
  extract-all ISO OUTDIR                   (same as wiifs.py)
  copy SRC OUT [--seconds N]               resumable plain copy (continues from OUT's current size);
                                           for environments with a per-command time limit
  build SRC OUT [--in-place] [--config FILE] [--put DISCPATH=FILE ...]
                [--replace DISCPATH=FILE ...] [--add DISCPATH=FILE ...] [--remove DISCPATH ...]
                [--allow-grow/--no-grow] [--dry-run]
      --put adds or replaces; --replace requires the file to exist; --add requires it not to.
      --in-place patches OUT as it is (SRC is ignored; pass the same path).
      Without --in-place, SRC is copied to OUT first (whole image).
  mkconfig VERSION OUT --games LIST [--splash NAME ...] [--title COMMENT] [--base OLDCONFIG]
      VERSION: 1.01 (names, by position; WADxxxx_ entries allowed), 2.00 (names, by
      position; no WAD), 3.00 (numbered "N Name" lines; WAD allowed).
      LIST: one game per line: NAME [BANK] ['dl']   ('#' comments). BANK only for 3.00
      (default: next free bank, starting at 2; a 'dl' game also reserves bank+1).
      --base keeps the old file's [SPLASHSCREENS] section and trailing comment block.
  check ISO [--version V]                  parse the disc's config.txt and report missing BOX_/ESRB_/SPLASH_ files

Needs cryptography (AES via _aes.py; the standalone menurepack.py uses pycryptodome).
"""
import argparse, hashlib, os, shutil, struct, sys, time

from . import wiidisc as dm                   # WiiPartitionWriter, rsa_sign_sha1, rsa_verify_sha1, common_key

CL, CD = 0x8000, 0x7C00                         # cluster, data bytes per cluster
GROUP = 64
ALIGN = 0x8000


# ----------------------------------------------------------------------------- writer
class Writer(dm.WiiPartitionWriter):
    """drivemode102's writer, plus: correct hashing of partial last groups,
    zero-filled growth clusters, partition growth, TMD content size."""

    def __init__(self, f, key):
        super().__init__(f, key)
        self.orig_nclusters = self.nclusters
        self.f.seek(self.po + self.tmd_off)
        tmd = self.f.read(self.tmd_size)
        self.content_size = struct.unpack(">Q", tmd[0x1E4 + 8:0x1E4 + 16])[0]

    def read_cluster(self, c):
        if c >= self.orig_nclusters:            # new cluster: zero data
            return bytearray(0x400), bytearray(CD)
        return super().read_cluster(c)

    def rewrite_group(self, g, patch):
        first = g * GROUP
        cl = list(range(first, min(first + GROUP, self.nclusters)))
        hbs, datas = [], []
        for c in cl:
            hb, d = self.read_cluster(c)
            patch(c, d)
            hbs.append(hb)
            datas.append(bytes(d))
        zero_h0 = b"".join(hashlib.sha1(bytes(0x400)).digest() for _ in range(31))
        h0 = [b"".join(hashlib.sha1(d[i:i + 0x400]).digest() for i in range(0, CD, 0x400)) for d in datas]
        h0_full = h0 + [zero_h0] * (GROUP - len(h0))        # absent clusters = zero-filled clusters
        h1 = [b"".join(hashlib.sha1(h0_full[j]).digest() for j in range(sg, sg + 8)) for sg in range(0, GROUP, 8)]
        h2 = b"".join(hashlib.sha1(t).digest() for t in h1)
        from ._aes import AES
        for i, c in enumerate(cl):
            hb = bytearray(hbs[i])
            hb[0x000:0x26C] = h0[i]
            hb[0x26C:0x280] = bytes(0x14)
            hb[0x280:0x320] = h1[i // 8]
            hb[0x320:0x340] = bytes(0x20)
            hb[0x340:0x3E0] = h2
            hb[0x3E0:0x400] = bytes(0x20)
            ehb = AES.new(self.tkey, AES.MODE_CBC, bytes(16)).encrypt(bytes(hb))
            edata = AES.new(self.tkey, AES.MODE_CBC, ehb[0x3D0:0x3E0]).encrypt(datas[i])
            self.f.seek(self._raw(c))
            self.f.write(ehb + edata)
        return hashlib.sha1(h2).digest()

    def apply(self, ranges, used_end):
        """ranges: [(plain_offset, bytes)]; used_end: last used plain byte after the edit."""
        need = -(-used_end // CD)
        grow = need > self.nclusters
        old_n = self.nclusters
        if grow:
            self.nclusters = need
        byc = {}
        for off, data in ranges:
            pos = 0
            while pos < len(data):
                c, o = divmod(off + pos, CD)
                k = min(len(data) - pos, CD - o)
                byc.setdefault(c, []).append((o, data[pos:pos + k]))
                pos += k
        groups = {c // GROUP for c in byc}
        if grow:                                 # every group the old/new tail touches
            groups |= set(range((old_n - 1) // GROUP, (self.nclusters - 1) // GROUP + 1))
        groups = sorted(groups)

        def patch(c, d):
            for o, b in byc.get(c, ()):
                d[o:o + len(b)] = b
        self.f.seek(self.po + self.h3_off)
        h3 = bytearray(self.f.read(0x18000))
        if groups and groups[-1] * 20 + 20 > len(h3):
            sys.exit("partition would exceed the H3 table")
        for g in groups:
            h3[g * 20:g * 20 + 20] = self.rewrite_group(g, patch)
        self.f.seek(self.po + self.h3_off)
        self.f.write(h3)
        if grow:                                 # partition header data size
            self.f.seek(self.po + 0x2BC)
            self.f.write(struct.pack(">I", self.nclusters * CL >> 2))
            self.data_size = self.nclusters * CL
        self.f.seek(self.po + self.tmd_off)
        tmd = bytearray(self.f.read(self.tmd_size))
        issuer = tmd[0x140:0x180].split(b"\0")[0]
        if issuer != b"Root-CA00000002-CP00000007":
            sys.exit("TMD issuer is %r, expected the debug CP00000007" % issuer)
        csize = max(self.content_size, -(-used_end // ALIGN) * ALIGN)
        tmd[0x1E4 + 8:0x1E4 + 16] = struct.pack(">Q", csize)
        tmd[0x1E4 + 0x10:0x1E4 + 0x24] = hashlib.sha1(bytes(h3)).digest()
        tmd[4:0x104] = dm.rsa_sign_sha1(bytes(tmd[0x140:]))
        self.f.seek(self.po + self.tmd_off)
        self.f.write(tmd)
        return groups, old_n, self.nclusters, csize


# ----------------------------------------------------------------------------- FST
class Node:
    __slots__ = ("name", "is_dir", "children", "offset", "size", "data")

    def __init__(self, name, is_dir, offset=0, size=0):
        self.name, self.is_dir, self.children = name, is_dir, []
        self.offset, self.size, self.data = offset, size, None


def fst_parse(fst):
    n = struct.unpack(">I", fst[8:12])[0]
    strtab = n * 12

    def name(o):
        e = fst.index(b"\0", strtab + o)
        return fst[strtab + o:e].decode("shift_jis")
    root = Node("", True)
    stack = [(root, n)]
    for i in range(1, n):
        while i >= stack[-1][1]:
            stack.pop()
        w0, w1, w2 = struct.unpack(">III", fst[i * 12:i * 12 + 12])
        if w0 >> 24:
            d = Node(name(w0 & 0xFFFFFF), True)
            stack[-1][0].children.append(d)
            stack.append((d, w2))
        else:
            stack[-1][0].children.append(Node(name(w0 & 0xFFFFFF), False, w1 * 4, w2))
    return root


def fst_build(root):
    ents, names = [], bytearray()
    ents.append(None)

    def add(node, parent_idx):
        for ch in node.children:
            nmo = len(names)
            names.extend(ch.name.encode("shift_jis") + b"\0")
            idx = len(ents)
            if ch.is_dir:
                ents.append([1 << 24 | nmo, parent_idx, 0])
                add(ch, idx)
                ents[idx][2] = len(ents)
            else:
                ents.append([nmo, ch.offset >> 2, ch.size])
    add(root, 0)
    ents[0] = [1 << 24, 0, len(ents)]
    out = b"".join(struct.pack(">III", *e) for e in ents) + bytes(names)
    return out + bytes(-len(out) % 4)


def walk(node, path=""):
    for ch in node.children:
        p = (path + "/" + ch.name) if path else ch.name
        yield p, ch
        if ch.is_dir:
            yield from walk(ch, p)


def find(root, path, create_dirs=False):
    parts = [x for x in path.replace("\\", "/").split("/") if x]
    if parts and parts[0] == "files":
        parts = parts[1:]
    node = root
    for i, p in enumerate(parts):
        nxt = [c for c in node.children if c.name.lower() == p.lower()]
        last = i == len(parts) - 1
        if nxt:
            node_parent, node = node, nxt[0]
            if last:
                return node_parent, node, p
        else:
            if last:
                return node, None, p
            if not create_dirs:
                sys.exit("no such directory on disc: %s" % "/".join(parts[:i + 1]))
            d = Node(p, True)
            insert_sorted(node, d)
            node = d
    return None, root, ""


def insert_sorted(parent, node):
    k = node.name.lower()
    for i, c in enumerate(parent.children):
        if c.name.lower() > k:
            parent.children.insert(i, node)
            return
    parent.children.append(node)


# ----------------------------------------------------------------------------- disc access
class Disc:
    def __init__(self, path, mode="rb"):
        self.path = path
        self.f = open(path, mode)
        self.w = Writer(self.f, dm.common_key())
        self.boot = bytearray(self.w.read(0, 0x440))
        if self.boot[0x18:0x1C] != b"\x5d\x1c\x9e\xa3":
            sys.exit("%s: partition did not decrypt to a Wii boot.bin" % path)
        self.dol_off, self.fst_off, self.fst_size, self.fst_max = [
            struct.unpack(">I", self.boot[o:o + 4])[0] * 4 for o in (0x420, 0x424, 0x428, 0x42C)]
        self.fst = self.w.read(self.fst_off, self.fst_size)
        self.root = fst_parse(self.fst)

    def read(self, off, n):
        from . import wiifs                              # cached reader for bulk data
        if not hasattr(self, "_p"):
            self._p = wiifs.Partition(wiifs.open_disc(self.path), dm.PART_OFF, dm.common_key())
        return self._p.read(off, n)

    def system_extents(self):
        apl = self.w.read(0x2440, 0x20)
        apl_size = 0x20 + struct.unpack(">I", apl[0x14:0x18])[0] + struct.unpack(">I", apl[0x18:0x1C])[0]
        dolh = self.w.read(self.dol_off, 0x100)
        from . import wiifs
        return [(0, 0x2440, "boot.bin+bi2.bin"), (0x2440, 0x2440 + apl_size, "apploader"),
                (self.dol_off, self.dol_off + wiifs.dol_size(dolh), "main.dol")]

    def read_path(self, path):
        p = path.replace("\\", "/")
        if p.startswith("sys/"):
            nm = p[4:]
            if nm == "boot.bin":
                return bytes(self.boot)
            if nm == "fst.bin":
                return self.fst
            for a, b, n in self.system_extents():
                if n == nm or (nm == "bi2.bin" and n.startswith("boot")):
                    return self.read(a, b - a) if nm != "bi2.bin" else self.read(0x440, 0x2000)
            sys.exit("unknown system file " + nm)
        _, node, _ = find(self.root, p)
        if node is None or node.is_dir:
            sys.exit("not a file on disc: " + path)
        return self.read(node.offset, node.size)


# ----------------------------------------------------------------------------- build
def parse_assign(s):
    if "=" not in s:
        sys.exit("expected DISCPATH=LOCALFILE, got %r" % s)
    a, b = s.split("=", 1)
    return a.strip(), b.strip()


def plan(disc, puts, removes):
    """Edit disc.root in place. Returns (ranges, used_end, report)."""
    report = []
    # file data already on the disc, by node
    changed = []
    for path, local, mode in puts:
        data = open(local, "rb").read()
        parent, node, leaf = find(disc.root, path, create_dirs=True)
        if node is None:
            if mode == "replace":
                sys.exit("--replace: %s is not on the disc" % path)
            node = Node(leaf, False)
            insert_sorted(parent, node)
            report.append("add      %-44s %8d bytes" % (path, len(data)))
        else:
            if node.is_dir:
                sys.exit("%s is a directory" % path)
            if mode == "add":
                sys.exit("--add: %s already exists (use --replace or --put)" % path)
            report.append("replace  %-44s %8d -> %d bytes" % (path, node.size, len(data)))
        node.data = data
        changed.append(node)
    for path in removes:
        parent, node, _ = find(disc.root, path)
        if node is None:
            sys.exit("--remove: %s is not on the disc" % path)
        parent.children.remove(node)
        report.append("remove   %s" % path)

    # occupied extents of everything that is not being rewritten
    others = list(disc.system_extents())
    for p, n in walk(disc.root):
        if not n.is_dir and n.data is None and n.size:
            others.append((n.offset, n.offset + n.size, p))
    others.append((disc.fst_off, disc.fst_off + disc.fst_size, "fst.bin(old)"))

    def free(start, length, ext):
        return all(not (x < start + length and y > start) for x, y, _ in ext)

    ranges, moved = [], []
    for n in sorted(changed, key=lambda n: n.offset):          # 1) keep in place where it fits
        if n.size and n.offset >= 0x2440 and free(n.offset, len(n.data), others):
            others.append((n.offset, n.offset + len(n.data), "edit"))
        else:
            moved.append(n)
    tail = -(-max(y for _, y, _ in others) // ALIGN) * ALIGN
    for n in moved:                                              # 2) append the rest
        n.offset = tail
        tail = -(-(tail + len(n.data)) // ALIGN) * ALIGN
        others.append((n.offset, n.offset + len(n.data), "new"))
    for n in changed:
        n.size = len(n.data)
        ranges.append((n.offset, n.data))
        if n in moved:
            report.append("  placed %-42s at 0x%X (appended)" % (n.name, n.offset))

    new_fst = fst_build(disc.root)
    rest = [e for e in others if e[2] != "fst.bin(old)"]
    fst_off = disc.fst_off
    if free(fst_off, len(new_fst), rest):
        report.append("FST stays at 0x%X (0x%X -> 0x%X bytes)" % (fst_off, disc.fst_size, len(new_fst)))
    else:
        fst_off = tail
        tail = -(-(tail + len(new_fst)) // ALIGN) * ALIGN
        report.append("FST moved 0x%X -> 0x%X (0x%X -> 0x%X bytes)" % (disc.fst_off, fst_off, disc.fst_size, len(new_fst)))
    rest.append((fst_off, fst_off + len(new_fst), "fst.bin"))
    if new_fst != disc.fst or fst_off != disc.fst_off:
        ranges.append((fst_off, new_fst))
    boot = bytearray(disc.boot)
    boot[0x424:0x428] = struct.pack(">I", fst_off >> 2)
    boot[0x428:0x42C] = struct.pack(">I", len(new_fst) >> 2)
    boot[0x42C:0x430] = struct.pack(">I", max(len(new_fst), disc.fst_max) >> 2)
    if boot != disc.boot:
        ranges.append((0, bytes(boot)))
    used_end = max(y for _, y, _ in rest)
    return ranges, used_end, report


def resumable_copy(src, out, seconds):
    size = os.path.getsize(src)
    have = os.path.getsize(out) if os.path.exists(out) else 0
    if have > size:
        sys.exit("%s is larger than %s" % (out, src))
    t0 = time.time()
    with open(src, "rb") as fi, open(out, "ab" if have else "wb") as fo:
        fi.seek(have)
        while have < size:
            b = fi.read(min(64 << 20, size - have))
            fo.write(b)
            have += len(b)
            if seconds and time.time() - t0 > seconds:
                break
    print("%s: %d / %d bytes (%.0f%%)%s" % (out, have, size, 100.0 * have / size, "" if have == size else "  - run again to continue"))
    return have == size


def cmd_build(a):
    puts = [parse_assign(s) + ("put",) for s in a.put] + [parse_assign(s) + ("replace",) for s in a.replace] + \
           [parse_assign(s) + ("add",) for s in a.add]
    if a.config:
        puts.append(("config.txt", a.config, "replace"))
    for _, local, _ in puts:
        if not os.path.isfile(local):
            sys.exit("no such local file: " + local)
    if not a.in_place and not a.dry_run:
        if os.path.abspath(a.src) == os.path.abspath(a.out):
            sys.exit("SRC and OUT are the same file; use --in-place")
        if os.path.exists(a.out) and os.path.getsize(a.out) == os.path.getsize(a.src):
            sys.exit("%s exists; delete it, or use --in-place to patch it" % a.out)
        if not resumable_copy(a.src, a.out, 0):
            sys.exit("copy incomplete")
    target = a.src if a.dry_run else a.out
    disc = Disc(target, "rb" if a.dry_run else "r+b")
    ranges, used_end, report = plan(disc, puts, a.remove)
    for r in report:
        print("  " + r)
    if a.count102 is not None:
        o, w = count102_patch(disc.read_path("sys/main.dol"), a.count102)
        ranges.append((disc.dol_off + o, w))
        print("  main.dol: menu 1.02 shows %d boxes (li r0,%d at 0x%08X; stock 23)" % (a.count102, a.count102 + 1, COUNT102_SITE))
    cap = disc.w.nclusters * CD
    if used_end > cap and not a.allow_grow:
        sys.exit("needs 0x%X bytes but the partition holds 0x%X; pass --allow-grow" % (used_end, cap))
    if used_end > cap:
        new_n = -(-used_end // CD)
        end_raw = disc.w._raw(new_n)
        if end_raw > os.path.getsize(target):
            sys.exit("grown partition would run past the end of the image file")
        print("  partition grows %d -> %d clusters (0x%X -> 0x%X bytes)" % (disc.w.nclusters, new_n, disc.w.nclusters * CL, new_n * CL))
    if a.dry_run:
        print("dry run: %d ranges, %d bytes, used end 0x%X" % (len(ranges), sum(len(d) for _, d in ranges), used_end))
        return
    groups, old_n, new_n, csize = disc.w.apply(ranges, used_end)
    disc.f.close()
    print("rewrote %d hash group(s); clusters %d -> %d; TMD content size 0x%X; TMD re-signed (debug CP00000007)"
          % (len(groups), old_n, new_n, csize))
    check(Disc(a.out), a.version)


# ----------------------------------------------------------------------------- config
from . import menucfg

def config_games(text):
    """Splash names and list tokens, roughly (for guessing a menu version). menucfg.parse is the exact reading."""
    sec, games, splash = None, [], []
    for line in text.replace("\r", "\n").split("\n"):
        s = line.strip()
        if not s or s.startswith("/"):
            continue
        if s.startswith("["):
            sec = s.upper()
            continue
        for tok in s.split():
            if tok.startswith("/"):
                break
            (games if sec == "[GAMES]" else splash if sec == "[SPLASHSCREENS]" else []).append(tok)
    return splash, games


def guess_version(text):
    _, toks = config_games(text)
    return "3.00" if toks and toks[0].isdigit() else "1.01"


# menu 1.02's normal list: 34 records seeded, count byte set by `li r0,N` at 0x8000DA10 (N = 24 stock, record 1 off,
# so 23 boxes); boxes/ratings are the disc-root files named by two fixed tables, picked by display position
COUNT102_SITE, COUNT102_STOCK = 0x8000DA10, 0x38000018
TABLES102 = (0x800BE890, 0x800BC6B0)            # BOX_, ESRB_: 34 names, 0xFF apart


def _dol_addr(dol, addr):
    off = struct.unpack(">18I", dol[0:72]); adr = struct.unpack(">18I", dol[72:144]); sz = struct.unpack(">18I", dol[144:216])
    for i in range(18):
        if sz[i] and adr[i] <= addr < adr[i] + sz[i]:
            return off[i] + addr - adr[i]
    return None


def count102(dol):
    """Boxes menu 1.02's normal list shows, or None if this isn't a 1.02 main.dol."""
    o = _dol_addr(dol, COUNT102_SITE)
    if o is None or dol[o:o + 2] != b"\x38\x00" or _dol_addr(dol, TABLES102[0]) is None:
        return None
    t = _dol_addr(dol, TABLES102[0])
    if not dol[t:t + 4] == b"BOX_":
        return None
    return struct.unpack(">H", dol[o + 2:o + 4])[0] - 1


def tables102(dol):
    return [[dol[_dol_addr(dol, a) + i * 0xFF:_dol_addr(dol, a) + i * 0xFF + 0xFF].split(b"\0")[0].decode("latin-1")
             for i in range(34)] for a in TABLES102]


def count102_patch(dol, n):
    if count102(dol) is None:
        sys.exit("--count102: main.dol isn't menu 1.02")
    if not 1 <= n <= 33:
        sys.exit("--count102: 1.02 can show 1-33 boxes")
    return _dol_addr(dol, COUNT102_SITE), struct.pack(">I", 0x38000000 | (n + 1))


def check(disc, version=None):
    names = {p.lower() for p, n in walk(disc.root) if not n.is_dir}
    _, cfg, _ = find(disc.root, "config.txt")
    n102 = count102(disc.read_path("sys/main.dol")) if cfg is None else None
    if n102 is not None:
        boxes, esrb = tables102(disc.read_path("sys/main.dol"))
        print("check (menu 1.02, no config.txt): normal list of %d boxes; position p = BOX_/ESRB_ file of its table, "
              "boots bank p + 2" % n102)
        miss = [f for p in range(n102) for f in (boxes[p], esrb[p]) if f.lower() not in names]
        print("  %s" % ("all %d positions have their BOX_ and ESRB_ files" % n102 if not miss else "MISSING " + ", ".join(miss)))
        return
    if cfg is None:
        print("check: no config.txt on disc")
        return
    text = disc.read(cfg.offset, cfg.size).decode("latin-1")
    version = version or guess_version(text)
    r = menucfg.parse(version, text)
    print("check (menu %s loader): %d entr%s, %d splash screen(s)" % (
        version, len(r["entries"]), "y" if len(r["entries"]) == 1 else "ies", len(r["splash"])))
    for p in menucfg.problems(version, text):
        print("  PROBLEM: " + p)
    missing = 0
    for f in r["splash"]:
        if f.lower() not in names:
            print("  MISSING " + f)
            missing += 1
    for e in r["entries"]:
        for f in (e["box"], e["esrb"]):
            if f.lower() not in names and not (e["wad"] and f.startswith("ESRB_")):
                print("  MISSING %s  (%s)" % (f, "channel %s" % e["tid"] if e["wad"] else "bank %d" % e["bank"]))
                missing += 1
    print("  %s" % ("all referenced TPLs present" if not missing else "%d referenced file(s) missing" % missing))


def cmd_mkconfig(a):
    rows = []
    for ln, line in enumerate(open(a.games, encoding="utf-8"), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        f = line.split()
        name, bank, dl = f[0], None, False
        for x in f[1:]:
            if x.lower() == "dl":
                dl = True
            elif x.isdigit():
                bank = int(x)
            else:
                sys.exit("%s:%d: names cannot contain spaces (the menus split tokens on whitespace)" % (a.games, ln))
        p = menucfg.name_problem(name)
        if p:
            sys.exit("%s:%d: %s: %s" % (a.games, ln, name, p))
        rows.append((name, bank, dl))
    base = open(a.base, encoding="latin-1").read() if a.base else ""
    items = []
    if a.version in ("1.01", "2.00"):
        for i, (name, bank, dl) in enumerate(rows):
            if bank is not None and bank != i + 2:
                sys.exit("%s is %s: positional menus boot bank = position + 2 (%s would be bank %d); "
                         "reorder, or add a filler entry" % (a.version, name, name, i + 2))
            if a.version == "2.00" and name.startswith("WAD"):
                sys.exit("2.00 has no WAD entries (%s)" % name)
            if dl and i != len(rows) - 1:
                print("warning: %s is dual-layer and not last: the next entry needs to be a filler "
                      "(it would boot bank %d, the second half)" % (name, i + 3))
            items.append((i + 2, name, "game"))
    else:
        nxt, used = 2, set()
        for name, bank, dl in rows:
            b = bank if bank is not None else nxt
            for x in (b, b + 1) if dl else (b,):
                if x in used:
                    sys.exit("bank %d used twice (%s)" % (x, name))
                used.add(x)
            items.append((b, name, "game_dl" if dl else "game"))
            nxt = max(nxt, b + (2 if dl else 1))
    if a.splash and len(a.splash) > 2:
        print("note: menus show at most two splash screens; using %s" % ", ".join(a.splash[:2]))
    try:
        text, notes = menucfg.write_config(a.version, items, base, a.title, splash=a.splash[:2] or None)
    except ValueError as e:
        sys.exit(str(e))
    for n in notes:
        print("note: " + n)
    with open(a.out, "w", encoding="latin-1", newline="\r\n" if a.crlf else "\n") as f:
        f.write(text)
    print("wrote %s (%s format, %d games; checked against the menu's loader)" % (a.out, a.version, len(rows)))


# ----------------------------------------------------------------------------- other commands
def cmd_ls(a):
    d = Disc(a.iso)
    print("partition: %d clusters (0x%X bytes data, 0x%X plain); TMD content size 0x%X"
          % (d.w.nclusters, d.w.nclusters * CL, d.w.nclusters * CD, d.w.content_size))
    print("FST 0x%X size 0x%X max 0x%X; main.dol 0x%X" % (d.fst_off, d.fst_size, d.fst_max, d.dol_off))
    for p, n in walk(d.root):
        print("  %s/" % p if n.is_dir else "  %-48s 0x%09X %9d" % (p, n.offset, n.size))


def cmd_extract(a):
    data = Disc(a.iso).read_path(a.path)
    open(a.out, "wb").write(data)
    print("wrote %s (%d bytes)" % (a.out, len(data)))


def cmd_extract_all(a):
    d = Disc(a.iso)
    for p, n in walk(d.root):
        dst = os.path.join(a.out, "files", p)
        if n.is_dir:
            os.makedirs(dst, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, "wb").write(d.read(n.offset, n.size))
    print("extracted to", a.out)


def cmd_copy(a):
    resumable_copy(a.src, a.out, a.seconds)


def cmd_check(a):
    check(Disc(a.iso), a.version)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("ls"); p.add_argument("iso"); p.set_defaults(fn=cmd_ls)
    p = sp.add_parser("extract"); p.add_argument("iso"); p.add_argument("path"); p.add_argument("out"); p.set_defaults(fn=cmd_extract)
    p = sp.add_parser("extract-all"); p.add_argument("iso"); p.add_argument("out"); p.set_defaults(fn=cmd_extract_all)
    p = sp.add_parser("copy"); p.add_argument("src"); p.add_argument("out"); p.add_argument("--seconds", type=float, default=0)
    p.set_defaults(fn=cmd_copy)
    p = sp.add_parser("check"); p.add_argument("iso"); p.add_argument("--version", choices=("1.01", "2.00", "3.00"))
    p.set_defaults(fn=cmd_check)
    p = sp.add_parser("build"); p.add_argument("src"); p.add_argument("out")
    p.add_argument("--in-place", action="store_true"); p.add_argument("--dry-run", action="store_true")
    p.add_argument("--config"); p.add_argument("--put", action="append", default=[])
    p.add_argument("--replace", action="append", default=[]); p.add_argument("--add", action="append", default=[])
    p.add_argument("--remove", action="append", default=[])
    p.add_argument("--allow-grow", action="store_true", default=True); p.add_argument("--no-grow", dest="allow_grow", action="store_false")
    p.add_argument("--version", choices=("1.01", "2.00", "3.00"), help="config rules for the final check")
    p.add_argument("--count102", type=int, help="menu 1.02: number of boxes its normal list shows (stock 23; patches main.dol)")
    p.set_defaults(fn=cmd_build)
    p = sp.add_parser("mkconfig"); p.add_argument("version", choices=("1.01", "2.00", "3.00")); p.add_argument("out")
    p.add_argument("--games", required=True); p.add_argument("--splash", action="append", default=[])
    p.add_argument("--title"); p.add_argument("--base"); p.add_argument("--crlf", action="store_true")
    p.set_defaults(fn=cmd_mkconfig)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
