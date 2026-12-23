"""Retail -> debug re-signing, done on the fly while a plain ISO is scrambled into a .grvl (no rvthtool).

A Wii partition's data is encrypted with its title key; the common key only wraps that title key in the ticket.
So only the partition headers change, and no data or hashes do. Per retail partition:
  ticket  title key unwrapped with the retail common key, re-wrapped with the debug common key (IV = title ID);
          issuer -> Root-CA00000002-XS00000006, common-key index -> 0, re-signed (debug XS00000006)
  TMD     issuer -> Root-CA00000002-CP00000007, re-signed (debug CP00000007); content hashes untouched
  certs   chain replaced with the debug CA00000002 + CP00000007 + XS00000006 certificates
The retail update partition (system update, retail IOS) is zeroed and dropped from the partition table, as
retail2starlight.py did after rvthtool. The debug signing keys are the public ones rvthtool also carries.
The result is checked: the re-wrapped title key must decrypt the partition's first cluster to matching H0 hashes,
which also proves the retail common key was right.
build_patches() returns [(disc offset, bytes or zero-length int)] for hdd.build_bank(patches=...).
"""
import hashlib, os, struct
from . import hdd, wiidisc
from ._aes import AES
from .write import Abort

RETAIL_ISSUERS = (b"Root-CA00000001-XS00000003", b"Root-CA00000001-CP00000004")
DEBUG_XS = b"Root-CA00000002-XS00000006"
DEBUG_CP = b"Root-CA00000002-CP00000007"

# debug XS00000006 (ticket signer), public, as in rvthtool
_XS_P = int("ff00379671e193fb2a90edc7465b7be2fd0309e5c5a3ae2f4f014b035d933605e8f02f8af7e51a2e2ea59b0679b890985405"
            "cfdf6aebbb714feb164a7d25a6a9ef8e7687e4c7c86354f4c36d0e7e0fc519bd9d9d71503eba47ef0003f8b8b90a6f40028d"
            "71963fa2d3b39c8cca094d0f7b14dea401d5f1cb7eba56265aa6c09b", 16)
_XS_Q = int("cca6fd18a4fefc1cb1fab537380ebd87b0c3d65ff4cb46ef0d521faa66fb96e2d7df606632364f9706ad3a948c4e68924fbf"
            "d8a7128ddc1f2dd7c093d7f97c76165b0d4c4e02f628b9e168829e506bae64fa24a5cbe320e26964815c528d5d6409d02ac8"
            "b2edc59d3eed6252b5569ca2bd107a5b6d008faa964f5fc367ead70f", 16)
_XS_N = _XS_P * _XS_Q
_XS_D = pow(0x10001, -1, (_XS_P - 1) * (_XS_Q - 1))
_SHA1_DI = bytes.fromhex("3021300906052b0e03021a05000414")

CERTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "debug_certs.bin")


def sign_xs(data):
    t = _SHA1_DI + hashlib.sha1(data).digest()
    em = b"\x00\x01" + b"\xff" * (256 - 3 - len(t)) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), _XS_D, _XS_N).to_bytes(256, "big")


def verify_xs(sig, data):
    return pow(int.from_bytes(sig, "big"), 0x10001, _XS_N).to_bytes(256, "big")[-20:] == hashlib.sha1(data).digest()


def debug_chain():
    """CA00000002 + CP00000007 + XS00000006 certificates (0xA00 bytes), from an SES disc's partition header."""
    c = open(CERTS, "rb").read()
    out, o = b"", 0
    while o < len(c):
        st = struct.unpack(">I", c[o:o + 4])[0]
        so = (4 + {0x10000: 0x200, 0x10001: 0x100, 0x10002: 0x3C}[st] + 0x3F) & ~0x3F
        kt = struct.unpack(">I", c[o + so + 0x40:o + so + 0x44])[0]
        name = c[o + so + 0x44:o + so + 0x84].split(b"\0")[0]
        ln = so + 0x88 + {0: 0x200 + 4 + 0x34, 1: 0x100 + 4 + 0x34, 2: 0x78}[kt]
        if name in (b"CA00000002", b"CP00000007", b"XS00000006"):
            out += c[o:o + ln]
        o += ln
    if len(out) != 0xA00:
        raise Abort("bundled debug certificates are damaged (0x%X bytes)" % len(out))
    return out


def load_key(path, what):
    if not path or not os.path.isfile(path):
        raise Abort("the %s common key is needed (16-byte file; not included with the program)" % what)
    k = open(path, "rb").read()
    if len(k) != 16:
        raise Abort("%s is %d bytes; a common key is 16 bytes" % (path, len(k)))
    return k


def find_key(names):
    """First existing file of NAMES next to the program or one folder up."""
    here = os.path.dirname(os.path.abspath(__file__))
    for k in (2, 3):
        for n in names:
            p = os.path.abspath(os.path.join(here, *([".."] * k), n))
            if os.path.isfile(p):
                return p
    return None


