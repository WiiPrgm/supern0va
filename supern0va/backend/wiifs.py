#!/usr/bin/env python3
"""
wiifs.py - extract the game partition's files from a Wii disc, straight from a
Starlight HDD bank (HDD:BANK, decrypted on the fly) or from a plain ISO.

  python3 wiifs.py SESWIIFC001443.img:1 menu_out --key debug_common_key.bin
  python3 wiifs.py game.iso out --key debug_common_key.bin [--list]

Writes OUT/sys/{boot.bin,bi2.bin,apploader.img,main.dol,fst.bin} and OUT/files/...
The key file is the 16-byte common key for the disc's signing (debug for SES banks).
"""
import argparse, os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from . import hdd as sl
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def aes_cbc_dec(key, iv, data):
    d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return d.update(data) + d.finalize()


class Partition:
    """Plain view of a Wii partition's data area (0x7C00 bytes per 0x8000 cluster)."""
    def __init__(self, disc, poff, common_key):
        self.disc, self.poff = disc, poff
        tik = disc.read(poff, 0x2A4)
        tid = tik[0x1DC:0x1E4]
        self.title_key = aes_cbc_dec(common_key, tid + bytes(8), tik[0x1BF:0x1CF])
        ph = disc.read(poff, 0x2C0)
        self.data_off = poff + struct.unpack('>I', ph[0x2B8:0x2BC])[0] * 4
        self.data_size = struct.unpack('>I', ph[0x2BC:0x2C0])[0] * 4
        self._cache = {}

    def cluster(self, n):
        c = self._cache.get(n)
        if c is None:
            raw = self.disc.read(self.data_off + n * 0x8000, 0x8000)
            c = aes_cbc_dec(self.title_key, raw[0x3D0:0x3E0], raw[0x400:])
            if len(self._cache) > 64:
                self._cache.clear()
            self._cache[n] = c
        return c

    def read(self, off, n):
        out = bytearray()
        while n:
            ci, co = divmod(off, 0x7C00)
            take = min(n, 0x7C00 - co)
            out += self.cluster(ci)[co:co + take]
            off += take
            n -= take
        return bytes(out)


def dol_size(hdr):
    end = 0x100
    for i in range(18):
        o = struct.unpack('>I', hdr[i * 4:i * 4 + 4])[0]
        s = struct.unpack('>I', hdr[0x90 + i * 4:0x94 + i * 4])[0]
        if o and s:
            end = max(end, o + s)
    return end


def parse_fst(fst):
    n = struct.unpack('>I', fst[8:12])[0]
    strtab = n * 12
    def name(o):
        e = fst.index(b'\0', strtab + o)
        return fst[strtab + o:e].decode('shift_jis', 'replace')
    out, stack = [], [('', n)]       # (path, end index)
    i = 1
    while i < n:
        while stack and i >= stack[-1][1]:
            stack.pop()
        w0, w1, w2 = struct.unpack('>III', fst[i * 12:i * 12 + 12])
        is_dir, nm = w0 >> 24, name(w0 & 0xFFFFFF)
        path = (stack[-1][0] + '/' + nm) if stack else nm
        if is_dir:
            out.append((path.lstrip('/'), None, None))
            stack.append((path, w2))
        else:
            out.append((path.lstrip('/'), w1 * 4, w2))
        i += 1
    return out


def open_disc(spec):
    if ':' in spec and not os.path.exists(spec):
        hdd, bank = spec.rsplit(':', 1)
        return sl.DiscView(hdd, sl.bank_offset(int(bank)) + sl.PRE_SIZE, encrypted=True)
    return sl.DiscView(spec)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src'); ap.add_argument('out', nargs='?')
    ap.add_argument('--key', required=True, help='16-byte common key file')
    ap.add_argument('--list', action='store_true')
    a = ap.parse_args()
    key = open(a.key, 'rb').read(16)
    disc = open_disc(a.src)
    games = [p for p in disc.partitions() if p['type'] == 0]
    if not games:
        raise SystemExit('no game partition')
    P = Partition(disc, games[0]['offset'], key)
    boot = P.read(0, 0x440)
    if boot[0x18:0x1C] != sl.WII_MAGIC:
        raise SystemExit('partition did not decrypt to a Wii boot.bin: wrong common key?')
    dol_off, fst_off, fst_sz = [struct.unpack('>I', boot[o:o + 4])[0] * 4 for o in (0x420, 0x424, 0x428)]
    fst = P.read(fst_off, fst_sz)
    files = parse_fst(fst)
    print(f'{boot[:6].decode()} "{boot[0x20:0x60].split(bytes(1))[0].decode()}": {sum(1 for f in files if f[1] is not None)} files')
    if a.list or not a.out:
        for p, o, s in files:
            print(f'  {p}/' if o is None else f'  {p}  {s}')
        return
    os.makedirs(os.path.join(a.out, 'sys'), exist_ok=True)
    dolh = P.read(dol_off, 0x100)
    apl = P.read(0x2440, 0x20)
    apl_size = 0x20 + struct.unpack('>I', apl[0x14:0x18])[0] + struct.unpack('>I', apl[0x18:0x1C])[0]
    for nm, data in (('boot.bin', boot), ('bi2.bin', P.read(0x440, 0x2000)), ('apploader.img', P.read(0x2440, apl_size)),
                     ('main.dol', P.read(dol_off, dol_size(dolh))), ('fst.bin', fst)):
        open(os.path.join(a.out, 'sys', nm), 'wb').write(data)
    for p, o, s in files:
        dst = os.path.join(a.out, 'files', p)
        if o is None:
            os.makedirs(dst, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, 'wb') as f:
            done = 0
            while done < s:
                n = min(4 << 20, s - done)
                f.write(P.read(o + done, n))
                done += n
    print(f'extracted to {a.out}')


if __name__ == '__main__':
    main()
