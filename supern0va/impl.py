"""Registers the implemented actions. Each function gets the MainWindow as ctx."""
import os
from .backend import connect as bconnect, usb as busb, board as bb, flash as bflash
from .jobs import run_job


def _board(win):
    st = win.state
    if not st.connected or st.board is None:
        raise RuntimeError("not connected: click Connect first")
    return st.board, bool(st.port_info and st.port_info["is_dev_port"])


USB_RETRY_S, READY_TIMEOUT_S, ERROR_GRACE_S = 30, 60, 10


def _later(ms, fn):
    from PySide6.QtCore import QTimer
    QTimer.singleShot(ms, fn)


def board_connect(win, _t0=None):
    """Find the board (retrying for up to 30 s, e.g. right after power-on), then wait for 0x02 = ready
    before reading the bank count and the games list."""
    import time
    st = win.state
    if st.board is not None and st.board.dev is not None:      # refresh: release the old handle
        try:
            import usb.util
            usb.util.dispose_resources(st.board.dev)
        except Exception:
            pass
    t0 = _t0 or time.monotonic()
    boards = bconnect.find_boards()
    if not boards:
        st.connected, st.board, st.port, st.port_info = False, None, None, None
        waited = time.monotonic() - t0
        if waited < USB_RETRY_S:
            st.banner = "Waiting for the board on USB… (%d s)" % waited
            win.set_unit("Waiting for the board…", "Looking for USB 1398:000A / 1398:0051", connected=False)
            win.refresh_pages()
            _later(2000, lambda: _safe(win, board_connect, win, t0))
            return None
        st.banner = ("No Starlight board found on USB after %d s. Check the USB cable and power, and on Linux the "
                     "udev rule (or run with sudo). Then click Connect." % USB_RETRY_S)
        win.set_unit("No board found", "Looked for USB 1398:000A and 1398:0051", connected=False)
        win.log("[connect] no Starlight board found (1398:000A high-speed or 1398:0051 dev port)")
        win.refresh_pages()
        return None
    for b in boards:
        win.log("[connect] found " + bconnect.summary(b))
    b = boards[0]
    if len(boards) > 1:
        win.log("[connect] more than one found; using the first (%s)" % b["port"])
    board = busb.Board(pid=b["pid"], timeout=15000)    # deferred drive commands can take ~15 s
    board.trace = lambda m: win.log("[usb] " + m)
    st.connected, st.board, st.port, st.port_info = True, board, b["port"], b
    st.unit = b["serial"] or b["product"] or "Starlight board"
    st.firmware = ("%s · build %s" % (b["firmware"], b["build"])) if b["firmware"] else "bcdDevice 0x%04X" % b["bcd"]
    line2 = "%s (1398:%04X)" % (b["port"].capitalize(), b["pid"])
    if b["firmware"]:
        line2 += "\nFirmware " + st.firmware
    if b["is_dev_port"]:
        line2 += "\nNo TEA; limited commands"
    win.set_unit(st.unit, line2, connected=None)
    win.connect_btn.setText("Initializing…")
    win.log("[connect] connected on the " + b["port"] + "; waiting for the board to report ready (0x02)")
    st.ready_last = None
    _wait_ready(win, time.monotonic(), None)
    return b


def _safe(win, fn, *a):
    try:
        fn(*a)
    except Exception as e:
        win.log("[error] %s: %s" % (fn.__name__, e))
        win.state.banner = "Error: %s" % e
        win.connect_btn.setText("Connect")
        win.refresh_pages()


