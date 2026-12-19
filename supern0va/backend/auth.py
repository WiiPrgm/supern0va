#!/usr/bin/env python3
"""
odem_auth.py - host-side maths for the Starlight ODEM board's TEA exchanges
(USB high-speed port 1398:000A). Pure functions, no USB I/O.

Traced from the NOR dumps (see notes/odem_open_items.md):
  * Every build has two TEA routines with different keys, as C166 ADD/ADDC
    immediates. Byte order: v0 = LE32(bytes 0-3), v1 = LE32(bytes 4-7),
    32 rounds, delta 0x9E3779B9 (standard TEA).
        E  = TEA-encrypt with KE   (0056 seg2 0x25676, 1443 0x36D32)
        D  = TEA-decrypt with KD   (0056 seg2 0x25754, 1443 0x36E10)
    Build C (1327/1443) also carries the two inverse routines, with no
    callers: E_KD at 0x36EF2 and D_KE at 0x36FD0 - i.e. the host half.
  * Staging buffer S (first 8 bytes of the 256-byte 0x0D / 0x2A upload;
    0056 0xB758, 1443 0xB9B0).
  * TOKEN = 8-byte buffer 0xBAF0 (1443 0xB998): host token for mount (0x1D),
    and the challenge R of the TEA unlock.
  * DEVR  = 8-byte buffer 0xBAF8 (device-auth nonce, build A/B; moved in C).

Board side (build A 0056, identical logic in every build):
  0x0D/0x2A OUT 0x100   S <- data[0:8] (whole 256 bytes stored)
  0x1B IN 8             S <- D(S); TOKEN <- R (8 random bytes);
                        S <- E(S xor R); flag "challenge" set; reply S
  0x20 IN 1             if !challenge: lock, reply 1
                        S <- D(S); unlocked = (S == TOKEN); reply 0 if
                        unlocked else 1. The challenge flag is NOT cleared.
  0x1D OUT 8            TOKEN <- data (no guard)
  0x1C IN 8             DEVR <- R2 (random); S <- E(R2); flag "dev" set;
                        reply S
  0x29 IN 8             if dev: S <- E(D(S) xor DEVR), clear dev
                        else:   S <- E(random)          ; reply S
  0x04 (mount, build A only) refuses a bank whose title +0x44..+0x4B is
                        non-zero and differs from a non-zero TOKEN (status 6).
"""
import os
import struct

KE = (0x499F6592, 0x0738F1F2, 0xC5E51B59, 0x8E914315)   # board encrypt key
KD = (0x053F1E21, 0xDFCE91E8, 0x32DD6909, 0x254F09D1)   # board decrypt key
DELTA, M = 0x9E3779B9, 0xFFFFFFFF


def tea_encrypt(block, k):
    v0, v1 = struct.unpack("<II", block)
    s = 0
    for _ in range(32):
        s = (s + DELTA) & M
        v0 = (v0 + ((((v1 << 4) & M) + k[0]) ^ ((v1 + s) & M) ^ ((v1 >> 5) + k[1]))) & M
        v1 = (v1 + ((((v0 << 4) & M) + k[2]) ^ ((v0 + s) & M) ^ ((v0 >> 5) + k[3]))) & M
    return struct.pack("<II", v0, v1)


def tea_decrypt(block, k):
    v0, v1 = struct.unpack("<II", block)
    s = (DELTA * 32) & M
    for _ in range(32):
        v1 = (v1 - ((((v0 << 4) & M) + k[2]) ^ ((v0 + s) & M) ^ ((v0 >> 5) + k[3]))) & M
        v0 = (v0 - ((((v1 << 4) & M) + k[0]) ^ ((v1 + s) & M) ^ ((v1 >> 5) + k[1]))) & M
        s = (s - DELTA) & M
    return struct.pack("<II", v0, v1)


