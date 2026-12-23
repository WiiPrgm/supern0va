"""Wii partition writer and debug TMD signer, from drivemode102.py (starlight_tools), for the menu builder.
Re-hashes changed clusters (H0/H1/H2/H3), updates the TMD content hash and re-signs the TMD with the debug
Root-CA00000002-CP00000007 key (public, as in rvthtool). Needs the Wii debug common key (not included)."""
import hashlib, os, struct, sys
from ._aes import AES

PART_OFF = 0xF800000           # game partition offset on every SES menu disc
COMMON_KEY_PATH = None         # set by the program; see common_key()


# --- Wii debug (dpki) TMD signer Root-CA00000002-CP00000007, as in rvthtool --
_P = int("ede7d9f1315a89c34a361fb84767b3bb7c51fb7407dd6f97e38fe1b3bb3d1cc2"
         "2849906b8a3ae2735277cda75c5ab2e1d64035ad450f42fd8736958d1096bd25"
         "207d557565a620a8c99def15a06a14f62219c12bad8dc2d57d71e30bdbc6bacc"
         "9d8a651cd21c20e898ef89803c3d544977aa145ec6e8b922e66a68dd4f547d27", 16)
_Q = int("d2bef45dcc5bdd866653039c75611ce419aa1f8ec0bbc6c37084536bcdbd5a63"
         "f620a346ff515d317591c6728cb958ee6c101529f6d69c8cec4c47b883c2f4d6"
         "4e95868c1fb94e77b0d942b5c83b5346f90d33a0be68139eff98f358c4e102b9"
         "0b175c1bc351003d047d85750530ccc4409df1b76d30fead570ce93e0f077c7b", 16)
_N = _P * _Q
_D = pow(0x10001, -1, (_P - 1) * (_Q - 1))
_SHA1_DI = bytes.fromhex("3021300906052b0e03021a05000414")


def rsa_sign_sha1(data):
    h = hashlib.sha1(data).digest()
    t = _SHA1_DI + h
    em = b"\x00\x01" + b"\xff" * (256 - 3 - len(t)) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), _D, _N).to_bytes(256, "big")


def rsa_verify_sha1(sig, data):
    """Wii-style check (as IOS and rvthtool do it): the decrypted signature ends
    with SHA1(data). Nintendo's own SES signatures use random (type 2) padding,
    rvthtool/this tool use PKCS#1 v1.5; both pass."""
    em = pow(int.from_bytes(sig, "big"), 0x10001, _N).to_bytes(256, "big")
    return em[-20:] == hashlib.sha1(data).digest()


