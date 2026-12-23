"""HDD bank format and builder (copy of supern0va_tools/starlight.py; keep both in step).
GUI additions: PROGRESS_CB hook, no multiprocessing by default."""
#!/usr/bin/env python3
"""
starlight.py - Starlight Fun Center (SES) Wii HDD bank tool.

On-disk format (all offsets in bytes):

  HDD
    0x00000000  Bank table, 0x8000 bytes. Entry N (1-based) at N*0x200.
    bank N      starts at 0x100000 + N*0x118C30000

  Bank table entry = the ODEM firmware's "title sector" (0x200 bytes, LE ints, NOT encrypted)
    0x00  char[4]     "SES:" (firmware: byte 0 = 0 means empty bank)
    0x04  char[0x40]  title text (firmware: byte 4 = 0 means empty)
    0x44  u8[8]       start token, all zero = open bank
    0x4C  u32         block sum: sum mod 2^32 of one CRC-16 per 0x20000-byte block of the
                      bank as stored (encrypted). CRC-16: poly 0x1021, init 0x4ABA, each
                      byte bit-reversed. 0 = don't check. Verified on the dumps.
    0x50  u32         block count = bank length in 0x20000-byte units
                      (0x8C24 = game + 2 TPLs, 0x8C13 = game, 0x1000 = 512 MiB menu)
    0x54..0x5F        03 at 0x56, 01 at 0x5A/0x5E/0x5F; 0x57 = 0x08 on banks with TPLs.
                      Written by the PC tool, not read by the firmware.
    0x60  u8          bank number (not read by the firmware; 0 on many BIOS-disk entries)
  The firmware checks 0x4C/0x50 only when a bank is written over USB, not at boot.

  Bank (whole thing is 3DES-EDE-ECB encrypted, 16-bit byte-swapped before and after)
    +0x00000000  0x8000       Nintendo SDK master header (makervm): FF FF at 0x0,
                              0x82E u16 BE header CRC, 0x832 u16 BE data CRC (CRC-16/CCITT
                              over the whole plain disc), 0x844 disc number
    +0x00008000  0x118240000  Wii single-layer disc image (debug-signed)
    +0x118248000 0x18000      padding to the next 0x20000 boundary (random bytes)
    +0x118260000 0x80000      TPL 1 (box art), optional
    +0x1182E0000 0x1A0000     TPL 2, optional
    +0x118480000              end of a game bank with TPLs (0x8C24 units)

  Dual layer (no examples on real drives). Spans slots N and N+1: title sector N+1
  must be cleared.
    +0x00008000  0x1FB4E0000  disc
    +0x1FB4E8000 0x18000      padding                -> 0x1FB500000 = 0xFDA8 blocks (no TPLs)
    +0x1FB500000 0x359A0000   zero filler (stream continues into slot N+1)
    +0x230EA0000 0x80000      TPL 1 = slot N+1 + 0x118270000
    +0x230F20000 0x1A0000     TPL 2 = slot N+1 + 0x1182F0000
    +0x2310C0000              end with TPLs = 0x11886 blocks
  Firmware 1.40 (build C, the only one with 4.02's art protocol) serves 4.02's art and
  rating reads from bank*9,200,000 + 0x8C1B00 / 0x8C1F00 sectors, plus 0x80 sectors when
  4.02 has set the dual-layer flag (1443: 0x3136E, 0x313E0); for a dual-layer game 4.02
  selects bank N+1. That is slot N+1's normal TPL offsets + 0x10000. The shift makes the
  TPLs 0x20000-aligned in bank N's stream (slot N+1 itself starts 0x10000 off a block
  boundary), so the bank is written as one stream with zero filler up to the TPLs.
  Tools before this fix put dual-layer TPLs at +0x1FB500000 (0xFDB9 blocks); that layout
  is still recognised ("legacy") so its TPLs can be read and moved with tpl-write.

  The menu bank (bank 1 on the SES disks) is only 0x20000000 long: SDK header +
  the first 0x1FFF8000 bytes of its disc image.

Requires Python 3.8+. Uses the `cryptography` package if present (fast, in-process),
otherwise falls back to the `openssl` command line tool. numpy is optional.
"""
import argparse, array, datetime, os, struct, subprocess, sys, time
import multiprocessing as mp

KEY_HEX = '92072A6B1C6BE373A4023E7ABA86153E1007FEE35B689BCB'
KEY = bytes.fromhex(KEY_HEX)

TABLE_SIZE  = 0x8000
ENTRY_SIZE  = 0x200
MAX_ENTRIES = TABLE_SIZE // ENTRY_SIZE - 1
BANK_BASE   = 0x100000
BANK_STRIDE = 0x118C30000
UNIT        = 0x20000

PRE_SIZE  = 0x8000
DISC_SIZE = 0x118240000
DL_DISC_SIZE = 0x1FB4E0000                # 8,511,160,320: Wii dual-layer image
SL_SLACK  = 0x100000                          # plain single-layer images may run this far past DISC_SIZE
BANK_DL   = PRE_SIZE + DL_DISC_SIZE + 0x18000   # 0x1FB500000 = 0xFDA8 blocks, spans 2 slots
PAD_OFF   = PRE_SIZE + DISC_SIZE          # 0x118248000
PAD_SIZE  = 0x18000
TPL1_OFF  = PAD_OFF + PAD_SIZE            # 0x118260000
TPL1_SIZE = 0x80000
TPL2_OFF  = TPL1_OFF + TPL1_SIZE          # 0x1182E0000
TPL2_SIZE = 0x1A0000
BANK_NO_TPL = TPL1_OFF                    # 0x118260000
BANK_TPL    = TPL2_OFF + TPL2_SIZE        # 0x118480000
TPL_AREA    = TPL1_SIZE + TPL2_SIZE       # 0x220000, single layer: right after the padding
# Dual layer: TPLs live in slot N+1 at its normal TPL offsets + 0x10000 (firmware 1.40 adds
# 0x80 sectors to art/rating reads when the dual-layer flag is set; see the docstring).
DL_TPL_SHIFT = 0x10000                                # 0x80 sectors
DL_TPL1_OFF  = BANK_STRIDE + TPL1_OFF + DL_TPL_SHIFT  # 0x230EA0000 from the start of bank N
DL_TPL2_OFF  = DL_TPL1_OFF + TPL1_SIZE                # 0x230F20000
DL_FILL_SIZE = DL_TPL1_OFF - BANK_DL                  # 0x359A0000 zero filler after the padding
BANK_DL_TPL  = DL_TPL2_OFF + TPL2_SIZE                # 0x2310C0000 = 0x11886 blocks
BANK_DL_TPL_OLD = BANK_DL + TPL_AREA                  # 0x1FB720000 = 0xFDB9: pre-fix tools (wrong)
assert DL_TPL1_OFF % 0x20000 == 0 and BANK_DL_TPL < 2 * BANK_STRIDE and DL_FILL_SIZE > 0


def tpl_offset(length):
    """Where TPL1 starts in a bank of this length (TPL2 follows at +0x80000)."""
    if length == BANK_DL_TPL_OLD:
        return BANK_DL                    # legacy dual-layer layout (read only; tpl-write moves it)
    if length > BANK_STRIDE:
        return DL_TPL1_OFF
    return TPL1_OFF


def length_has_tpl(length):
    return length in (BANK_TPL, BANK_DL_TPL, BANK_DL_TPL_OLD)
TPL_MAGIC = bytes.fromhex('0020af30')
WII_MAGIC = bytes.fromhex('5d1c9ea3')

CHUNK = 16 << 20

# ---------------------------------------------------------------- block sum (table +0x4C)
import binascii as _binascii
_REV = bytes(int(f'{i:08b}'[::-1], 2) for i in range(256))


def block_crc16(block):
    return _binascii.crc_hqx(block.translate(_REV), 0x4ABA)


ZERO_BLOCK_CRC = block_crc16(bytes(UNIT))