def _wait_ready(win, t0, err_since):
    """Poll 0x02 every 0.5 s. 1 = ready (then 0x64 must be 6), 2 = locked (unlock), 4 = fault,
    5-8 = error pending (stop after 10 s), 0 = drive not up (keep waiting, 60 s max)."""
    import time
    st = win.state
    if not st.connected or st.board is None:
        return
    try:
        v, txt = bb.read_ready(st.board, bool(st.port_info and st.port_info["is_dev_port"]))
    except Exception as e:
        win.log("[ready] 0x02 failed: %s" % e)
        st.banner = "Couldn't read the board's ready status (0x02): %s. Click 'Connected / click to refresh'." % e
        win.connect_btn.setText("Connected\nclick to refresh")
        win.refresh_pages()
        return
    waited = time.monotonic() - t0
    st.ready_text = "%d (%s)" % (v, txt)
    if v != st.ready_last:
        win.log("[ready] 0x02 -> %d: %s (after %.1f s)" % (v, txt, waited))
        st.ready_last = v
    again = lambda: _later(500, lambda: _wait_ready(win, t0, err_since))
    if v == 1:
        s, _ = bb.read_state(st.board)
        if s != bb.STATE_READY and waited < READY_TIMEOUT_S:
            st.banner = "Initializing… drive ready, waiting for the board state (0x64 = %d, need 6) (%d s)" % (s, waited)
            win.refresh_pages(); again(); return
        st.banner = None
        win.connect_btn.setText("Connected\nclick to refresh")
        _after_ready(win)
        return
    if v == 2:
        win.log("[ready] board is locked: unlocking with 0x13")
        board_unlock_magic(win)
        again(); return
    if v == 4:
        st.banner = ("Drive fault (0x02 = 4). Check that the hard drive is connected and powered, "
                     "then click 'Connected / click to refresh'.")
        win.connect_btn.setText("Connected\nclick to refresh")
        win.refresh_pages(); return
    if 5 <= v <= 8:
        err_since = err_since or time.monotonic()
        if time.monotonic() - err_since > ERROR_GRACE_S:
            st.banner = "The board reports %s (0x02 = %d) and it hasn't cleared. Power-cycle the unit, then refresh." % (txt, v)
            win.connect_btn.setText("Connected\nclick to refresh")
            win.refresh_pages(); return
    if waited >= READY_TIMEOUT_S:
        st.banner = ("The board didn't report ready within %d s (last 0x02 = %s). Click 'Connected / click to refresh' "
                     "to try again." % (READY_TIMEOUT_S, st.ready_text))
        win.connect_btn.setText("Connected\nclick to refresh")
        win.refresh_pages(); return
    st.banner = "Initializing… %s (%d s)" % (txt, waited)
    win.refresh_pages()
    again()


def _after_ready(win):
    b = win.state.port_info
    steps = [board_state, board_bank_count, board_slot_table]
    if not b["is_dev_port"]:
        steps += [board_id_block, bank_refresh]
    for fn in steps:
        try:
            fn(win, quiet=True)
        except Exception as e:
            win.log("[connect] %s failed: %s" % (fn.__name__, e))
    win.refresh_pages()


def board_state(win, quiet=False):
    brd, dev = _board(win)
    v, txt = bb.read_state(brd, dev)
    win.state.board_state = "Ready" if v == bb.STATE_READY else "Not ready (%d)" % v
    win.log("[state] 0x64 -> %d (%s)" % (v, txt))
    if not quiet:
        win.refresh_pages()
    return v


def board_bank_count(win, quiet=False):
    brd, dev = _board(win)
    n = bb.read_bank_count(brd, dev)
    win.state.bank_count = n
    win.log("[bank count] 0x11 -> %d banks (0x%02X)%s" % (n, n, "  (0 = drive not found / not ready)" if n == 0 else ""))
    if not quiet:
        win.refresh_pages()
    return n


def board_id_block(win, quiet=False):
    brd, dev = _board(win)
    r = bb.read_id_block(brd, dev)
    win.state.id_block = r
    win.log("[id block] 0x2B, 32 bytes:\n" + bb.hexdump(r["raw"]) +
            "\n  text: %s   byte 0x1E (0x401E): %s   byte 0x1F (0x401F): %s" %
            (r["text"] or "-", "%02X" % r["flag_401E"], "%02X" % r["flag_401F"]))
    if not quiet:
        win.refresh_pages()
    return r


def board_read_bd4e(win):
    brd, dev = _board(win)
    data = bb.read_bd4e(brd, dev)
    win.state.board_log = data
    win.log("[ram 0xBD4E] 0x6F -> %s (LE %d, BE %d). The board zeroes 0xBCBA after this read." %
            (data.hex(" "), int.from_bytes(data, "little"), int.from_bytes(data, "big")))
    win.refresh_pages()
    return data


def board_lock(win):
    brd, dev = _board(win)
    r = bb.lock(brd, dev)
    win.state.unlocked = "no (locked)"
    win.log("[lock] 0x13 0000/0000 -> %d: unlocked flag cleared" % r)
    win.refresh_pages()
    return r