RETAIL_KEY_NAMES = ("retail_common_key.bin", "common_key.bin", "common-key.bin", "ckey.bin")
DEBUG_KEY_NAMES = ("debug_common_key.bin",)


def _ptable(parts):
    """0x40000 partition table (0x20 group header + entries) for PARTS, as bytes (0x100)."""
    hdr, body, pos = bytearray(0x20), bytearray(), 0x40020
    for g in range(4):
        ps = [p for p in parts if p["group"] == g]
        if ps:
            struct.pack_into(">II", hdr, g * 8, len(ps), pos >> 2)
            for p in ps:
                body += struct.pack(">II", p["offset"] >> 2, p["type"])
            pos += len(ps) * 8
    return bytes(hdr + body).ljust(0x100, b"\0")


def build_patches(iso, retail_key, debug_key, log=print):
    """Patches that turn retail-signed ISO into a debug-signed one. Raises Abort on anything unexpected."""
    view = hdd.DiscView(iso)
    parts = view.partitions()
    patches, kept = [], []
    chain = debug_chain()
    for p in parts:
        po = p["offset"]
        ph = bytearray(view.read(po, 0x2C0))
        issuer = bytes(ph[0x140:0x180]).split(b"\0")[0]
        if issuer.startswith(b"Root-CA00000002"):
            kept.append(p)
            continue
        if issuer != RETAIL_ISSUERS[0]:
            raise Abort("partition at 0x%X has an unknown ticket issuer %r" % (po, issuer.decode("latin-1")))
        if p["type"] == 1:                                       # retail system update: drop it
            lo, hi = po, p["data_off"] + p["data_size"]
            patches.append((lo, hi - lo))
            log("[resign] retail update partition 0x%X-0x%X zeroed and dropped" % (lo, hi))
            continue
        if ph[0x1F1] != 0:
            raise Abort("partition at 0x%X uses common key %d (%s); only the normal retail key is supported" % (
                po, ph[0x1F1], "Korean" if ph[0x1F1] == 1 else "unknown"))
        tid = bytes(ph[0x1DC:0x1E4])
        tkey = AES.new(retail_key, AES.MODE_CBC, tid + bytes(8)).decrypt(bytes(ph[0x1BF:0x1CF]))
        # check the key against the first cluster before changing anything
        raw = view.read(p["data_off"], 0x8000)
        hb = AES.new(tkey, AES.MODE_CBC, bytes(16)).decrypt(raw[:0x400])
        data = AES.new(tkey, AES.MODE_CBC, raw[0x3D0:0x3E0]).decrypt(raw[0x400:0x800])
        if hashlib.sha1(data).digest() != hb[:20]:
            raise Abort("the retail common key doesn't decrypt this disc (partition at 0x%X): wrong key file?" % po)
        # ticket
        tik = bytearray(ph[:0x2A4])
        tik[0x140:0x180] = DEBUG_XS.ljust(0x40, b"\0")
        tik[0x1BF:0x1CF] = AES.new(debug_key, AES.MODE_CBC, tid + bytes(8)).encrypt(tkey)
        tik[0x1F1] = 0
        tik[0x104:0x140] = bytes(0x3C)
        tik[4:0x104] = sign_xs(bytes(tik[0x140:]))
        patches.append((po, bytes(tik)))
        # TMD
        tmd_size, tmd_off = struct.unpack(">I", ph[0x2A4:0x2A8])[0], struct.unpack(">I", ph[0x2A8:0x2AC])[0] * 4
        tmd = bytearray(view.read(po + tmd_off, tmd_size))
        if bytes(tmd[0x140:0x180]).split(b"\0")[0] != RETAIL_ISSUERS[1]:
            raise Abort("partition at 0x%X: unexpected TMD issuer %r" % (po, bytes(tmd[0x140:0x180]).split(b"\0")[0]))
        tmd[0x140:0x180] = DEBUG_CP.ljust(0x40, b"\0")
        tmd[0x104:0x140] = bytes(0x3C)
        tmd[4:0x104] = wiidisc.rsa_sign_sha1(bytes(tmd[0x140:]))
        patches.append((po + tmd_off, bytes(tmd)))
        # certificate chain
        c_size, c_off = struct.unpack(">I", ph[0x2AC:0x2B0])[0], struct.unpack(">I", ph[0x2B0:0x2B4])[0] * 4
        if c_size < len(chain):
            raise Abort("partition at 0x%X: certificate area is 0x%X bytes, too small for the debug chain" % (po, c_size))
        patches.append((po + 0x2AC, struct.pack(">I", len(chain))))
        patches.append((po + c_off, chain + bytes(c_size - len(chain))))
        kept.append(p)
        log("[resign] partition at 0x%X (type %d, %s): ticket and TMD re-signed with the debug keys, IOS%d" % (
            po, p["type"], tid.hex(), p["ios"]))
    if not any(p["type"] == 0 for p in kept):
        raise Abort("no game partition left")
    if len(kept) != len(parts):
        patches.append((0x40000, _ptable(kept)))
    return patches


apply_patches = hdd.apply_patches