class WiiPartitionWriter:
    def __init__(self, f, common_key, part_off=PART_OFF):
        self.f, self.po = f, part_off
        f.seek(part_off)
        hdr = f.read(0x2C0)
        tik = hdr[:0x2A4]
        tid = tik[0x1DC:0x1E4]
        self.tkey = AES.new(common_key, AES.MODE_CBC, tid + bytes(8)).decrypt(tik[0x1BF:0x1CF])
        self.tmd_size, tmd_off = struct.unpack(">II", hdr[0x2A4:0x2AC])
        self.tmd_off = tmd_off * 4
        self.h3_off = struct.unpack(">I", hdr[0x2B4:0x2B8])[0] * 4
        self.data_off = struct.unpack(">I", hdr[0x2B8:0x2BC])[0] * 4
        self.data_size = struct.unpack(">I", hdr[0x2BC:0x2C0])[0] * 4
        self.nclusters = self.data_size // 0x8000

    def _raw(self, c):
        return self.po + self.data_off + c * 0x8000

    def read_cluster(self, c):
        self.f.seek(self._raw(c))
        raw = self.f.read(0x8000)
        hb = AES.new(self.tkey, AES.MODE_CBC, bytes(16)).decrypt(raw[:0x400])
        data = AES.new(self.tkey, AES.MODE_CBC, raw[0x3D0:0x3E0]).decrypt(raw[0x400:])
        return bytearray(hb), bytearray(data)

    def read(self, off, n):
        out = bytearray()
        while n:
            c, o = divmod(off, 0x7C00)
            k = min(n, 0x7C00 - o)
            out += self.read_cluster(c)[1][o:o + k]
            off += k
            n -= k
        return bytes(out)

    def rewrite_group(self, g, patch):
        """patch(cluster_index, data_bytearray) edits plain data in place."""
        first = g * 64
        cl = list(range(first, min(first + 64, self.nclusters)))
        hbs, datas = [], []
        for c in cl:
            hb, d = self.read_cluster(c)
            patch(c, d)
            hbs.append(hb)
            datas.append(d)
        h0 = []
        for d in datas:
            h0.append(b"".join(hashlib.sha1(d[i:i + 0x400]).digest() for i in range(0, 0x7C00, 0x400)))
        h1 = []
        for sg in range(0, len(cl), 8):
            h1.append(b"".join(hashlib.sha1(h0[j]).digest() for j in range(sg, min(sg + 8, len(cl)))).ljust(0xA0, b"\0"))
        h2 = b"".join(hashlib.sha1(t).digest() for t in h1).ljust(0xA0, b"\0")
        for i, c in enumerate(cl):
            hb = hbs[i]
            hb[0x000:0x26C] = h0[i]
            hb[0x280:0x320] = h1[i // 8]
            hb[0x340:0x3E0] = h2
            ehb = AES.new(self.tkey, AES.MODE_CBC, bytes(16)).encrypt(bytes(hb))
            edata = AES.new(self.tkey, AES.MODE_CBC, ehb[0x3D0:0x3E0]).encrypt(bytes(datas[i]))
            self.f.seek(self._raw(c))
            self.f.write(ehb + edata)
        return hashlib.sha1(h2).digest()

    def write_ranges(self, ranges):
        """ranges: list of (data_offset, bytes). Rebuilds hashes, H3, TMD."""
        byc = {}
        for off, data in ranges:
            pos = 0
            while pos < len(data):
                c, o = divmod(off + pos, 0x7C00)
                k = min(len(data) - pos, 0x7C00 - o)
                byc.setdefault(c, []).append((o, data[pos:pos + k]))
                pos += k
        if max(byc) >= self.nclusters:
            sys.exit("write past the end of the partition (cluster %d >= %d)" % (max(byc), self.nclusters))
        groups = sorted({c // 64 for c in byc})

        def patch(c, d):
            for o, b in byc.get(c, ()):
                d[o:o + len(b)] = b
        self.f.seek(self.po + self.h3_off)
        h3 = bytearray(self.f.read(0x18000))
        for g in groups:
            h3[g * 20:g * 20 + 20] = self.rewrite_group(g, patch)
        self.f.seek(self.po + self.h3_off)
        self.f.write(h3)
        # TMD: content 0 hash = SHA1(H3), then re-sign (debug CP00000007)
        self.f.seek(self.po + self.tmd_off)
        tmd = bytearray(self.f.read(self.tmd_size))
        issuer = tmd[0x140:0x180].split(b"\0")[0]
        if issuer != b"Root-CA00000002-CP00000007":
            sys.exit("TMD issuer is %r, expected the debug CP00000007" % issuer)
        tmd[0x1E4 + 0x10:0x1E4 + 0x24] = hashlib.sha1(bytes(h3)).digest()
        tmd[4:0x104] = rsa_sign_sha1(bytes(tmd[0x140:]))
        self.f.seek(self.po + self.tmd_off)
        self.f.write(tmd)
        return groups


def common_key():
    """The 16-byte Wii debug common key, from COMMON_KEY_PATH or debug_common_key.bin next to the program."""
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [COMMON_KEY_PATH] + [os.path.join(here, *([".."] * k), "debug_common_key.bin") for k in (2, 3)]
    for p in cands:
        if p and os.path.isfile(p):
            k = open(p, "rb").read()
            if len(k) == 16:
                return k
            sys.exit("%s is %d bytes; a common key is 16 bytes" % (p, len(k)))
    sys.exit("the Wii debug common key is needed (debug_common_key.bin, 16 bytes; not included with the program)")