def board_slot_table(win, quiet=False):
    brd, dev = _board(win)
    t = bb.read_slot_table(brd, dev)
    win.state.slot_table = t
    wii = t[0] == 0x0F
    win.state.slots_text = "Present" if wii else "Not detected"
    win.log("[wii] 0x03 -> %s (slot 0 = Wii %s; slots 1-3 unused)" % (t.hex(" "), "present" if wii else "NOT detected"))
    if not quiet:
        win.refresh_pages()
    return t


def bank_refresh(win, quiet=False):
    """List installed games: unlock (0x13) if needed, then 0x0C per bank (+0x1E for the token)."""
    brd, dev = _board(win)
    st = win.state
    if st.bank_count is None:
        board_bank_count(win, quiet=True)
    if not (st.unlocked or "").startswith("yes"):
        win.log("[banks] title reads need the board unlocked; sending 0x13 first")
        board_unlock_magic(win)
    if not st.bank_count:
        win.log("[banks] the board reports 0 banks (0x11), so it has not found the hard drive yet. Check the "
                "drive is connected and powered, wait for the board to finish starting, then click "
                "'Connected / click to refresh'.")
        st.banks = []
        if not quiet:
            win.refresh_pages()
        return []
    banks, blank = [], 0
    for n in range(st.bank_count):
        t = bb.read_title(brd, n, dev)
        name = bb.parse_title(t)
        if name is None:
            blank += 1
            continue
        try:
            prot = bb.query_protection(brd, n, dev)
        except Exception:
            prot = None
        banks.append({"bank": n, "title": name, "blocks": "–", "art": "–",
                      "token": {1: "protected", 0: "open"}.get(prot, "?"), "check": "–"})
    st.banks = banks
    st.menu = next((b["title"] for b in banks if b["bank"] == 1), None)
    win.log("[banks] %d installed, %d empty slots (banks 0-%d)" % (len(banks), blank, st.bank_count - 1))
    for b in banks:
        win.log("        bank %2d  %s%s" % (b["bank"], b["title"], "  [token]" if b["token"] == "protected" else ""))
    if not banks:
        win.log("[banks] every title read came back empty: the board may be locked or not ready (state must be 6)")
    if not quiet:
        win.refresh_pages()
    return banks


def board_unlock_magic(win):
    brd, dev = _board(win)
    r = bb.unlock_magic(brd, dev)
    win.state.unlocked = "yes (0x13)" if r == 0 else "reply %d" % r
    win.log("[unlock] 0x13 87FB/A207 -> %d%s" % (r, " (accepted)" if r == 0 else " (unexpected reply)"))
    win.refresh_pages()
    return r


def board_unlock_tea(win):
    brd, dev = _board(win)
    status, R = bb.unlock_tea(brd, dev, zero_token=True)
    if status == 0:
        win.state.unlocked = "yes (TEA)"
        win.log("[unlock TEA] 0x20 -> 0: unlocked. R = %s. Token buffer reset to zeros (0x1D) "
                "so protected banks still mount." % R.hex())
    else:
        win.state.unlocked = "TEA failed (%d)" % status
        win.log("[unlock TEA] 0x20 -> %d: board rejected the response" % status)
    win.refresh_pages()
    return status