def xor8(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


# what the board computes
def board_E(b): return tea_encrypt(b, KE)
def board_D(b): return tea_decrypt(b, KD)
# what the host needs (inverses)
def host_to_board(p): return tea_encrypt(p, KD)        # board_D(host_to_board(p)) == p
def host_from_board(c): return tea_decrypt(c, KE)      # host_from_board(board_E(p)) == p


def staging_packet(first8):
    """256-byte payload for HS 0x0D (or 0x2A); only bytes 0-7 matter here."""
    assert len(first8) == 8
    return bytes(first8) + bytes(0x100 - 8)


# ---- TEA unlock (0x1B / 0x20), full challenge-response ------------------------
def unlock_step1(x=None):
    """Pick X; send staging_packet(result[0]) with 0x0D, then 0x1B IN 8."""
    x = x if x is not None else os.urandom(8)
    return host_to_board(x), x


def unlock_recover_R(reply_1b, x):
    """0x1B reply C = E(X xor R)  ->  R = D_KE(C) xor X."""
    return xor8(host_from_board(reply_1b), x)


def unlock_step2(R):
    """Send staging_packet(result) with 0x0D, then 0x20 IN 1 (expect 0)."""
    return host_to_board(R)


# ---- shortcut: 0x1D writes TOKEN unguarded, and 0x20 never clears the flag ----
def unlock_via_token(token=bytes(8)):
    """After any one 0x1B (to set the challenge flag):
         0x1D OUT token ; 0x0D OUT staging_packet(result) ; 0x20 IN 1 -> 0.
       Needs only KD. With token = 8 zero bytes the TOKEN buffer is also left
       zero, which (build A) lets every protected bank mount."""
    return host_to_board(token)


# ---- device authentication (0x1C / 0x29): host checks the board ----------------
def devauth_recover_R2(reply_1c):
    return host_from_board(reply_1c)


def devauth_challenge(n=None):
    """Send staging_packet(result[0]) with 0x0D, then 0x29 IN 8."""
    n = n if n is not None else os.urandom(8)
    return host_to_board(n), n


def devauth_verify(reply_29, n, R2):
    """Board is genuine iff D_KE(reply) == N xor R2."""
    return host_from_board(reply_29) == xor8(n, R2)


# ---- build C (1.40) Wii-side helpers (control seeks, see notes) ---------------
def c_fpga_record(payload24, key8, header32=bytes(32)):
    """56-byte record for the upload channel; seek 0x10000 decrypts bytes
    0x20-0x37 (D, then xor key8 = buffer 0xB998) into FPGA regs 0x1000B0-C7.
    Bytes 0x00-0x1F are decrypted the same way into scratch and discarded."""
    assert len(payload24) == 24 and len(key8) == 8 and len(header32) == 32
    out = b""
    for blk in (header32[i:i + 8] for i in range(0, 32, 8)):
        out += host_to_board(xor8(blk, key8))
    for blk in (payload24[i:i + 8] for i in range(0, 24, 8)):
        out += host_to_board(xor8(blk, key8))
    return out


def c_upload_read_lengths(data, base=0x10000):
    """FD02.8 upload channel: each DI read below 1 MiB contributes bits 8-15
    of its byte length to the 512-byte ring at 0xB5EC. Avoid length 0x20000
    (that is the bank-select read). Returns one read length per byte."""
    out = []
    for b in data:
        n = base | (b << 8)
        if n == 0x20000:
            n = 0x30000 | (b << 8)
        out.append(n)
    return out


def c_decode_nor_dump(blob, key8):
    """Seek 0x200000 then an offset-0 read returns NOR 0x4100-0x50FF as
    E(P xor key8) per 8 bytes (key8 = buffer 0xB998)."""
    return b"".join(xor8(host_from_board(blob[i:i + 8]), key8) for i in range(0, len(blob), 8))


# ---- self-test against a model of the board built from the disassembly ---------
class BoardModel:
    def __init__(self):
        self.S, self.TOKEN, self.DEVR = bytes(8), bytes(8), bytes(8)
        self.chal = self.dev = self.unlocked = False

    def op_0D(self, data): self.S = bytes(data[:8])
    def op_1D(self, data): self.TOKEN = bytes(data)

    def op_1B(self):
        R = os.urandom(8)
        self.TOKEN = R
        self.S = board_E(xor8(board_D(self.S), R))
        self.chal = True
        return self.S

    def op_20(self):
        if not self.chal:
            self.unlocked = False
            return 1
        self.S = board_D(self.S)
        self.unlocked = self.S == self.TOKEN
        return 0 if self.unlocked else 1

    def op_1C(self):
        self.DEVR = os.urandom(8)
        self.S = board_E(self.DEVR)
        self.dev = True
        return self.S

    def op_29(self):
        if self.dev:
            self.S = board_E(xor8(board_D(self.S), self.DEVR))
            self.dev = False
        else:
            self.S = board_E(os.urandom(8))
        return self.S


def _selftest():
    # 1. known answer: decode_block0.py's observation (TEA-KE decrypt)
    assert tea_decrypt(bytes.fromhex("b38fdce110ec0f69"), KE)[:6] == b"PreUSB"
    # 2. full unlock
    b = BoardModel()
    h, x = unlock_step1()
    b.op_0D(staging_packet(h))
    R = unlock_recover_R(b.op_1B(), x)
    assert R == b.TOKEN
    b.op_0D(staging_packet(unlock_step2(R)))
    assert b.op_20() == 0 and b.unlocked
    # 3. shortcut unlock (needs only KD)
    b = BoardModel()
    b.op_1B()
    b.op_1D(bytes(8))
    b.op_0D(staging_packet(unlock_via_token()))
    assert b.op_20() == 0 and b.unlocked and b.TOKEN == bytes(8)
    # 4. device auth
    b = BoardModel()
    R2 = devauth_recover_R2(b.op_1C())
    h, n = devauth_challenge()
    b.op_0D(staging_packet(h))
    assert devauth_verify(b.op_29(), n, R2)
    # 5. build-C record round trip
    k8, pay = os.urandom(8), os.urandom(24)
    rec = c_fpga_record(pay, k8)
    assert b"".join(xor8(board_D(rec[i:i + 8]), k8) for i in range(32, 56, 8)) == pay
    print("odem_auth self-test: OK")


if __name__ == "__main__":
    _selftest()
