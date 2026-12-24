"""Menu 1.02: the hidden "drive mode" game list (from drivemode102.py, starlight_tools).

1.02 has no config.txt. Its normal list is built into main.dol. Held at boot, R on GameCube controller 1 switches to
"drive mode", which reads a list from the menu disc itself (traced, FORMAT.md "Menus"):
  - database: 0x20000 bytes at game-partition data offset 0xAF000000, 256 records of 512 bytes, stored so that
    the menu's decode (XOR the NG3 tweak for sectors 0-255, then single-DES ENCRYPT with K1) gives the plain records;
  - box art: a 0x555C0-byte box TPL at 0xAF400000 + record * 8 MiB, used as is (no valid TPL -> unknowngame.tpl);
  - rating screens: the disc's ESRB_ files, picked by display position from main.dol's fixed 34-name table;
  - boot: display position x -> bank x + 2.
The builder writes records 0..n-1 in display order, so position = record = bank - 2. Optionally main.dol is patched
so drive mode is always on (the `beq` that skips clearing the "files" flag when R isn't held becomes a nop).
"""
import struct

K1 = bytes.fromhex("92072A6B1C6BE373")
DB_OFF = 0xAF000000
DB_LEN = 0x20000
REC = 0x200
COUNT_OFF = 255 * REC
ART_OFF = 0xAF400000
ART_STRIDE = 0x800000
ART_LEN = 0x555C0
TPL_MAGIC = b"\x00\x20\xaf\x30"
MAX_ENTRIES = 34                 # positions past 33 have no ESRB name: selecting them hangs the menu
ESRB_TABLE = 0x800BC6B0          # 34 x 0xFF names, by display position
BOX_TABLE = 0x800BE890
ALWAYS_SITE = 0x8000D918         # beq 0x8000D924 (skip "files = 0" when R isn't held)
ALWAYS_ORIG = 0x4182000C
NOP = 0x60000000


def _rev8(x):
    x = ((x & 0x55) << 1) | ((x >> 1) & 0x55)
    x = ((x & 0x33) << 2) | ((x >> 2) & 0x33)
    return ((x << 4) | (x >> 4)) & 0xFF


def ng3_tweak_sector(sector):
    s = (0x08247984 ^ sector) & 0x0FFFFFFF
    out = bytearray()
    for _ in range(64):
        o0 = (s >> 7) & 0xFF
        out += bytes((o0, _rev8((s >> 6) & 0x7F) | ((s >> 11) & 1), (s >> 3) & 0xFF,
                      (((s & 7) << 5) | (s >> 23)) & 0xFF,
                      ((((s >> 19) & 0xF) << 4) | (_rev8((s >> 20) & 0xF) >> 4)) & 0xFF,
                      (s >> 15) & 0xFF, o0, (((s & 0x7F) << 1) | (s >> 27)) & 0xFF))
        s = (s >> 1) | (((s ^ (s >> 16)) & 1) << 27)
    return bytes(out)


_KS = None


def keystream():
    global _KS
    if _KS is None:
        _KS = b"".join(ng3_tweak_sector(i) for i in range(DB_LEN // REC))
    return _KS


def _des():
    try:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    except ImportError:
        from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    return Cipher(TripleDES(K1 * 3), modes.ECB())           # K1 K1 K1 = single DES


def _xor(a, b):
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big")


def db_encode(plain):
    """Plain records -> the bytes to store on the disc (the inverse of what 1.02 does)."""
    d = _des().decryptor()
    return _xor(d.update(plain) + d.finalize(), keystream())


def db_decode(stored):
    """What 1.02 does after reading (0x80009784, then 0x8000843C)."""
    e = _des().encryptor()
    return e.update(_xor(stored, keystream())) + e.finalize()


def build_db(names):
    """Plain database: record i = names[i], enabled, sort key i; the menu scans len(names) records."""
    if len(names) > MAX_ENTRIES:
        raise ValueError("menu 1.02 drive mode takes at most %d entries (%d given)" % (MAX_ENTRIES, len(names)))
    db = bytearray(DB_LEN)
    for i, n in enumerate(names):
        o = i * REC
        nm = n.encode("latin-1", "replace")[:31]              # copied into the entry, never drawn
        db[o:o + len(nm)] = nm
        db[o + 0x31] = 1
        db[o + 0x34] = i
    db[COUNT_OFF] = len(names)
    return bytes(db)


def display_order(plain):
    """Records as 1.02 lists them: the enabled ones among the first n, by sort key, ties by record number
    (0x8000E384 pack + 0x8000E628 sort)."""
    n = plain[COUNT_OFF]
    recs = [i for i in range(n) if plain[i * REC + 0x31]]
    return sorted(recs, key=lambda i: (plain[i * REC + 0x34], i))


def _dol_off(dol, addr):
    off = struct.unpack(">18I", dol[0:72]); adr = struct.unpack(">18I", dol[72:144]); sz = struct.unpack(">18I", dol[144:216])
    for i in range(18):
        if sz[i] and adr[i] <= addr < adr[i] + sz[i]:
            return off[i] + addr - adr[i]
    raise ValueError("0x%08X is not in the DOL" % addr)


def tables(dol):
    """(ESRB names, BOX names) by display position, from 1.02's main.dol: 34 each, 0xFF apart."""
    def read(addr):
        o = _dol_off(dol, addr)
        return [dol[o + i * 0xFF:o + i * 0xFF + 0xFF].split(b"\0")[0].decode("latin-1") for i in range(MAX_ENTRIES)]
    return read(ESRB_TABLE), read(BOX_TABLE)


def always_state(dol):
    """'stock', 'patched' or None (not the 1.02 main.dol)."""
    try:
        o = _dol_off(dol, ALWAYS_SITE)
    except ValueError:
        return None
    w = struct.unpack(">I", dol[o:o + 4])[0]
    return {ALWAYS_ORIG: "stock", NOP: "patched"}.get(w)


def always_patch(dol):
    """(offset in main.dol, 4 bytes) that make drive mode the default (no need to hold R)."""
    if always_state(dol) is None:
        raise ValueError("main.dol isn't the stock 1.02 menu (no drive-mode check at 0x%08X)" % ALWAYS_SITE)
    return _dol_off(dol, ALWAYS_SITE), struct.pack(">I", NOP)


def art_slot(tpl):
    """A box TPL padded to the slot size, or ValueError."""
    if tpl[:4] != TPL_MAGIC:
        raise ValueError("not a box-art TPL (the menu checks magic 0020AF30; without it it shows unknowngame.tpl)")
    if len(tpl) > ART_LEN:
        raise ValueError("box TPL is 0x%X bytes; the slot holds 0x%X" % (len(tpl), ART_LEN))
    return tpl + bytes(ART_LEN - len(tpl))