def board_dump_flash(win):
    """Ask where to save, test-read the ID page, dump 512 KB with a progress bar, then offer a compare."""
    from PySide6.QtWidgets import QFileDialog, QProgressDialog, QMessageBox, QApplication
    from PySide6.QtCore import Qt
    brd, dev = _board(win)
    if dev:
        raise RuntimeError("0x69 (memory read) only exists on the high-speed port")
    serial = (win.state.id_block or {}).get("text") or "board"
    path, _ = QFileDialog.getSaveFileName(win, "Save flash dump", f"{serial}-NOR-usbdump.bin", "Binary (*.bin);;All files (*)")
    if not path:
        win.log("[flash] cancelled")
        return None
    test = bflash.read_page(brd, 0x4000)                      # first: one page, the ID block
    win.log("[flash] test read of page 0x004000 (ID block):\n" + bb.hexdump(test[:0x40], 0x4000))
    dlg = QProgressDialog("Reading flash over USB…", "Cancel", 0, bflash.FLASH_SIZE, win)
    dlg.setWindowTitle("Dump flash"); dlg.setWindowModality(Qt.WindowModal); dlg.setMinimumDuration(0)
    trace, brd.trace = brd.trace, (lambda m: None)              # 2048 requests: keep them out of the log

    def prog(done, total):
        dlg.setValue(done)
        if done % 0x4000 == 0:
            dlg.setLabelText("Reading flash over USB… 0x%05X / 0x%05X" % (done, total))
        QApplication.processEvents()
    try:
        data = bflash.dump(brd, 0, bflash.FLASH_SIZE, prog, dlg.wasCanceled)
    finally:
        brd.trace = trace
        dlg.close()
    open(path, "wb").write(data)
    win.log("[flash] saved %s: %s (0x%04X-0x%04X not read: chip registers; filled with FF, which is what "
            "the flash holds there)" % (path, bflash.summary(data), bflash.SKIP[0], bflash.SKIP[1] - 1))
    if data == bytes(len(data)) or data == b"\xff" * len(data):
        win.log("[flash] WARNING: the dump is all 0x00 or all 0xFF, so the read probably did not work")
    win.state.flash_dump = path
    if QMessageBox.question(win, "Compare", "Compare the dump with an existing NOR dump file?") == QMessageBox.Yes:
        ref, _ = QFileDialog.getOpenFileName(win, "NOR dump to compare with", "", "Binary (*.bin);;All files (*)")
        if ref:
            other = open(ref, "rb").read()
            diffs = bflash.compare(data, other)
            if not diffs:
                win.log("[flash] identical to %s" % ref)
            else:
                same = len(data) - sum(e - s for s, e in diffs)
                win.log("[flash] compared with %s: %d differing ranges, %d of %d bytes equal" % (ref, len(diffs), same, len(data)))
                for s, e in diffs[:40]:
                    win.log("        0x%06X-0x%06X (%d bytes)" % (s, e - 1, e - s))
                if len(diffs) > 40:
                    win.log("        … %d more" % (len(diffs) - 40))
    bank_refresh(win, quiet=True)                               # 0x69 overwrote the title buffer
    win.refresh_pages()
    return path


# ---------------------------------------------------------------- write a game
def _write_page(win):
    from .pages.write import WritePage
    return next(p for p in win.pages if isinstance(p, WritePage))


def _art(pg):
    """(tpl1, tpl2) when the page asks for art, else (None, None)."""
    from .backend import write as bw
    if not pg.want_art():
        return None, None
    box, rating = pg.art.text().strip(), pg.rating.text().strip()
    if not box and not rating:
        raise RuntimeError("tick off 'Append box art' or choose a box art image / TPL")
    return bw.load_art(box, "box"), bw.load_art(rating, "rating")


def write_build_bank(win, then_write=False):
    from PySide6.QtWidgets import QFileDialog
    from .backend import write as bw
    pg = _write_page(win)
    src = pg.iso.text().strip()
    if not pg.info:
        raise RuntimeError("choose a source first: " + pg.kind.text() if pg.kind.text() not in ("", "–") else "choose a source first")
    name = pg.title_edit.text().strip()
    if not name:
        raise RuntimeError("enter a title")
    tpl1, tpl2 = _art(pg)
    art = tpl1 is not None or tpl2 is not None
    bank = pg.bank.value()
    if pg.info["kind"] == "bank" and not art:
        out = src                                     # only the .irvl is made
    else:
        base = os.path.splitext(src)[0]
        if base.endswith(".enc"):
            base = base[:-4]
        out, _ = QFileDialog.getSaveFileName(win, "Save .grvl", base + (" (art)" if art else "") + ".grvl",
                                             "Starlight bank (*.grvl);;All files (*)")
        if not out:
            return None
        if not out.lower().endswith(".grvl"):
            out += ".grvl"
        if os.path.abspath(out) == os.path.abspath(src):
            raise RuntimeError("choose a different file name: the source would be overwritten")

    def work(job):
        return bw.build(src, out, name, bank, tpl1, tpl2, log=job.message.emit,
                        progress=lambda d, t, l: job.progress.emit(d, t, l))

    def done(res):
        grvl, irvl, _ = res
        pg.built, pg.built_art = grvl, art or bool(pg.info.get("has_tpl") and grvl == src)
        pg.bankfile.setText("%s\n%s" % (grvl, irvl))
        win.log("[build] done: %s + %s" % (grvl, os.path.basename(irvl)))
        if then_write:
            write_write_bank(win)
    run_job(win, "Building", work, done)
    return out