class BlockSummer:
    """Feed the bank exactly as written to disk; gives table +0x4C and +0x50."""
    def __init__(self):
        self.total, self.count, self.buf = 0, 0, b''

    def feed(self, data):
        if self.buf:
            data = self.buf + data
        n = len(data) - len(data) % UNIT
        for i in range(0, n, UNIT):
            self.total = (self.total + block_crc16(data[i:i + UNIT])) & 0xFFFFFFFF
        self.count += n // UNIT
        self.buf = data[n:]
        return self

    def feed_zero_blocks(self, n):
        """n whole 0x20000-byte blocks of zeros (fast path for the dual-layer filler)."""
        if self.buf:
            raise ValueError('feed_zero_blocks needs a block-aligned stream')
        self.total = (self.total + n * ZERO_BLOCK_CRC) & 0xFFFFFFFF
        self.count += n
        return self

    def result(self):
        return self.total, self.count


def _sum_work(job):
    path, off, n = job
    return BlockSummer().feed(read_at(path, off, n)).result()


def block_sum_file(path, off=0, length=None, jobs=None):
    """(sum, count) over [off, off+length) of a file; length must be a multiple of 0x20000."""
    if length is None:
        length = os.path.getsize(path) - off
    if length % UNIT:
        raise SystemExit(f'{length:#x} bytes is not a whole number of 0x20000 blocks')
    chunks = [(path, off + i, min(CHUNK, length - i)) for i in range(0, length, CHUNK)]
    total = count = 0
    with mp.Pool(jobs or jobs_default()) as pool:
        for s_, c in pool.imap(_sum_work, chunks):
            total, count = (total + s_) & 0xFFFFFFFF, count + c
    return total, count

# ---------------------------------------------------------------- crypto

try:
    import numpy as _np
except ImportError:
    _np = None


def swab(b):
    """dd conv=swab: swap every pair of bytes."""
    if _np is not None:
        return _np.frombuffer(b, dtype='<u2').byteswap().tobytes()
    a = array.array('H')
    a.frombytes(b)
    a.byteswap()
    return a.tobytes()


def _cipher():
    try:
        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
        except ImportError:
            from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
        from cryptography.hazmat.primitives.ciphers import Cipher, modes
        return Cipher(TripleDES(KEY), modes.ECB())
    except ImportError:
        return None


_C = _cipher()


def _raw3des(data, encrypt):
    if _C is not None:
        ctx = _C.encryptor() if encrypt else _C.decryptor()
        return ctx.update(data) + ctx.finalize()
    cmd = ['openssl', 'enc', '-e' if encrypt else '-d', '-des-ede3-ecb', '-K', KEY_HEX, '-nopad']
    return subprocess.run(cmd, input=data, capture_output=True, check=True).stdout


def decrypt(data):
    """On-disk bytes -> plaintext (disc byte order). len must be a multiple of 8."""
    return swab(_raw3des(swab(data), False))


def encrypt(data):
    """Plaintext -> on-disk bytes. len must be a multiple of 8."""
    return swab(_raw3des(swab(data), True))


# ---------------------------------------------------------------- I/O helpers

def read_at(path, off, n, pad=True):
    with open(path, 'rb') as f:
        f.seek(off)
        d = f.read(n)
    if pad and len(d) < n:
        d += bytes(n - len(d))
    return d


def apply_patches(data, off, patches):
    """Overlay PATCHES [(disc offset, bytes | length to zero)] on DATA (a bytearray) read from OFF."""
    end = off + len(data)
    for po, pd in patches:
        n = pd if isinstance(pd, int) else len(pd)
        lo, hi = max(off, po), min(end, po + n)
        if lo < hi:
            data[lo - off:hi - off] = bytes(hi - lo) if isinstance(pd, int) else pd[lo - po:hi - po]
    return data


def _work(job):
    path, off, n, mode = job[:4]
    d = read_at(path, off, n)
    if len(job) > 4 and job[4]:                 # patches (e.g. retail -> debug re-signing)
        d = bytes(apply_patches(bytearray(d), off, job[4]))
    if mode == 'dec':
        return decrypt(d)
    if mode == 'enc':
        return encrypt(d)
    if mode == 'encp':          # (plaintext, ciphertext): lets the caller CRC the plaintext
        return d, encrypt(d)
    return d


def jobs_default():
    return max(1, min(os.cpu_count() or 1, 8))


PROGRESS_CB = None          # GUI hook: fn(done, total, label)


class Progress:
    def __init__(self, total, label):
        self.total, self.label, self.done, self.t0, self.last = total, label, 0, time.time(), 0

    def add(self, n):
        self.done += n
        if PROGRESS_CB:
            PROGRESS_CB(self.done, self.total, self.label)
            return
        now = time.time()
        if now - self.last > 2 or self.done >= self.total:
            self.last = now
            el = now - self.t0
            rate = self.done / el / 1e6 if el else 0
            sys.stderr.write(f'\r{self.label}: {self.done/self.total*100:5.1f}%  {rate:6.1f} MB/s ')
            if self.done >= self.total:
                sys.stderr.write('\n')
            sys.stderr.flush()


def stream(src, off, length, mode, sink, jobs=None, label=None, patches=None):
    """Read [off, off+length) of src, transform (dec/enc/copy) in parallel, feed sink in order.
    patches: [(offset in src, bytes | length to zero)] overlaid on the plain data before the transform."""
    jobs = jobs or jobs_default()

    def mine(o, n):
        return [(po, pd) for po, pd in (patches or ()) if po < o + n and o < po + (pd if isinstance(pd, int) else len(pd))]
    chunks = [(src, off + i, min(CHUNK, length - i), mode, mine(off + i, min(CHUNK, length - i)))
              for i in range(0, length, CHUNK)]
    prog = Progress(length, label or mode)
    if jobs > 1 and len(chunks) > 1:
        from collections import deque
        with mp.Pool(jobs) as pool:          # bounded: at most 2*jobs chunks in flight
            pending, it = deque(), iter(chunks)
            for c in it:
                pending.append(pool.apply_async(_work, (c,)))
                if len(pending) >= 2 * jobs:
                    break
            while pending:
                out = pending.popleft().get()
                nxt = next(it, None)
                if nxt is not None:
                    pending.append(pool.apply_async(_work, (nxt,)))
                sink(out)
                prog.add(len(out[1]) if isinstance(out, tuple) else len(out))
    else:
        for c in chunks:
            out = _work(c)
            sink(out)
            prog.add(len(out[1]) if isinstance(out, tuple) else len(out))


# ---------------------------------------------------------------- HDD structures

def bank_offset(n):
    if n < 1:
        raise SystemExit('bank numbers start at 1')
    return BANK_BASE + n * BANK_STRIDE


class Entry:
    def __init__(self, n, raw):
        self.n, self.raw = n, bytes(raw)
        self.name = raw[:0x40].split(b'\0')[0].decode('ascii', 'replace')
        self.blocksum = struct.unpack_from('<I', raw, 0x4C)[0]
        self.token = raw[0x44:0x4C]
        self.units = struct.unpack_from('<I', raw, 0x50)[0]
        self.flags = raw[0x57]
        self.slot = raw[0x60]

    @property
    def used(self):
        return self.raw[:4] == b'SES:'

    @property
    def length(self):
        return self.units * UNIT

    @property
    def is_dl(self):
        return self.length > BANK_STRIDE

    @property
    def has_tpl(self):
        return length_has_tpl(self.length)

    @property
    def tpl_off(self):
        return tpl_offset(self.length)

    @property
    def legacy_dl_tpl(self):
        return self.length == BANK_DL_TPL_OLD

    @property
    def disc_len(self):
        if self.is_dl:
            return min(DL_DISC_SIZE, self.length - PRE_SIZE)
        return min(DISC_SIZE, self.length - PRE_SIZE)

    @property
    def pad_off(self):
        return PRE_SIZE + self.disc_len



def read_table(hdd):
    t = read_at(hdd, 0, TABLE_SIZE)
    return [Entry(i, t[i * ENTRY_SIZE:(i + 1) * ENTRY_SIZE]) for i in range(1, MAX_ENTRIES + 1)]


def get_entry(hdd, n):
    e = read_table(hdd)[n - 1]
    if not e.used:
        raise SystemExit(f'bank {n} is empty in the table')
    return e


# ---------------------------------------------------------------- Wii disc parsing

def be32(b, o):
    return struct.unpack_from('>I', b, o)[0]


