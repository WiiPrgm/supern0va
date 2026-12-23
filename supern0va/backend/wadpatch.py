"""Menu patch: let channel (WAD) entries launch any title type, not only 00010001.

Stock 1.01 / 3.00 menus build a WAD entry's title ID as 0x00010001 << 32 | name[3..6] (`lis r4,1; addi r4,r4,1`),
so only downloaded channels (Homebrew Channel, WiiWare) can be launched. The patch rewrites that block so the
character after the 4-letter code picks the type when it's a digit:
    WADHAAA2_PhotoChannel  -> 00010002-HAAA (system channel)
    WADLULZ1_Homebrew      -> 00010001-LULZ
    WADWDME_x              -> 00010001-WDME (no digit: as before, so old configs keep working)
    WADxxxx8_...           -> 00010008-xxxx (hidden titles)
Same number of entries, same BOX_<name>.tpl lookup; only the title ID changes.
"""
import struct

# start of the WAD block (after the WAD flag is set) and its branch to the common tail, per menu
SITES = {
    "1.01": (0x80009F48, 0x8000A034, 0x8000A068),
    "3.00": (0x80009F70, 0x8000A05C, 0x8000A090),
}
ORIG_HEAD = bytes.fromhex("38a00000" "3c800001" "38840001")     # li r5,0 ; lis r4,1 ; addi r4,r4,1


def _d(op, rd, ra, imm):
    return (op << 26) | (rd << 21) | (ra << 16) | (imm & 0xFFFF)


def _x(rs, ra, rb, xo):
    return (31 << 26) | (rs << 21) | (ra << 16) | (rb << 11) | (xo << 1)


def _slwi(ra, rs, n):
    return (21 << 26) | (rs << 21) | (ra << 16) | (n << 11) | (0 << 6) | ((31 - n) << 1)


def code(start, target):
    lbz = lambda rd, d, ra: _d(34, rd, ra, d)
    addi = lambda rd, ra, v: _d(14, rd, ra, v)
    ins = [
        lbz(4, 7, 30),                    # r4 = name[7]
        addi(4, 4, -0x30),                # '0'..'9' -> 0..9
        _d(10, 0, 4, 9),                  # cmplwi r4, 9
        (16 << 26) | (4 << 21) | (1 << 16) | 8,   # ble +8  (skip the default)
        addi(4, 0, 1),                    # not a digit: 1 (as the stock menu)
        _d(25, 4, 4, 1),                  # oris r4, r4, 1      -> 0x0001000X
        lbz(5, 3, 30), _slwi(5, 5, 24),
        lbz(0, 4, 30), _slwi(0, 0, 16), _x(5, 5, 0, 444),
        lbz(0, 5, 30), _slwi(0, 0, 8), _x(5, 5, 0, 444),
        lbz(0, 6, 30), _x(5, 5, 0, 444),  # r5 = name[3..6]
        _d(32, 0, 31, 0),                 # lwz r0, 0(r31)      entry count
        _d(7, 0, 0, 0x218),               # mulli r0, r0, 0x218
        (31 << 26) | (3 << 21) | (31 << 16) | (0 << 11) | (266 << 1),   # add r3, r31, r0
        _d(36, 4, 3, 0x10),               # stw r4, 0x10(r3)
        _d(36, 5, 3, 0x14),               # stw r5, 0x14(r3)
    ]
    end = start + 4 * len(ins)
    ins.append((18 << 26) | ((target - end) & 0x3FFFFFC))   # b target
    return b"".join(struct.pack(">I", i) for i in ins)


def dol_file_offset(dolh, addr):
    off = struct.unpack(">18I", dolh[0:72]); adr = struct.unpack(">18I", dolh[72:144]); sz = struct.unpack(">18I", dolh[144:216])
    for i in range(18):
        if sz[i] and adr[i] <= addr < adr[i] + sz[i]:
            return off[i] + addr - adr[i]
    raise ValueError("0x%08X is not in the DOL" % addr)


def patch_for(version, dol):
    """(offset in main.dol, new bytes). Checks the stock instructions are where expected."""
    if version not in SITES:
        raise ValueError("menu %s has no channel entries to patch" % version)
    start, branch, target = SITES[version]
    fo = dol_file_offset(dol, start)
    if dol[fo:fo + 12] != ORIG_HEAD:
        raise ValueError("main.dol isn't the stock %s menu (no 00010001 title-ID code at 0x%08X)" % (version, start))
    b = struct.unpack(">I", dol[dol_file_offset(dol, branch):dol_file_offset(dol, branch) + 4])[0]
    if b >> 26 != 18 or branch + ((b & 0x3FFFFFC) ^ 0x2000000) - 0x2000000 != target:
        raise ValueError("main.dol: unexpected code at 0x%08X" % branch)
    new = code(start, target)
    if start + len(new) > branch + 4:
        raise ValueError("patch too long")
    return fo, new