def write_write_bank(win):
    from PySide6.QtWidgets import QInputDialog
    from .backend import write as bw
    brd, dev = _board(win)
    if dev:
        raise RuntimeError("writing needs the high-speed port")
    pg = _write_page(win)
    if not pg.info:
        raise RuntimeError("choose a source first")
    want_art = pg.want_art()
    wrap = pg.info["kind"] in ("enc_disc", "enc_nopad") and not pg.built
    ready = pg.built and (pg.built_art == want_art or (not want_art and pg.built == pg.iso.text().strip()))
    if not wrap and not ready:
        win.log("[write] no matching .grvl yet: building it first")
        return write_build_bank(win, then_write=True)
    bank, name = pg.bank.value(), pg.title_edit.text().strip()
    if not name:
        raise RuntimeError("enter a title")
    st = win.state
    if st.bank_count is not None and bank >= st.bank_count:
        raise RuntimeError("bank %d is out of range: this board has %d banks (0-%d)" % (bank, st.bank_count, st.bank_count - 1))
    if pg.info.get("dual") and st.bank_count is not None and bank + 1 >= st.bank_count:
        raise RuntimeError("a dual-layer game needs banks %d and %d" % (bank, bank + 1))
    current = next((b["title"] for b in st.banks if b["bank"] == bank), None)
    warn = "Bank %d currently holds \"%s\".\n\n" % (bank, current) if current else "Bank %d is empty.\n\n" % bank
    if bank == 1:
        warn += "Bank 1 is the menu the Wii boots into. If what you write there doesn't boot, the unit won't reach a menu until bank 1 is rewritten.\n\n"
    tpl1, tpl2 = _art(pg) if wrap else (None, None)
    bypass = pg.bypass.isChecked()
    if bypass:
        warn += ("Verification bypassed: the block sum and block count are sent as 0, so the board won't check the data, "
                 "and the title sector keeps 0 there. Menu 4.02 won't list the game%s until you restore them with "
                 "Write title… and the .irvl.\n\n" % (", and a dual-layer game won't work" if pg.info.get("dual") else ""))
    gb = (os.path.getsize(pg.built) if pg.built else bw.wrapped_size(pg.info, tpl1 is not None or tpl2 is not None)) / 1e9
    typed, ok = QInputDialog.getText(win, "Write to board",
                                     warn + "This overwrites bank %d with \"%s\" (%.2f GB).\nType the bank number to confirm:"
                                     % (bank, name, gb))
    if not ok or typed.strip() != str(bank):
        win.log("[write] cancelled")
        return None
    path, src, info = pg.built, pg.iso.text().strip(), pg.info

    def work(job):
        trace, brd.trace = brd.trace, job.message.emit
        prog = lambda d, t, l: job.progress.emit(d, t, l)
        try:
            if wrap:
                return bw.write_wrapped(brd, bank, src, info, name, tpl1, tpl2, log=job.message.emit,
                                        progress=prog, cancelled=lambda: job.cancel, bypass=bypass)
            title = bw.title_for_bank_file(path, name, bank, prog)
            return bw.write_to_board(brd, bank, path, title, log=job.message.emit,
                                     progress=prog, cancelled=lambda: job.cancel, bypass=bypass)
        finally:
            brd.trace = trace

    def done(status):
        if status == 0:
            win.log("[write] bank %d written: %s" % (bank, name))
            if bypass:
                win.log("[write] verification was bypassed: bank %d's block sum and count are 0 on the drive. "
                        "To restore them, use Write title… with this game's .irvl." % bank)
        else:
            win.log("[write] the board reported a problem at finish (status %s)" % status)
        bank_refresh(win)
    run_job(win, "Writing bank %d" % bank, work, done)


def write_hdd_extract(win):
    from PySide6.QtWidgets import QFileDialog
    from .backend import write as bw
    pg = _write_page(win)
    img = pg.hdd.text().strip()
    banks = pg.checked_hdd_banks()
    if not img or not pg.hdd_banks:
        raise RuntimeError("choose an HDD image first")
    if not banks:
        raise RuntimeError("tick the banks to extract")
    out = QFileDialog.getExistingDirectory(win, "Folder for the .irvl and .grvl files", os.path.dirname(img))
    if not out:
        return None
    total = sum(b["length"] for b in pg.hdd_banks if b["bank"] in banks)
    free = __import__("shutil").disk_usage(out).free
    if free < total:
        raise RuntimeError("not enough space: %.2f GB needed, %.2f GB free in %s" % (total / 1e9, free / 1e9, out))

    def work(job):
        made, base = [], 0
        for n in banks:
            ln = next(b["length"] for b in pg.hdd_banks if b["bank"] == n)
            made.append(bw.hdd_extract(img, n, out, log=job.message.emit,
                                       progress=lambda d, t, l, b0=base: job.progress.emit(b0 + d, total, l),
                                       cancelled=lambda: job.cancel))
            base += ln
        return made

    def done(made):
        win.log("[hdd] extracted %d bank(s) to %s" % (len(made), out))
    run_job(win, "Extracting from HDD image", work, done)
    return out