class DiscView:
    """Random access to a plaintext Wii disc, either a plain ISO or an encrypted HDD bank."""

    def __init__(self, path, base=0, encrypted=False):
        self.path, self.base, self.encrypted = path, base, encrypted

    def read(self, off, n):
        if not self.encrypted:
            return read_at(self.path, self.base + off, n)
        a = off & ~7
        m = ((off - a) + n + 7) & ~7
        return decrypt(read_at(self.path, self.base + a, m))[off - a:off - a + n]

    def partitions(self):
        pt = self.read(0x40000, 0x20)
        out = []
        for g in range(4):
            cnt, toff = be32(pt, g * 8), be32(pt, g * 8 + 4) * 4
            if not cnt or cnt > 64:
                continue
            ents = self.read(toff, cnt * 8)
            for i in range(cnt):
                po, ty = be32(ents, i * 8) * 4, be32(ents, i * 8 + 4)
                ph = self.read(po, 0x2C0)
                tmd_off = be32(ph, 0x2A8) * 4
                tmd = self.read(po + tmd_off, 0x200)
                out.append(dict(group=g, offset=po, type=ty,
                                issuer=ph[0x140:0x180].split(b'\0')[0].decode('ascii', 'replace'),
                                title_id=ph[0x1DC:0x1E4].hex(),
                                common_key_index=ph[0x1F1],
                                data_off=po + be32(ph, 0x2B8) * 4, data_size=be32(ph, 0x2BC) * 4,
                                ios=be32(tmd, 0x188)))
        return out

    def header(self):
        h = self.read(0, 0x80)
        return dict(id=h[:6].decode('ascii', 'replace'), disc=h[6], rev=h[7],
                    magic_ok=h[0x18:0x1C] == WII_MAGIC,
                    title=h[0x20:0x60].split(b'\0')[0].decode('ascii', 'replace'))


def describe_disc(view, indent='  '):
    h = view.header()
    print(f"{indent}disc: {h['id']}  disc#{h['disc']} rev{h['rev']}  '{h['title']}'  wii_magic={'ok' if h['magic_ok'] else 'MISSING'}")
    for p in view.partitions():
        kind = {0: 'game', 1: 'update', 2: 'channel'}.get(p['type'], hex(p['type']))
        sig = 'debug' if 'CA00000002' in p['issuer'] else ('retail' if 'CA00000001' in p['issuer'] else p['issuer'])
        print(f"{indent}  part @{p['offset']:#x} {kind:7s} tid {p['title_id']}  {sig}  IOS{p['ios']}  "
              f"data {p['data_off']:#x}-{p['data_off']+p['data_size']:#x}")


# SDK master header (Nintendo's makervm / rvl_master.h names):
#   0x000 reserve1 (FF FF 00 00)   0x82E u16 BE header CRC   0x832 u16 BE data CRC
#   0x844 disc number             0x845 header flag         0x846 password flag
# Both CRCs are CRC-16/CCITT (poly 0x1021, MSB first, init 0, no final XOR) =
# binascii.crc_hqx(data, 0). The data CRC runs over the whole plain disc image
# (0x118240000 bytes); the header CRC runs over the 0x8000-byte header with
# 0x82E..0x833 (and the password flag) still zero. makervm writes the header
# (block 0) last, after every data block, because the data CRC is only known then.

def disc_data_crc(iso, length=None):
    """CRC-16 of the plain disc image, zero-padded to `length` (default 0x118240000)."""
    length = DISC_SIZE if length is None else length
    c, done = 0, 0
    prog = Progress(length, 'data crc')
    with open(iso, 'rb') as f:
        while done < length:
            d = f.read(min(CHUNK, length - done))
            if not d:
                d = bytes(min(CHUNK, length - done))
            c = _binascii.crc_hqx(d, c)
            done += len(d)
            prog.add(len(d))
    return c


def finalize_sdk_header(hdr, data_crc):
    """Fill in the data CRC (0x832) and the header CRC (0x82E), exactly like makervm."""
    h = bytearray(hdr)
    h[0x82C:0x834] = bytes(8)
    pw = h[0x846]
    h[0x846] = 0
    hc = _binascii.crc_hqx(bytes(h), 0)
    struct.pack_into('>H', h, 0x82E, hc)
    struct.pack_into('>H', h, 0x832, data_crc)
    h[0x846] = pw
    return bytes(h)


def make_sdk_header(data_crc=0, disc_number=1):
    h = bytearray(PRE_SIZE)
    h[0:2] = b'\xff\xff'
    h[0x844] = disc_number
    return finalize_sdk_header(h, data_crc)


def parse_sdk_header(pre):
    t = bytearray(pre)
    t[0x82C:0x834] = bytes(8)
    t[0x846] = 0
    return dict(ffff=pre[0:2] == b'\xff\xff',
                header_crc=struct.unpack_from('>H', pre, 0x82E)[0],
                header_crc_ok=struct.unpack_from('>H', pre, 0x82E)[0] == _binascii.crc_hqx(bytes(t), 0),
                data_crc=struct.unpack_from('>H', pre, 0x832)[0], disc_number=pre[0x844],
                header_flag=pre[0x845], password_flag=pre[0x846])


def make_title_sector(name, bank, blocksum, count, has_tpl, template=None):
    """The 0x200-byte bank-table entry ("title sector") the firmware writes after the data."""
    t = bytearray(template if template is not None else bytes(ENTRY_SIZE))
    if template is None:
        t[0x56], t[0x5A], t[0x5E], t[0x5F] = 3, 1, 1, 1
    name = name if name.startswith('SES:') else 'SES:' + name
    nb = name.encode('ascii', 'replace')
    if len(nb) > 0x43:
        raise SystemExit(f'name too long: {len(nb)} bytes incl. "SES:" (max 67)')
    t[0:0x44] = nb + bytes(0x44 - len(nb))
    t[0x44:0x4C] = bytes(8)                       # no start token
    struct.pack_into('<I', t, 0x4C, blocksum)
    struct.pack_into('<I', t, 0x50, count)
    t[0x57] = 0x08 if has_tpl else 0x00
    t[0x60] = bank & 0xFF
    return bytes(t)


# ---------------------------------------------------------------- commands

def cmd_list(a):
    size = os.path.getsize(a.hdd)
    print(f'{"#":>3} {"name":44s} {"blocksum":10s} {"units":>6s} {"flags":>5s} {"slot":>4s}  notes')
    for e in read_table(a.hdd):
        if not e.used:
            continue
        notes = []
        if bank_offset(e.n) + e.length > size:
            notes.append('BEYOND END OF IMAGE')
        if e.has_tpl:
            notes.append('TPLs')
        if e.is_dl:
            notes.append(f'DUAL-LAYER, runs into slot {e.n + 1}')
        if e.legacy_dl_tpl:
            notes.append('OLD dual-layer TPL layout: firmware 1.40 will not find this art, run tpl-write to move it')
        if e.length < BANK_NO_TPL:
            notes.append(f'short ({e.length >> 20} MiB)')
        print(f'{e.n:3d} {e.name[4:] if e.name.startswith("SES:") else e.name:44.44s} {e.blocksum:#010x} '
              f'{e.units:#6x} {e.flags:#5x} {e.slot:4d}  {", ".join(notes)}')


def cmd_info(a):
    e = get_entry(a.hdd, a.bank)
    B = bank_offset(e.n)
    print(f'bank {e.n}: {e.name}')
    print(f'  offset {B:#x}  length {e.length:#x} ({e.units:#x} units)  blocksum {e.blocksum:#010x}  flags {e.flags:#x} bank byte {e.slot}')
    if any(e.token):
        print(f'  start token: {e.token.hex()} (bank is token-protected)')
    print(f'  table entry bytes 0x40-0x64: {e.raw[0x40:0x64].hex()}')
    pre = decrypt(read_at(a.hdd, B, PRE_SIZE))
    s = parse_sdk_header(pre)
    others = [hex(i) for i in range(0, PRE_SIZE, 2) if pre[i:i + 2] != b'\0\0' and i not in (0, 0x82E, 0x832, 0x844, 0x846)]
    print(f"  SDK header: header CRC {s['header_crc']:#06x} ({'ok' if s['header_crc_ok'] else 'BAD'}), data CRC {s['data_crc']:#06x}, "
          f"disc {s['disc_number']}, flags {s['header_flag']}/{s['password_flag']}, other nonzero: {others or 'none'}")
    describe_disc(DiscView(a.hdd, B + PRE_SIZE, encrypted=True))
    if e.has_tpl:
        for nm, o in (('TPL1', e.tpl_off), ('TPL2', e.tpl_off + TPL1_SIZE)):
            m = decrypt(read_at(a.hdd, B + o, 8))[:4]
            print(f'  {nm} @+{o:#x}: {"present" if m == TPL_MAGIC else "no TPL magic"}')


