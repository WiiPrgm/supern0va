"""Board queries and unlocks (build A 0056 handlers; see FORMAT.md "ODEM firmware, traced").

Standalone copies: starlight_usb/info/op64_get_state.py, op2B_read_id32.py, op11_get_bank_count.py,
op6F_read_log_BD4E.py, auth/op13_magic_unlock.py, flows/unlock_tea.py. Keep both in step.
"""
from . import auth

HS_ONLY = {0x2B: "read ID block", 0x6F: "read RAM at 0xBD4E", 0x0C: "read title", 0x1E: "query protection", 0x1B: "TEA unlock", 0x20: "TEA unlock", 0x0D: "TEA unlock", 0x1D: "set token"}
STATE_READY = 6


class DevPortError(RuntimeError):
    pass


def _need_hs(board, op, is_dev_port):
    if is_dev_port and op in HS_ONLY:
        raise DevPortError("%s (0x%02X) only exists on the high-speed port; the board is on the dev port" % (HS_ONLY[op], op))


def hexdump(b, base=0):
    lines = []
    for i in range(0, len(b), 16):
        chunk = b[i:i + 16]
        lines.append("%04X  %-47s  %s" % (base + i, " ".join("%02x" % x for x in chunk),
                                          "".join(chr(x) if 32 <= x < 127 else "." for x in chunk)))
    return "\n".join(lines)


def read_state(board, dev=False):
    """0x64: state byte 0xB280. 6 = ready (needed by mount and title reads)."""
    r = board.ctrl_in(0x64, 0, 0, 1)
    v = r[0]
    return v, ("ready" if v == STATE_READY else "not ready")


def read_status_regs(board, dev=False, build=None):
    """Read-only status bytes: 0x01 mode byte 0xB281 (1), 0x6E low 16 bits of the write accumulator (2; the block
    sum so far during a write). By build (bcdDevice): A/B (or unknown) also 0x65 bytes 0xB73B/0xB73C (2), and A/B
    0x6F (last event, decode_6f); C/D also 0x4E (small-bank count) and 0x52 (small-bank load progress, image / 1 MiB
    area, in percent). C/D have no 0x2D, 0x65, 0x69 or 0x6F (they STALL). All read-only."""
    b = (build or "")[:1]
    mode = board.ctrl_in(0x01, 0, 0, 1)[0]
    acc = int.from_bytes(bytes(board.ctrl_in(0x6E, 0, 0, 2)), "little")
    out = {"mode": mode, "accumulator": acc}
    if b not in ("C", "D"):
        try:
            r65 = bytes(board.ctrl_in(0x65, 0, 0, 2))
            out["b73b"], out["b73c"] = r65[0], r65[1]
        except Exception:
            if b in ("A", "B"):
                raise                      # A/B always have 0x65; unknown firmware may not
    if b in ("A", "B") and not dev:
        out["event"] = int.from_bytes(bytes(board.ctrl_in(0x6F, 0, 0, 4)), "little")
    elif b in ("C", "D") and not dev:
        out["small_banks"] = board.ctrl_in(0x4E, 0, 0, 1)[0]
        out["small_progress"] = (board.ctrl_in(0x52, 0, 0, 1)[0], board.ctrl_in(0x52, 0, 1, 1)[0])
    return out


def decode_6f(v):
    """A/B 0x6F (0xBD4E): the last value either path wrote. Each title-sector read stores the title's block count
    (+0x50), and the dongle handshake stores its step: 1-3, 4 = handshake passed (dongle flag set), 0x70/0x80 +
    flag = its other exits (0x24942 / 0x249CA). 0 = nothing since power-on."""
    if v == 0:
        return "nothing recorded since power-on"
    if 1 <= v <= 4:
        return "dongle handshake step %d%s" % (v, " (passed: dongle flag set)" if v == 4 else "")
    if v in (0x70, 0x71, 0x80, 0x81):
        return "dongle handshake exit 0x%02X (flag %d)" % (v & 0xF0, v & 1)
    return "block count of the last title read: 0x%X (%s)" % (
        v, "menu-size" if v <= 0x2000 else "dual-layer" if v > 0xF000 else "single-layer")


def read_bank_count(board, dev=False):
    """0x11: bank count 0xB492 (valid banks are below this)."""
    return board.ctrl_in(0x11, 0, 0, 1)[0]


def read_id_block(board, dev=False):
    """0x2B: the 32-byte NOR ID block at 0x4000 (serial area; bytes 0x1E/0x1F are flags)."""
    _need_hs(board, 0x2B, dev)
    b = board.ctrl_in(0x2B, 0, 0, 0x20)
    runs, cur = [], ""
    for x in b:
        if 32 <= x < 127:
            cur += chr(x)
        else:
            if len(cur) >= 4:
                runs.append(cur)
            cur = ""
    if len(cur) >= 4:
        runs.append(cur)
    return {"raw": b, "text": runs[0] if runs else None,
            "flag_401E": b[0x1E] if len(b) > 0x1E else None,   # 03 on the Hotel unit
            "flag_401F": b[0x1F] if len(b) > 0x1F else None}   # build C control-seek enable


def read_bd4e(board, dev=False):
    """0x6F: wLength must be exactly 4 (else STALL = errno 32). Returns the 4 bytes at
    0xBD4E, then zeroes the word at 0xBCBA. What fills 0xBD4E is not traced yet."""
    _need_hs(board, 0x6F, dev)
    return bytes(board.ctrl_in(0x6F, 0, 0, 4))