# ---------------------------------------------------------------- Wii (slot 0)
MOUNT = {0: "mounted", 1: "bad slot", 2: "bank >= bank count", 3: "mode >= 0x10", 4: "bank has no title (empty)",
         5: "board not ready or locked", 6: "start token mismatch"}   # matches the opcode reference v2.0


def _selected_bank(win):
    from .pages.banks import BanksPage
    pg = next(p for p in win.pages if isinstance(p, BanksPage))
    rows = pg.table.selectionModel().selectedRows()
    return win.state.banks[rows[0].row()] if rows else None


def slot_mount(win, slot=0):
    from PySide6.QtWidgets import QInputDialog
    brd, dev = _board(win)
    st = win.state
    b = _selected_bank(win)
    if b is None:
        if not st.banks:
            raise RuntimeError("no games listed; connect and refresh first")
        items = ["%d  %s" % (x["bank"], x["title"]) for x in st.banks]
        pick, ok = QInputDialog.getItem(win, "Send to Wii", "Game to send to the Wii:", items, 0, False)
        if not ok:
            return None
        b = st.banks[items.index(pick)]
    if not (st.unlocked or "").startswith("yes"):
        board_unlock_magic(win)
    s = brd.ctrl_in(0x04, b["bank"], slot, 1)[0]          # wValue = mode 0 << 8 | bank, wIndex = slot
    win.log("[wii] send bank %d \"%s\" (0x04 slot %d) -> %d: %s" % (b["bank"], b["title"], slot, s, MOUNT.get(s, "?")))
    if s == 6:
        win.log("[wii] protected bank: clearing the host token (0x1D, 8 zero bytes) and retrying")
        brd.ctrl_out(0x1D, 0, 0, bytes(8))
        s = brd.ctrl_in(0x04, b["bank"], slot, 1)[0]
        win.log("[wii] retry -> %d: %s" % (s, MOUNT.get(s, "?")))
    if s == 0:
        st.mounted = b
    win.refresh_pages()
    return s


def slot_unmount(win, slot=0):
    brd, dev = _board(win)
    s = brd.ctrl_in(0x05, 0, slot, 1)[0]
    win.log("[wii] eject (0x05 slot %d) -> %d" % (slot, s))
    win.state.mounted = None
    win.refresh_pages()
    return s


# ---------------------------------------------------------------- verify / delete / write title
def board_verify(win):
    brd, dev = _board(win)
    ok, R2, n, reply = bb.device_auth(brd, dev)
    win.state.genuine = "yes: answered the challenge with the Starlight keys" if ok else "NO: reply did not match"
    win.log("[verify] device authentication (0x1C, 0x0D, 0x29): %s  (R2 %s, N %s, reply %s)"
            % ("genuine board" if ok else "MISMATCH", R2.hex(), n.hex(), reply.hex()))
    win.refresh_pages()
    return ok


def _pick_bank(win, title):
    from PySide6.QtWidgets import QInputDialog
    b = _selected_bank(win)
    if b is None:
        if not win.state.banks:
            raise RuntimeError("no games listed; connect and refresh first")
        items = ["%d  %s" % (x["bank"], x["title"]) for x in win.state.banks]
        pick, ok = QInputDialog.getItem(win, title, "Bank:", items, 0, False)
        if not ok:
            return None
        b = win.state.banks[items.index(pick)]
    return b