def _write_stream(path, src, off, length, mode, jobs, label):
    with open(path, 'wb') as out:
        stream(src, off, length, mode, out.write, jobs, label)


def cmd_extract(a):
    e = get_entry(a.hdd, a.bank)
    out = a.out or f'bank{e.n:02d}.iso'
    print(f'{e.name} -> {out} ({e.disc_len:#x} bytes, decrypted disc only)')
    _write_stream(out, a.hdd, bank_offset(e.n) + PRE_SIZE, e.disc_len, 'dec', a.jobs, 'extract')


def cmd_rawextract(a):
    e = get_entry(a.hdd, a.bank)
    length = e.length if (a.full or e.is_dl) else min(e.length, BANK_NO_TPL)
    out = a.out or f'bank{e.n:02d}.{"full." if a.full else ""}enc.bank'
    what = 'SDK header + disc + padding' + (' + TPLs' if a.full and e.has_tpl else '')
    print(f'{e.name} -> {out} ({length:#x} bytes, still encrypted: {what})')
    _write_stream(out, a.hdd, bank_offset(e.n), length, 'copy', a.jobs, 'rawextract')


def cmd_decrypt(a):
    n = os.path.getsize(a.src)
    if n % 8:
        raise SystemExit('input length is not a multiple of 8')
    _write_stream(a.dst, a.src, 0, n, 'dec', a.jobs, 'decrypt')


def cmd_encrypt(a):
    n = os.path.getsize(a.src)
    if n % 8:
        raise SystemExit('input length is not a multiple of 8')
    _write_stream(a.dst, a.src, 0, n, 'enc', a.jobs, 'encrypt')


def cmd_unpack(a):
    """Decrypt a whole bank into its parts so it can be inspected/edited and packed again."""
    e = get_entry(a.hdd, a.bank)
    B = bank_offset(e.n)
    os.makedirs(a.outdir, exist_ok=True)
    p = lambda nm: os.path.join(a.outdir, nm)
    with open(p('entry.bin'), 'wb') as f:
        f.write(e.raw)
    with open(p('sdk_header.bin'), 'wb') as f:
        f.write(decrypt(read_at(a.hdd, B, PRE_SIZE)))
    _write_stream(p('disc.iso'), a.hdd, B + PRE_SIZE, e.disc_len, 'dec', a.jobs, 'disc')
    if e.length >= e.pad_off + PAD_SIZE:
        with open(p('padding.bin'), 'wb') as f:
            f.write(read_at(a.hdd, B + e.pad_off, PAD_SIZE))   # kept raw: it is filler
    if e.has_tpl:
        for nm, o, n in (('tpl1.tpl', e.tpl_off, TPL1_SIZE), ('tpl2.tpl', e.tpl_off + TPL1_SIZE, TPL2_SIZE)):
            with open(p(nm), 'wb') as f:
                f.write(decrypt(read_at(a.hdd, B + o, n)))
    print(f'unpacked bank {e.n} ({e.name}) into {a.outdir}')


class BankInfo:
    def __init__(self, length, blocksum, count, data_crc, header):
        self.length, self.blocksum, self.count, self.data_crc, self.header = length, blocksum, count, data_crc, header