def lock(board, dev=False):
    """0x13 with any values other than 0x87FB/0xA207 clears the unlocked flag (FD00.7)."""
    return board.ctrl_in(0x13, 0, 0, 1)[0]


def read_slot_table(board, dev=False):
    """0x03: 4 bytes, one per slot; 0x0F = slot present/idle."""
    return bytes(board.ctrl_in(0x03, 0, 0, 4))


def read_title(board, bank, dev=False):
    """0x0C: first 0x44 bytes of bank's title sector ('SES:' + 64-byte name).
    wLength must be exactly 0x44. The board answers 0x44 ZERO bytes when the bank is
    >= bank count OR when its guard fails (locked, or state != 6), so unlock first."""
    return bytes(board.ctrl_in(0x0C, bank, 0, 0x44))


def query_protection(board, bank, dev=False):
    """0x1E: 1 if the bank's title byte 0x44 (start token) is non-zero. Build C always 0."""
    return board.ctrl_in(0x1E, bank, 0, 1)[0]


def parse_title(t):
    if t[:4] != b"SES:":
        return None
    return t[4:0x44].split(b"\0")[0].decode("latin-1", "replace").strip()


def unlock_magic(board, dev=False):
    """0x13 with wValue 0x87FB, wIndex 0xA207 sets the unlocked flag (works on both ports)."""
    return board.ctrl_in(0x13, 0x87FB, 0xA207, 1)[0]


def unlock_tea(board, dev=False, zero_token=True):
    """TEA challenge-response: 0x0D, 0x1B, 0x0D, 0x20 (status 0 = unlocked).
    A successful unlock leaves the random R in the token buffer 0xBAF0, which makes every
    token-protected bank fail to mount (status 6). zero_token sends 0x1D with 8 zero bytes
    afterwards, since a zero buffer passes any token. Returns (status, R)."""
    _need_hs(board, 0x1B, dev)
    x = __import__("os").urandom(8)
    board.ctrl_out(0x0D, 0, 0, auth.staging_packet(auth.host_to_board(x)))
    c = board.ctrl_in(0x1B, 0, 0, 8)
    R = auth.unlock_recover_R(bytes(c), x)
    board.ctrl_out(0x0D, 0, 0, auth.staging_packet(auth.host_to_board(R)))
    status = board.ctrl_in(0x20, 0, 0, 1)[0]
    if status == 0 and zero_token:
        board.ctrl_out(0x1D, 0, 0, bytes(8))
    return status, R


# ---------------------------------------------------------------- readiness (0x02)
READY = {0: "idle: drive not up yet", 1: "drive ready", 2: "locked", 4: "drive fault",
         5: "error code 1 pending", 6: "error code 2 pending", 7: "error code 3 pending", 8: "error code 5 pending",
         3: "firmware-update mode (boot loader answering, app not running)",
         9: "firmware-update mode (0.76/0.70 updater answering, app not running)"}
UPDATE_MODE = (3, 9)            # never answered by the app (backend/usbflash.py)


def read_ready(board, dev=False):
    """0x02: no guard. 0 idle/drive not up, 1 ready, 2 locked, 4 fault, 5-8 error code pending (reference v2.0)."""
    v = board.ctrl_in(0x02, 0, 0, 1)[0]
    return v, READY.get(v, "unknown (%d)" % v)


# ---------------------------------------------------------------- device authentication (0x1C / 0x29)
def device_auth(board, dev=False):
    """Board proves it holds the Starlight TEA keys. No state change on the board.
    0x1C -> E(R2) (also overwrites staging); 0x0D staging = E_KD(N); 0x29 -> E(D(staging) xor R2).
    Returns (genuine, R2, N, reply)."""
    import os
    _need_hs(board, 0x1B, dev)
    r1 = bytes(board.ctrl_in(0x1C, 0, 0, 8))
    R2 = auth.devauth_recover_R2(r1)
    h, n = auth.devauth_challenge(os.urandom(8))
    board.ctrl_out(0x0D, 0, 0, auth.staging_packet(h))
    r2 = bytes(board.ctrl_in(0x29, 0, 0, 8))
    return auth.devauth_verify(r2, n, R2), R2, n, r2


# ---------------------------------------------------------------- title sector edits (traced in 0056)
CLEAR = {0: "title cleared", 1: "bank number >= bank count", 2: "bank is mounted (eject first)", 3: "board locked or not ready"}


def clear_title(board, bank, dev=False):
    """0x10 (handler 0x22E96): wValue = bank (< bank count), ready guard, not mounted (bank 1 is exempt when
    ID byte 0x401F = 1). Zeroes the 256-byte title buffer and writes it to LBA = bank. Deferred.
    The bank's data is untouched; only its title sector (name, token, block sum/count) is cleared."""
    return board.ctrl_in(0x10, bank, 0, 1)[0]


def write_title_sector(board, bank, title256, dev=False):
    """0x0D staging = the first 256 bytes of a title sector, then 0x5B (handler 0x22C4E) with wValue 0,
    wIndex = LBA = bank: copies staging into the title buffer and writes it to that LBA (deferred).
    NO unlock and NO guard in the firmware, so the caller must validate the title and the bank."""
    if not 1 <= bank <= 254:
        raise ValueError("bank must be 1-254")
    t = bytes(title256[:0x100]).ljust(0x100, b"\0")
    if t[:4] != b"SES:" or t[4] == 0:
        raise ValueError("not a valid title sector (must start with 'SES:' and a name)")
    board.ctrl_out(0x0D, 0, 0, t)
    return board.ctrl_in(0x5B, 0, bank, 1)[0]