def bank_delete(win):
    from PySide6.QtWidgets import QInputDialog
    brd, dev = _board(win)
    b = _pick_bank(win, "Delete bank")
    if b is None:
        return None
    typed, ok = QInputDialog.getText(win, "Delete bank",
        "Clear the title of bank %d \"%s\"?\n\nThe game data stays on the drive, but the bank disappears from "
        "every list and can't be mounted. It can only be brought back with Write title… and that bank's .irvl.\n\n"
        "Type the bank number to confirm:" % (b["bank"], b["title"]))
    if not ok or typed.strip() != str(b["bank"]):
        win.log("[delete] cancelled")
        return None
    s = bb.clear_title(brd, b["bank"], dev)
    win.log("[delete] 0x10 bank %d -> %d: %s" % (b["bank"], s, bb.CLEAR.get(s, "?")))
    if s == 2:
        win.log("[delete] bank %d is mounted: ejecting slot 0 (0x05) and retrying" % b["bank"])
        brd.ctrl_in(0x05, 0, 0, 1)
        win.state.mounted = None
        s = bb.clear_title(brd, b["bank"], dev)
        win.log("[delete] 0x10 bank %d -> %d: %s" % (b["bank"], s, bb.CLEAR.get(s, "?")))
    bank_refresh(win)
    return s


def bank_write_title(win):
    """Write a bank's title sector from a .irvl (or old .title.bin) (0x0D + 0x5B): restore after a cancelled write or a
    delete, or rename/renumber. Name and bank byte can be changed; block sum, count and flags come from the file."""
    import struct
    from PySide6.QtWidgets import QFileDialog, QInputDialog
    from .backend import hdd
    brd, dev = _board(win)
    path, _ = QFileDialog.getOpenFileName(win, "Title sector to write", "", "Title sector (*.irvl *.title.bin *.bin);;All files (*)")
    if not path:
        return None
    t = open(path, "rb").read()
    if len(t) < 0x100 or t[:4] != b"SES:":
        raise RuntimeError("%s is not a title sector (must start with 'SES:')" % path)
    name0 = t[4:0x44].split(b"\0")[0].decode("latin-1")
    bsum, cnt = struct.unpack_from("<II", t, 0x4C)
    sel = _selected_bank(win)
    bank, ok = QInputDialog.getInt(win, "Write title sector", "Bank to write (title sector = LBA):",
                                   sel["bank"] if sel else (t[0x60] or 2), 1, 254)
    if not ok:
        return None
    name, ok = QInputDialog.getText(win, "Write title sector", "Name:", text=name0)
    if not ok or not name.strip():
        return None
    title = hdd.make_title_sector(name.strip(), bank, bsum, cnt, t[0x57] == 0x08, t[:hdd.ENTRY_SIZE].ljust(hdd.ENTRY_SIZE, b"\0"))
    current = next((x["title"] for x in win.state.banks if x["bank"] == bank), None)
    typed, ok = QInputDialog.getText(win, "Write title sector",
        "Write this title sector to bank %d%s?\n\nName: %s\nBlock count: 0x%X   Block sum: 0x%08X   Box art flag: %s\n\n"
        "It must describe the game data really in that bank, or the bank won't mount or play correctly. "
        "The board does no checks on this command.\n\nType the bank number to confirm:"
        % (bank, " (now \"%s\")" % current if current else " (now empty)", name.strip(), cnt, bsum, "yes" if title[0x57] == 8 else "no"))
    if not ok or typed.strip() != str(bank):
        win.log("[title] cancelled")
        return None
    s = bb.write_title_sector(brd, bank, title, dev)
    win.log("[title] 0x0D + 0x5B LBA %d -> %d (%s)" % (bank, s, "written" if s == 0 else "unexpected reply"))
    bank_refresh(win)
    return s


def register(reg):
    reg.implement("board.connect", board_connect)
    reg.implement("board.state", board_state)
    reg.implement("board.bank_count", board_bank_count)
    reg.implement("board.id_block", board_id_block)
    reg.implement("board.read_bd4e", board_read_bd4e)
    reg.implement("board.lock", board_lock)
    reg.implement("board.slot_table", board_slot_table)
    reg.implement("bank.refresh", bank_refresh)
    reg.implement("board.dump_flash", board_dump_flash)
    reg.implement("write.build_bank", write_build_bank)
    reg.implement("write.write_bank", write_write_bank)
    reg.implement("write.hdd_extract", write_hdd_extract)
    reg.implement("slot.mount", slot_mount)
    reg.implement("slot.unmount", slot_unmount)
    reg.implement("board.verify", board_verify)
    reg.implement("bank.delete", bank_delete)
    reg.implement("bank.write_title", bank_write_title)
    reg.implement("board.unlock_magic", board_unlock_magic)
    reg.implement("board.unlock_tea", board_unlock_tea)