def build_bank(out, disc_iso, sdk_header=None, tpl1=None, tpl2=None, padding=None, jobs=None,
               short_len=None, fix_crc=True, data_crc=None, dual_layer=False, patches=None):
    """Write an encrypted on-disk bank (out=None: compute everything, write nothing).

    Like Nintendo's makervm the SDK header is written last: the data CRC is accumulated
    while the disc streams, then block 0 is rewritten. fix_crc=False keeps the header
    exactly as given (used by `pack` for byte-exact rebuilds). Returns BankInfo.
    """
    hdr = bytearray(sdk_header if sdk_header is not None else make_sdk_header(0))
    if len(hdr) != PRE_SIZE:
        raise SystemExit('SDK header must be exactly 0x8000 bytes')
    disc_len = os.path.getsize(disc_iso)
    # SES ISOs are 0x118258000 / 0x118260000 bytes: a single-layer disc plus zero padding. Only a file
    # clearly past the single-layer size is dual-layer; the padding beyond DISC_SIZE is not copied.
    dual = short_len is None and (dual_layer or disc_len > DISC_SIZE + SL_SLACK)
    if short_len is None and disc_len > DL_DISC_SIZE:
        raise SystemExit(f'{disc_iso} is {disc_len:#x} bytes, larger than a dual-layer disc ({DL_DISC_SIZE:#x})')
    if dual and (tpl1 is not None or tpl2 is not None):
        print(f'note: dual-layer TPLs go in slot N+1 at +{TPL1_OFF + DL_TPL_SHIFT:#x} (bank N + {DL_TPL1_OFF:#x}), '
              f'where firmware 1.40 serves them to menu 4.02; the bank is padded with {DL_FILL_SIZE:#x} zero '
              f'bytes to reach them ({BANK_DL_TPL // UNIT:#x} blocks).', file=sys.stderr)
    dl = (DL_DISC_SIZE if dual else DISC_SIZE) if short_len is None else short_len - PRE_SIZE
    if short_len is not None:
        fix_crc = False                       # a short (menu) bank holds only part of its disc
    bs = BlockSummer()
    crc = [0]
    first = bytearray()                       # first 0x20000 bytes as fed, to fix block 0 later
    fh = open(out, 'wb') if out else None

    def put(d):
        if fh:
            fh.write(d)
        if len(first) < UNIT:
            first.extend(d[:UNIT - len(first)])
        bs.feed(d)

    def sink(o):
        plain, enc = o
        crc[0] = _binascii.crc_hqx(plain, crc[0])
        put(enc)

    try:
        put(encrypt(bytes(hdr)))              # placeholder, rewritten at the end
        stream(disc_iso, 0, dl, 'encp', sink, jobs, 'encrypt disc', patches)   # zero-pads short ISOs
        length = short_len
        if short_len is None:
            padding = bytes(PAD_SIZE) if padding is None else padding
            if len(padding) != PAD_SIZE:
                raise SystemExit('padding must be 0x18000 bytes')
            put(padding)
            length = BANK_DL if dual else BANK_NO_TPL
            if tpl1 is not None or tpl2 is not None:
                if dual:                      # zero filler from the padding to slot N+1's TPLs
                    if fh:
                        fh.seek(DL_FILL_SIZE, 1)   # reads back as zeros once the TPLs are written
                    bs.feed_zero_blocks(DL_FILL_SIZE // UNIT)
                for data, size in ((tpl1, TPL1_SIZE), (tpl2, TPL2_SIZE)):
                    data = data or b''
                    if len(data) > size:
                        raise SystemExit(f'TPL is {len(data):#x} bytes, slot holds {size:#x}')
                    put(encrypt(data + bytes(size - len(data))))
                length = BANK_DL_TPL if dual else BANK_TPL
        if fix_crc:
            hdr = bytearray(finalize_sdk_header(hdr, crc[0] if data_crc is None else data_crc))
        enc_hdr = encrypt(bytes(hdr))
        old0 = block_crc16(bytes(first))
        first[0:PRE_SIZE] = enc_hdr
        total = (bs.total - old0 + block_crc16(bytes(first))) & 0xFFFFFFFF
        if fh:
            fh.seek(0)
            fh.write(enc_hdr)                 # the header goes in last, as makervm does it
    finally:
        if fh:
            fh.close()
    info = BankInfo(length, total, bs.count, struct.unpack_from('>H', hdr, 0x832)[0], bytes(hdr))
    build_bank.last = info
    return info


def load_template_header(spec):
    """spec: path to a 0x8000-byte plaintext header, or HDD:BANK, or 'new'."""
    if spec in (None, 'new'):
        return make_sdk_header(0)   # CRCs are filled in by build_bank
    if ':' in spec and not os.path.exists(spec):
        hdd, bank = spec.rsplit(':', 1)
        return decrypt(read_at(hdd, bank_offset(int(bank)), PRE_SIZE))
    d = read_at(spec, 0, PRE_SIZE, pad=False)
    if len(d) != PRE_SIZE:
        raise SystemExit(f'{spec}: need 0x8000 bytes')
    return d


def cmd_pack(a):
    d = a.indir
    p = lambda nm: os.path.join(d, nm)
    hdr = read_at(p('sdk_header.bin'), 0, PRE_SIZE)
    entry = Entry(0, read_at(p('entry.bin'), 0, ENTRY_SIZE)) if os.path.exists(p('entry.bin')) else None
    short = entry.length if entry and entry.length < BANK_NO_TPL else None
    pad = read_at(p('padding.bin'), 0, PAD_SIZE) if os.path.exists(p('padding.bin')) else None
    t1 = open(p('tpl1.tpl'), 'rb').read() if os.path.exists(p('tpl1.tpl')) else None
    t2 = open(p('tpl2.tpl'), 'rb').read() if os.path.exists(p('tpl2.tpl')) else None
    if pad is None:
        pad = bytes(PAD_SIZE)
    i = build_bank(a.out, p('disc.iso'), hdr, t1, t2, pad, a.jobs, short, fix_crc=False)
    print(f'packed {a.out} ({i.length:#x} bytes), blocksum {i.blocksum:#010x} / {i.count:#x} blocks')


def write_header_files(prefix, info, name, bank):
    """PREFIX.sdkheader.bin (plain), PREFIX.sdkheader.enc.bin (as on disk), PREFIX.title.bin."""
    with open(prefix + '.sdkheader.bin', 'wb') as f:
        f.write(info.header)
    with open(prefix + '.sdkheader.enc.bin', 'wb') as f:
        f.write(encrypt(info.header))
    paths = [prefix + '.sdkheader.bin', prefix + '.sdkheader.enc.bin']
    if name:
        with open(prefix + '.title.bin', 'wb') as f:
            f.write(make_title_sector(name, bank, info.blocksum, info.count, length_has_tpl(info.length)))
        paths.append(prefix + '.title.bin')
    return paths


def print_bank_info(i, name=None, bank=None):
    print(f'  SDK header: data CRC {i.data_crc:#06x}, header CRC {struct.unpack_from(">H", i.header, 0x82E)[0]:#06x}')
    print(f'  title sector: block sum {i.blocksum:#010x}, block count {i.count:#x}'
          + (f', name "{name}", bank {bank}' if name else ''))


def cmd_build(a):
    hdr = load_template_header(a.header)
    t1, t2 = _tpl_arg(a.tpl1, 'box', a), _tpl_arg(a.tpl2, 'rating', a)
    pad = os.urandom(PAD_SIZE) if a.random_pad else None
    describe_disc(DiscView(a.iso), '')
    i = build_bank(a.out, a.iso, hdr, t1, t2, pad, a.jobs, data_crc=int(a.checksum, 0) if a.checksum else None,
                   dual_layer=a.dual_layer)
    print(f'built {a.out} ({i.length:#x} bytes = {i.count:#x} blocks)')
    print_bank_info(i, a.name, a.bank)
    if a.name:
        prefix = a.out[:-len('.enc.bank')] if a.out.endswith('.enc.bank') else (a.out[:-len('.bank')] if a.out.endswith('.bank') else a.out)
        for pth in write_header_files(prefix, i, a.name, a.bank):
            print(f'  wrote {pth}')


def cmd_header(a):
    """Generate the SDK header and the title sector for a bank, from a plain ISO or a built bank file."""
    src = a.src
    prefix = a.out or os.path.splitext(os.path.basename(src))[0]
    head = read_at(src, 0, 0x20)
    if head[0x18:0x1C] == WII_MAGIC:
        # plain Wii ISO: do the whole bank in memory (nothing written but the header files)
        t1, t2 = _tpl_arg(a.tpl1, 'box', a), _tpl_arg(a.tpl2, 'rating', a)
        pad = read_at(a.padding, 0, PAD_SIZE) if a.padding else None
        hdr = make_sdk_header(0, a.disc_number)
        print(f'{src}: plain Wii image; computing data CRC and block sum (same result as `build` with these options)')
        i = build_bank(None, src, hdr, t1, t2, pad, a.jobs, dual_layer=a.dual_layer)
    else:
        n = os.path.getsize(src)
        hdr = decrypt(read_at(src, 0, PRE_SIZE))
        if hdr[:2] != b'\xff\xff' or n % UNIT:
            raise SystemExit(f'{src}: neither a plain Wii ISO nor an encrypted bank file')
        total, count = block_sum_file(src, jobs=a.jobs)
        print(f'{src}: encrypted bank file; header taken from it')
        i = BankInfo(n, total, count, struct.unpack_from('>H', hdr, 0x832)[0], hdr)
        if a.verify:
            dl = min(DL_DISC_SIZE if n > BANK_STRIDE else DISC_SIZE, n - PRE_SIZE)
            c = [0]
            stream(src, PRE_SIZE, dl, 'dec', lambda d: c.__setitem__(0, _binascii.crc_hqx(d, c[0])), a.jobs, 'verify')
            print(f'  data CRC recomputed: {c[0]:#06x} ' + ('(matches header)' if c[0] == i.data_crc else '(DOES NOT MATCH header)'))
    print_bank_info(i, a.name, a.bank)
    for pth in write_header_files(prefix, i, a.name, a.bank):
        print(f'  wrote {pth}')


def cmd_compare(a):
    """Compare a bank file (encrypted) against the bank stored in an HDD image."""
    e = get_entry(a.hdd, a.bank)
    B = bank_offset(e.n)
    n = os.path.getsize(a.bankfile)
    diffs, pos = [], [0]
    def sink(chunk):
        ref = read_at(a.hdd, B + pos[0], len(chunk))
        if chunk != ref:
            for i in range(0, len(chunk), 0x8000):
                if chunk[i:i + 0x8000] != ref[i:i + 0x8000]:
                    diffs.append(pos[0] + i)
        pos[0] += len(chunk)
    stream(a.bankfile, 0, n, 'copy', sink, 1, 'compare')
    report_diffs(diffs, n)


def report_diffs(diffs, n):
    if not diffs:
        print(f'IDENTICAL ({n:#x} bytes)')
        return
    dl = n > BANK_STRIDE
    regions = ((('sdk header', 0, PRE_SIZE), ('disc', PRE_SIZE, PAD_OFF), ('padding', PAD_OFF, TPL1_OFF),
                ('tpl1', TPL1_OFF, TPL2_OFF), ('tpl2', TPL2_OFF, BANK_TPL)) if not dl else
               (('sdk header', 0, PRE_SIZE), ('disc', PRE_SIZE, PRE_SIZE + DL_DISC_SIZE),
                ('padding', PRE_SIZE + DL_DISC_SIZE, BANK_DL), ('filler', BANK_DL, DL_TPL1_OFF),
                ('tpl1', DL_TPL1_OFF, DL_TPL2_OFF), ('tpl2', DL_TPL2_OFF, BANK_DL_TPL)))

    def region(o):
        for nm, lo, hi in regions:
            if lo <= o < hi:
                return nm
        return '?'
    from collections import Counter
    c = Counter(region(o) for o in diffs)
    print(f'{len(diffs)} differing 0x8000 blocks: {dict(c)}; first at {diffs[0]:#x}')


def cmd_roundtrip(a):
    """Decrypt then re-encrypt a bank in memory and check it matches the original bytes."""
    e = get_entry(a.hdd, a.bank)
    B = bank_offset(e.n)
    chunks = [(a.hdd, B + i, min(CHUNK, e.length - i)) for i in range(0, e.length, CHUNK)]
    prog = Progress(e.length, 'roundtrip')
    bad = []
    with mp.Pool(a.jobs or jobs_default()) as pool:
        for off, n, ok in pool.imap(_rt_work, chunks):
            if not ok:
                bad.append(off - B)
            prog.add(n)
    print(f'bank {e.n} {e.name}: ' + ('decrypt->encrypt is byte-exact over the whole bank' if not bad
                                      else f'MISMATCH at {[hex(x) for x in bad[:5]]}'))


def _rt_work(job):
    path, off, n = job
    d = read_at(path, off, n)
    return off, n, encrypt(decrypt(d)) == d


def cmd_write(a):
    """Write an encrypted bank file into an HDD image or device and update the table."""
    if not a.yes:
        raise SystemExit('write modifies the HDD image in place. Work on a copy, then re-run with --yes.')
    n = os.path.getsize(a.bankfile)
    if n % UNIT:
        raise SystemExit('bank file length must be a multiple of 0x20000')
    if n > 2 * BANK_STRIDE:
        raise SystemExit('bank file is larger than two bank slots')
    table = bytearray(read_at(a.hdd, 0, TABLE_SIZE))
    cur = Entry(a.slot, table[a.slot * ENTRY_SIZE:(a.slot + 1) * ENTRY_SIZE])
    if cur.used and not a.force:
        raise SystemExit(f'slot {a.slot} holds "{cur.name}". Use --force to overwrite it.')
    dual = n > BANK_STRIDE
    if dual:
        if a.slot + 1 > MAX_ENTRIES:
            raise SystemExit('no slot after this one for the second layer')
        nxt = Entry(a.slot + 1, table[(a.slot + 1) * ENTRY_SIZE:(a.slot + 2) * ENTRY_SIZE])
        if nxt.used and not a.force:
            raise SystemExit(f'dual-layer bank needs slot {a.slot + 1} too, but it holds "{nxt.name}". '
                             'Use --force to overwrite it (its title sector will be cleared).')
        need = bank_offset(a.slot) + n
        if os.path.isfile(a.hdd) and os.path.getsize(a.hdd) < need:
            print(f'note: image grows to {need:#x} bytes; a real drive must be at least that big')
    if a.template_entry:
        th, tb = a.template_entry.rsplit(':', 1)
        tmpl = bytearray(read_at(th, int(tb) * ENTRY_SIZE, ENTRY_SIZE))
    else:
        used = [e for e in read_table(a.hdd) if e.used and e.n != 1]
        if not used:
            raise SystemExit('no template entry found; pass --template-entry HDD:BANK')
        tmpl = bytearray(used[0].raw)
    name = a.name if a.name.startswith('SES:') else 'SES:' + a.name
    total, count = block_sum_file(a.bankfile, jobs=a.jobs)
    tmpl = bytearray(make_title_sector(name, a.slot, total, count, length_has_tpl(n), bytes(tmpl)))
    B = bank_offset(a.slot)
    with open(a.hdd, 'r+b') as hdd:
        hdd.seek(B)
        with open(a.bankfile, 'rb') as src:
            prog = Progress(n, 'write')
            while True:
                d = src.read(CHUNK)
                if not d:
                    break
                hdd.write(d)
                prog.add(len(d))
        hdd.seek(a.slot * ENTRY_SIZE)
        hdd.write(tmpl)
        if dual:
            # A dual-layer bank covers TWO title sectors: N gets the new entry, N+1 must be
            # cleared so the menu doesn't list a bank there and nothing is written over layer 2.
            hdd.seek((a.slot + 1) * ENTRY_SIZE)
            hdd.write(bytes(ENTRY_SIZE))
            print(f'dual-layer: cleared title sector {a.slot + 1} (second slot of this bank)')
    print(f'wrote {a.bankfile} to slot {a.slot} at {B:#x} and updated the table entry ("{name}", blocksum {total:#010x}, {count:#x} blocks)')


# ---------------------------------------------------------------- TPL (menu images)
#
# Both TPLs on the HDD are single-image GX TPLs in RGBA8 (format 6), fully opaque:
#   TPL1  box art     256x256, 8 mip levels (256..2), box-filtered, wrap REPEAT,
#                     min filter LIN_MIP_LIN (5), mag LINEAR, max LOD 7 -> 0x555C0 bytes
#                     (identical layout to files/BOX_*.tpl). Nintendo squashed the whole
#                     wrap-around cover (back + spine + front) into the square.
#   TPL2  rating      854x480 (16:9 screen, stored 856 wide), no mips, wrap CLAMP,
#                     filters LINEAR -> 0x191440 bytes. On the SES disks this is the
#                     ESRB rating card.

TPL_KINDS = {
    #        size        mips  wrap  minf magf
    'box':    ((256, 256), 8,   1,    5,   1),
    'rating': ((854, 480), 1,   0,    1,   1),
}


def _need_np():
    if _np is None:
        raise SystemExit('TPL functions need numpy (pip install numpy)')
    return _np


def rgba8_encode(px):
    """px: HxWx4 uint8 RGBA -> GX RGBA8 tiled bytes (W, H padded to multiples of 4)."""
    np = _need_np()
    h, w = px.shape[:2]
    H, W = (h + 3) & ~3, (w + 3) & ~3
    if (H, W) != (h, w):
        p = np.zeros((H, W, 4), np.uint8)
        p[:h, :w] = px
        px = p
    t = px.reshape(H // 4, 4, W // 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(H // 4, W // 4, 16, 4)
    ar = t[..., [3, 0]].reshape(H // 4, W // 4, 32)
    gb = t[..., [1, 2]].reshape(H // 4, W // 4, 32)
    return np.concatenate([ar, gb], -1).tobytes()


def rgba8_decode(data, w, h):
    np = _need_np()
    H, W = (h + 3) & ~3, (w + 3) & ~3
    t = np.frombuffer(data[:W * H * 4], np.uint8).reshape(H // 4, W // 4, 64)
    ar = t[..., :32].reshape(H // 4, W // 4, 16, 2)
    gb = t[..., 32:].reshape(H // 4, W // 4, 16, 2)
    px = np.stack([ar[..., 1], gb[..., 0], gb[..., 1], ar[..., 0]], -1)
    return px.reshape(H // 4, W // 4, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(H, W, 4)[:h, :w]


def build_tpl(px, mips=1, wrap=1, minf=1, magf=1):
    """One-image RGBA8 TPL. Mip levels are made with a 2x2 box filter, like Nintendo's."""
    np = _need_np()
    h, w = px.shape[:2]
    hdr = struct.pack('>III', 0x0020AF30, 1, 0xC) + struct.pack('>II', 0x14, 0)
    hdr += struct.pack('>HHII', h, w, 6, 0x40)
    hdr += struct.pack('>IIIIfBBBB', wrap, wrap, minf, magf, 0.0, 0, 0, mips - 1, 0)
    hdr += bytes(0x40 - len(hdr))
    # Each mip level is the rounded average of a 2^i x 2^i block of level 0 (not chained),
    # which reproduces Nintendo's box-art TPLs byte for byte.
    body = b''
    for i in range(mips):
        k = 1 << i
        if k == 1:
            lvl = px
        else:
            s = px.reshape(h // k, k, w // k, k, 4).astype(np.uint32).sum((1, 3))
            lvl = ((s + (k * k) // 2) // (k * k)).astype(np.uint8)
        body += rgba8_encode(lvl)
    return hdr + body


def parse_tpl(data):
    magic, n, tbl = struct.unpack_from('>III', data, 0)
    if magic != 0x0020AF30 or n < 1:
        raise SystemExit('not a TPL')
    io = struct.unpack_from('>I', data, tbl)[0]
    h, w, fmt, doff = struct.unpack_from('>HHII', data, io)
    maxlod = data[io + 34]
    return w, h, fmt, doff, maxlod + 1


def image_to_px(path, size, fit, background):
    np = _need_np()
    try:
        from PIL import Image
    except ImportError:
        raise SystemExit('making TPLs from images needs Pillow (pip install pillow)')
    im = Image.open(path).convert('RGBA')
    if fit == 'stretch':
        im = im.resize(size, Image.LANCZOS)
    else:
        scale = min(size[0] / im.width, size[1] / im.height)
        sm = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
        canvas = Image.new('RGBA', size, background)
        canvas.alpha_composite(sm, ((size[0] - sm.width) // 2, (size[1] - sm.height) // 2))
        im = canvas
    bg = Image.new('RGBA', size, background)   # flatten: the originals are fully opaque
    bg.alpha_composite(im)
    return np.asarray(bg, dtype=np.uint8).copy()


def make_tpl_from_image(path, kind, fit=None, background='white'):
    size, mips, wrap, minf, magf = TPL_KINDS[kind]
    fit = fit or ('stretch' if kind == 'box' else 'fit')
    return build_tpl(image_to_px(path, size, fit, background), mips, wrap, minf, magf)


def tpl_sectors(tpl1, tpl2):
    """Plaintext TPL1/TPL2 -> the encrypted 0x220000-byte TPL area of a bank."""
    out = b''
    for data, size in ((tpl1, TPL1_SIZE), (tpl2, TPL2_SIZE)):
        data = data or b''
        if len(data) > size:
            raise SystemExit(f'TPL is {len(data):#x} bytes, its slot holds {size:#x}')
        out += encrypt(data + bytes(size - len(data)))
    return out


def _tpl_arg(spec, kind, a):
    """A .tpl file, an image file (converted), or HDD:BANK (copied from an existing bank)."""
    if spec is None:
        return None
    if ':' in spec and not os.path.exists(spec):
        hdd, bank = spec.rsplit(':', 1)
        e = get_entry(hdd, int(bank))
        if not e.has_tpl:
            raise SystemExit(f'{spec} has no TPLs')
        o, n = (e.tpl_off, TPL1_SIZE) if kind == 'box' else (e.tpl_off + TPL1_SIZE, TPL2_SIZE)
        return decrypt(read_at(hdd, bank_offset(e.n) + o, n))
    with open(spec, 'rb') as f:
        head = f.read(4)
    if head == TPL_MAGIC:
        return open(spec, 'rb').read()
    return make_tpl_from_image(spec, kind, getattr(a, 'fit', None), getattr(a, 'background', 'white'))


def cmd_tpl_make(a):
    data = make_tpl_from_image(a.image, a.kind, a.fit, a.background)
    with open(a.out, 'wb') as f:
        f.write(data)
    w, h, *_ = parse_tpl(data)
    print(f'{a.out}: {w}x{h} RGBA8 {a.kind} TPL, {len(data):#x} bytes')


def cmd_tpl_decode(a):
    from PIL import Image
    data = open(a.tpl, 'rb').read()
    w, h, fmt, doff, mips = parse_tpl(data)
    if fmt != 6:
        raise SystemExit(f'only RGBA8 (format 6) is supported, this is format {fmt}')
    Image.fromarray(rgba8_decode(data[doff:], w, h), 'RGBA').save(a.out)
    print(f'{a.out}: {w}x{h} ({mips} mip level{"s" if mips > 1 else ""} in the TPL)')


def cmd_tpl_extract(a):
    e = get_entry(a.hdd, a.bank)
    if not e.has_tpl:
        raise SystemExit(f'bank {e.n} has no TPLs (length {e.units:#x} units)')
    B = bank_offset(e.n)
    os.makedirs(a.outdir, exist_ok=True)
    for nm, o, n in (('tpl1_box', e.tpl_off, TPL1_SIZE), ('tpl2_rating', e.tpl_off + TPL1_SIZE, TPL2_SIZE)):
        d = decrypt(read_at(a.hdd, B + o, n))
        w, h, fmt, doff, mips = parse_tpl(d)
        size = doff + sum(((max(w >> i, 1) + 3) & ~3) * ((max(h >> i, 1) + 3) & ~3) * 4 for i in range(mips))
        p = os.path.join(a.outdir, f'bank{e.n:02d}_{nm}')
        with open(p + '.tpl', 'wb') as f:
            f.write(d[:size])
        if a.png:
            from PIL import Image
            Image.fromarray(rgba8_decode(d[doff:], w, h), 'RGBA').save(p + '.png')
        print(f'{p}.tpl ({w}x{h}, {size:#x} bytes)' + (' + .png' if a.png else ''))


def cmd_tpl_sectors(a):
    area = tpl_sectors(_tpl_arg(a.tpl1, 'box', a), _tpl_arg(a.tpl2, 'rating', a))
    with open(a.out, 'wb') as f:
        f.write(area)
    print(f'{a.out}: encrypted TPL area, {len(area):#x} bytes (goes at bank + {TPL1_OFF:#x}, or + {DL_TPL1_OFF:#x} on a dual-layer bank, '
          f'with zero filler from + {BANK_DL:#x})')


def cmd_tpl_write(a):
    """Add or replace the TPLs of a bank that is already on the HDD."""
    if not a.yes:
        raise SystemExit('tpl-write modifies the HDD image in place. Work on a copy, then re-run with --yes.')
    e = get_entry(a.hdd, a.bank)
    if e.length < BANK_NO_TPL:
        raise SystemExit(f'bank {e.n} is a short (menu) bank; it has no room for TPLs')
    t1, t2 = _tpl_arg(a.tpl1, 'box', a), _tpl_arg(a.tpl2, 'rating', a)
    B = bank_offset(e.n)
    T_old = e.tpl_off
    if e.has_tpl:   # keep whichever TPL was not given (read from where they are now)
        t1 = t1 if t1 is not None else decrypt(read_at(a.hdd, B + T_old, TPL1_SIZE))
        t2 = t2 if t2 is not None else decrypt(read_at(a.hdd, B + T_old + TPL1_SIZE, TPL2_SIZE))
    area = tpl_sectors(t1, t2)
    entry = bytearray(e.raw)
    if not e.is_dl or e.length == BANK_DL_TPL:
        # same place as before: swap the old TPL area's block CRCs for the new ones
        T, fill = T_old, 0
        old_tail_sum = BlockSummer().feed(read_at(a.hdd, B + T, TPL_AREA)).total if e.has_tpl else 0
    else:
        # dual-layer bank without TPLs, or with the old (wrong) layout: everything after the
        # padding becomes zero filler up to slot N+1's TPL offsets, then the TPL area.
        if e.length not in (BANK_DL, BANK_DL_TPL_OLD):
            raise SystemExit(f'bank {e.n}: unexpected dual-layer length {e.length:#x}; expected '
                             f'{BANK_DL:#x}, {BANK_DL_TPL_OLD:#x} or {BANK_DL_TPL:#x}')
        nxt = read_table(a.hdd)[e.n]          # entry N+1
        if nxt.used:
            raise SystemExit(f'slot {e.n + 1} holds "{nxt.name}"; a dual-layer bank needs it free')
        T, fill = DL_TPL1_OFF, DL_FILL_SIZE
        old_tail_sum = (BlockSummer().feed(read_at(a.hdd, B + BANK_DL, e.length - BANK_DL)).total
                        if e.length > BANK_DL else 0)
        if e.legacy_dl_tpl:
            print(f'moving TPLs from the old dual-layer position +{BANK_DL:#x} to +{DL_TPL1_OFF:#x}')
    new_len = T + TPL_AREA
    new_tail_sum = (BlockSummer().feed_zero_blocks(fill // UNIT).total + BlockSummer().feed(area).total) & 0xFFFFFFFF
    new_sum = (e.blocksum - old_tail_sum + new_tail_sum) & 0xFFFFFFFF
    if e.blocksum:
        struct.pack_into('<I', entry, 0x4C, new_sum)
    struct.pack_into('<I', entry, 0x50, new_len // UNIT)
    entry[0x57] |= 0x08
    with open(a.hdd, 'r+b') as f:
        if fill:
            f.seek(B + BANK_DL)
            z = bytes(CHUNK)
            left = fill
            while left:
                n = min(left, CHUNK)
                f.write(z[:n])
                left -= n
        f.seek(B + T)
        f.write(area)
        f.seek(e.n * ENTRY_SIZE)
        f.write(entry)
    print(f'wrote TPLs to bank {e.n} ({e.name}) at +{T:#x}; table length {new_len // UNIT:#x} units, flags {entry[0x57]:#x}')


def cmd_blocksum(a):
    """Compute the table +0x4C block sum of an HDD bank (and check it) or of a bank file."""
    if ':' in a.target and not os.path.exists(a.target):
        hdd, bank = a.target.rsplit(':', 1)
        e = get_entry(hdd, int(bank))
        total, count = block_sum_file(hdd, bank_offset(e.n), e.length, a.jobs)
        ok = total == e.blocksum and count == e.units
        print(f'bank {e.n} {e.name}: computed {total:#010x}/{count:#x}, table {e.blocksum:#010x}/{e.units:#x} -> '
              + ('MATCH' if ok else 'MISMATCH'))
    else:
        total, count = block_sum_file(a.target, jobs=a.jobs)
        print(f'{a.target}: blocksum {total:#010x}, {count:#x} blocks (table +0x4C / +0x50)')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-j', '--jobs', type=int, default=None, help='parallel crypto workers (default: CPU count, max 8)')
    sp = ap.add_subparsers(dest='cmd', required=True)

    p = sp.add_parser('list', help='list the bank table'); p.add_argument('hdd'); p.set_defaults(f=cmd_list)
    p = sp.add_parser('info', help='decode table entry, SDK header, disc and partitions')
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.set_defaults(f=cmd_info)
    p = sp.add_parser('extract', help='decrypted disc image only (exactly 0x118240000 bytes)')
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.add_argument('out', nargs='?'); p.set_defaults(f=cmd_extract)
    p = sp.add_parser('rawextract', help='encrypted bank as stored: SDK header + disc + padding (--full adds TPLs)')
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.add_argument('out', nargs='?')
    p.add_argument('--full', action='store_true', help='whole table length, including the TPL area')
    p.set_defaults(f=cmd_rawextract)
    p = sp.add_parser('decrypt', help='decrypt any encrypted bank file'); p.add_argument('src'); p.add_argument('dst'); p.set_defaults(f=cmd_decrypt)
    p = sp.add_parser('encrypt', help='encrypt (recrypt) any plaintext bank file'); p.add_argument('src'); p.add_argument('dst'); p.set_defaults(f=cmd_encrypt)
    p = sp.add_parser('unpack', help='decrypt a bank into entry/sdk_header/disc/padding/tpl files')
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.add_argument('outdir'); p.set_defaults(f=cmd_unpack)
    p = sp.add_parser('pack', help='re-encrypt an unpacked directory into an on-disk bank file')
    p.add_argument('indir'); p.add_argument('out'); p.set_defaults(f=cmd_pack)
    p = sp.add_parser('build', help='make an on-disk bank from a debug-signed Wii ISO')
    p.add_argument('iso'); p.add_argument('out')
    p.add_argument('--header', default='new', help="SDK header: 'new' (rvthtool-style, checksum 0), a 0x8000 file, or HDD:BANK")
    p.add_argument('--checksum', help='force the u16 at SDK header 0x832 (e.g. 0x44df)')
    p.add_argument('--tpl1', help='box art: .tpl, image, or HDD:BANK')
    p.add_argument('--tpl2', help='rating screen: .tpl, image, or HDD:BANK')
    p.add_argument('--random-pad', action='store_true', help='random padding like the originals (default: zeros)')
    p.add_argument('--dual-layer', action='store_true', help='treat the ISO as dual-layer even if it is short (scrubbed)')
    p.add_argument('--name', help='menu name: also write OUT.sdkheader.bin, OUT.sdkheader.enc.bin and OUT.title.bin')
    p.add_argument('--bank', type=int, default=0, help='bank number to record in the title sector (+0x60)')
    p.set_defaults(f=cmd_build)
    p = sp.add_parser('header', help='generate the SDK header + title sector for a bank (from a plain ISO or a bank file)')
    p.add_argument('src', help='plain Wii ISO (debug-signed), or an encrypted .bank file')
    p.add_argument('--name', help='menu name for the title sector, e.g. "Wii Sports 1.0" (SES: is added)')
    p.add_argument('--bank', type=int, default=0, help='bank number for title +0x60')
    p.add_argument('-o', '--out', help='output prefix (default: source file name)')
    p.add_argument('--tpl1', help='ISO input: box art (.tpl, image or HDD:BANK), must match what you build with')
    p.add_argument('--tpl2', help='ISO input: rating screen (.tpl, image or HDD:BANK)')
    p.add_argument('--padding', help='ISO input: 0x18000-byte padding file (default zeros, as `build`)')
    p.add_argument('--disc-number', type=int, default=1, help='SDK header 0x844 (default 1)')
    p.add_argument('--dual-layer', action='store_true', help='ISO input: dual-layer even if short (scrubbed)')
    p.add_argument('--verify', action='store_true', help='bank input: recompute the data CRC from the file')
    p.add_argument('--fit', choices=('stretch', 'fit')); p.add_argument('--background', default='white')
    p.set_defaults(f=cmd_header)
    p = sp.add_parser('compare', help='compare an encrypted bank file with the bank in an HDD image')
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.add_argument('bankfile'); p.set_defaults(f=cmd_compare)
    p = sp.add_parser('roundtrip', help='prove decrypt->encrypt reproduces a bank byte-for-byte (writes nothing)')
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.set_defaults(f=cmd_roundtrip)
    p = sp.add_parser('write', help='write a bank file into an HDD image/device slot and update the table')
    p.add_argument('hdd'); p.add_argument('slot', type=int); p.add_argument('bankfile')
    p.add_argument('--name', required=True, help='menu name, e.g. "Wii Sports 1.0"')
    p.add_argument('--template-entry', help='HDD:BANK to copy unknown table fields from (default: first game entry)')
    p.add_argument('--force', action='store_true'); p.add_argument('--yes', action='store_true')
    p.set_defaults(f=cmd_write)

    p = sp.add_parser('blocksum', help='table +0x4C/+0x50 for HDD:BANK (verifies it) or for an encrypted bank file')
    p.add_argument('target'); p.set_defaults(f=cmd_blocksum)

    def img_opts(p):
        p.add_argument('--fit', choices=('stretch', 'fit'),
                       help="'stretch' to fill (default for box art, like Nintendo's) or 'fit' (letterbox, default for rating)")
        p.add_argument('--background', default='white', help='fill colour for letterboxing/transparency (default white)')

    p = sp.add_parser('tpl-make', help='image (PNG/JPG/...) -> TPL in the HDD format')
    p.add_argument('kind', choices=sorted(TPL_KINDS), help='box = 256x256 box art (TPL1), rating = 854x480 screen (TPL2)')
    p.add_argument('image'); p.add_argument('out'); img_opts(p); p.set_defaults(f=cmd_tpl_make)
    p = sp.add_parser('tpl-decode', help='TPL -> PNG'); p.add_argument('tpl'); p.add_argument('out'); p.set_defaults(f=cmd_tpl_decode)
    p = sp.add_parser('tpl-extract', help="save a bank's TPLs (trimmed to their real size)")
    p.add_argument('hdd'); p.add_argument('bank', type=int); p.add_argument('outdir')
    p.add_argument('--png', action='store_true', help='also save PNGs'); p.set_defaults(f=cmd_tpl_extract)
    p = sp.add_parser('tpl-sectors', help='make the encrypted 0x220000-byte TPL area for a bank')
    p.add_argument('out'); p.add_argument('--tpl1', help='box art: .tpl, image, or HDD:BANK')
    p.add_argument('--tpl2', help='rating screen: .tpl, image, or HDD:BANK'); img_opts(p); p.set_defaults(f=cmd_tpl_sectors)
    p = sp.add_parser('tpl-write', help='add/replace the TPLs of a bank already in an HDD image')
    p.add_argument('hdd'); p.add_argument('bank', type=int)
    p.add_argument('--tpl1', help='box art: .tpl, image, or HDD:BANK'); p.add_argument('--tpl2', help='rating screen: .tpl, image, or HDD:BANK')
    p.add_argument('--yes', action='store_true'); img_opts(p); p.set_defaults(f=cmd_tpl_write)

    a = ap.parse_args()
    a.f(a)


if __name__ == '__main__':
    main()
