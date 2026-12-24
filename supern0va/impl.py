"""Registers the implemented actions. Each function gets the MainWindow as ctx."""
import os
from .backend import connect as bconnect, usb as busb, board as bb, flash as bflash
from .jobs import run_job


def _board(win):
    st = win.state
    if not st.connected or st.board is None:
        raise RuntimeError("not connected: click Connect first")
    if getattr(st, "flashing", False):
        raise RuntimeError("a firmware update is running: wait for it to finish")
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
    st.update_mode = v if v in bb.UPDATE_MODE else None
    if v in bb.UPDATE_MODE:
        st.banner = ("The board is in firmware-update mode (0x02 = %d): its %s is answering and the app isn't running, "
                     "usually after an interrupted firmware update. Only Board > Flash firmware over USB works now: "
                     "run it again with this unit's image." % (v, "boot loader" if v == 3 else "updater"))
        win.connect_btn.setText("Connected\nclick to refresh")
        win.log("[ready] " + st.banner)
        win.refresh_pages(); return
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


def board_status_regs(win):
    brd, dev = _board(win)
    r = bb.read_status_regs(brd, dev, (win.state.port_info or {}).get("build"))
    win.log("[status] 0x01 mode byte 0x%02X · %s0x6E write accumulator 0x%04X" % (
        r["mode"], "0x65 -> 0x%02X 0x%02X · " % (r["b73b"], r["b73c"]) if "b73b" in r else "", r["accumulator"]))
    if "event" in r:
        win.log("[status] 0x6F -> 0x%08X: %s" % (r["event"], bb.decode_6f(r["event"])))
    if "small_banks" in r:
        win.log("[status] 0x4E small banks: %d%s · 0x52 load progress: image %d%%, 1 MiB area %d%%" % (
            r["small_banks"], " (engine off: needs ID byte 0x401E = 0)" if not r["small_banks"] else "",
            r["small_progress"][0], r["small_progress"][1]))
    return r


def _patch_choice(win, info):
    """Dialog: which patches to apply (dongle on, Send to Wii patches off by default). Returns a dict or None."""
    from PySide6.QtWidgets import QDialog, QVBoxLayout, QCheckBox, QDialogButtonBox, QLabel
    from .backend import nodongle as nd
    dlg = QDialog(win); dlg.setWindowTitle("Patch firmware")
    lay = QVBoxLayout(dlg)
    head = QLabel(nd.describe(info)); head.setWordWrap(True); lay.addWidget(head)
    boxes = {}
    texts = {
        "dongle": "Patch out the dongle check (serves the menu and games without the dongle). %s." % info["note"],
        "sendlock": "Send to Wii lock: a USB mount starts the same ~20-35 s grace period as a game launched from the "
                    "menu, so Send to Wii + RESET on the Wii boots the sent game instead of the Starlight menu.",
        "eject": "Real eject (experimental): Eject (0x05) drops the Wii's disc line until the next mount, so a Wii "
                 "sitting in its own menu sees the disc change.",
    }
    for n in nd.PATCHES:
        cb = QCheckBox(texts[n]); cb.setStyleSheet("QCheckBox { padding: 4px; }")
        stt = info["states"][n]
        cb.setChecked(stt == "patched" or n == "dongle")
        cb.setEnabled(stt == "original")
        if stt != "original":
            cb.setText("%s  [%s]" % (texts[n], "already in the image" if stt == "patched" else stt))
        lab = QLabel(); lab.setWordWrap(True)
        lay.addWidget(cb); boxes[n] = cb
    lay.addWidget(QLabel("Untested on hardware. The original file is never changed."))
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept); bb.rejected.connect(dlg.reject); lay.addWidget(bb)
    dlg.resize(620, 300)
    if dlg.exec() != QDialog.Accepted:
        return None
    return {n: boxes[n].isChecked() for n in nd.PATCHES}


def board_patch_dongle(win):
    """Offline: read a NOR image, identify the build, write a patched copy (dongle check, optional Send to Wii fixes)."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from .backend import nodongle as nd
    start = getattr(win.state, "flash_dump", None) or ""
    src, _ = QFileDialog.getOpenFileName(win, "NOR image to patch (512 KiB)", start, "NOR image (*.bin);;All files (*)")
    if not src:
        return None
    d = open(src, "rb").read()
    info = nd.identify(d)
    win.log("[patch] %s: %s" % (os.path.basename(src), nd.describe(info)))
    if not info["build"]:
        QMessageBox.warning(win, "Patch firmware", "%s\n\nOnly the four known builds (0.70, 0.76, 1.28, 1.40) are "
                            "patched." % nd.describe(info))
        return None
    want = _patch_choice(win, info)
    if want is None:
        return None
    try:
        new, info = nd.patch(d, **want)
    except nd.PatchError as e:
        QMessageBox.warning(win, "Patch firmware", "%s\n\n%s" % (nd.describe(info), e))
        win.log("[patch] not patched: %s" % e)
        return None
    serial_note = ""
    unit = getattr(win.state, "id_block", None)
    if unit and info["serial"] and info["serial"] not in str(unit):
        serial_note = "\n\nWARNING: this image is from %s, not the connected unit." % info["serial"]
    lines = nd.change_lines(info)
    msg = ("Patches: %s.\n\nChanges:\n%s\n\nFlash the copy with a hardware NOR programmer or with Flash firmware over "
           "USB, only to unit %s (the image holds its serial and ID block). Keep the original to flash back. Untested "
           "on hardware.%s\n\nSave the patched copy?" % (
               ", ".join(nd.LABELS[n] for n in info["applied"]) or "conversion only", "\n".join(lines[:24]) +
               ("\n…" if len(lines) > 24 else ""), info["serial"], serial_note))
    if QMessageBox.question(win, "Patch firmware", msg) != QMessageBox.Yes:
        return None
    suffix = "-NODONGLE.bin" if info["applied"] in (["dongle"], []) else "-PATCHED.bin"
    out, _ = QFileDialog.getSaveFileName(win, "Save patched NOR image", os.path.splitext(src)[0] + suffix,
                                         "NOR image (*.bin)")
    if not out:
        return None
    if os.path.abspath(out) == os.path.abspath(src):
        raise RuntimeError("choose a different name: the original must be kept")
    with open(out, "wb") as f:
        f.write(new)
    win.log("[patch] wrote %s (build %s): %s" % (out, info["build"], "; ".join(lines)))
    return out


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
    if ((win.state.port_info or {}).get("build") or "")[:1] in ("C", "D"):
        raise RuntimeError("firmware 1.40/1.28 (builds C/D) has no memory-read command (0x69 STALLs), so the flash "
                           "can't be dumped over USB. Use a programmer.")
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


def _dump_nor(win, brd, label, start=0, size=None):
    """Read flash over 0x69 in the GUI thread with a progress dialog (as Dump flash does)."""
    from PySide6.QtWidgets import QProgressDialog, QApplication
    from PySide6.QtCore import Qt
    size = bflash.FLASH_SIZE - start if size is None else size
    dlg = QProgressDialog(label, "Cancel", 0, size, win)
    dlg.setWindowTitle(label); dlg.setWindowModality(Qt.WindowModal); dlg.setMinimumDuration(0)
    trace, brd.trace = brd.trace, (lambda m: None)

    def prog(done, total):
        dlg.setValue(done)
        QApplication.processEvents()
    try:
        return bflash.dump(brd, start, size, prog, dlg.wasCanceled)
    finally:
        brd.trace = trace
        dlg.close()


def board_flash_firmware(win):
    """Flash a NOR image's app area over USB with the board's own updater (0x09 / 0x0A / 0x0B). See usbflash.py."""
    import time
    from PySide6.QtWidgets import QFileDialog, QMessageBox, QInputDialog
    from .backend import nodongle as nd, usbflash as uf
    st = win.state
    brd, devport = _board(win)
    info = st.port_info
    v = brd.ctrl_in(0x02, 0, 0, 1)[0]
    if v in uf.UPDATE_STATES:
        mode = "recovery" if info["pid"] == 0x0051 else "update"
    elif info["pid"] == 0x0051:
        raise RuntimeError("this is the dev port with the app running (0x02 = %d); flash over the high-speed port "
                           "(1398:000A)" % v)
    else:
        mode = "app"
    board_build = (info.get("build") or "")[:1] or None
    win.log("[flash] board: %s, 0x02 = %d -> %s mode" % (bconnect.summary(info), v, mode))
    start_dir = os.path.dirname(getattr(st, "flash_dump", None) or "") or ""
    src, _ = QFileDialog.getOpenFileName(win, "NOR image to flash (512 KiB)", start_dir, "NOR image (*.bin);;All files (*)")
    if not src:
        return None
    image = open(src, "rb").read()
    ii = nd.identify(image)
    win.log("[flash] image %s: %s" % (os.path.basename(src), nd.describe(ii)))
    if not ii["build"]:
        raise RuntimeError("unknown firmware image: only the four known builds are flashed")
    if mode == "app" and board_build and board_build != ii["build"]:
        raise RuntimeError("the board runs build %s (bcdDevice), the image is build %s" % (board_build, ii["build"]))
    bcd_usb = getattr(info.get("dev"), "bcdUSB", None)
    target = uf.target_for(ii["build"], mode, bcd_usb)
    if mode == "recovery" and bcd_usb is not None and uf.target_for(None, "recovery", bcd_usb) != target:
        raise RuntimeError("the boot loader on 1398:0051 (bcdUSB 0x%04X) isn't the image's build family" % bcd_usb)

    # what the board holds now: a fresh USB dump in app mode (also the backup), otherwise this unit's backup file
    serial = ii["serial"]
    if mode == "app" and uf.GROUP.get(ii["build"]) == "AB":
        board_nor = _dump_nor(win, brd, "Reading the board's flash (backup before flashing)…")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = os.path.join(os.path.dirname(src), "%s-NOR-before-usbflash-%s.bin" % (
            board_nor[0x4000:0x400E].decode("latin-1", "replace").strip("\0 \xff") or "board", stamp))
        with open(bak, "wb") as f:
            f.write(board_nor)
        win.log("[flash] backup of the board's flash saved: %s (%s)" % (bak, bflash.summary(board_nor)))
        st.flash_dump = bak
    else:
        why = ("Firmware 1.40/1.28 (builds C/D) can't read its flash over USB (no 0x69), so it can't be backed up "
               "first. Choose this unit's NOR dump (from a programmer): it is the backup, and the checks use it."
               if mode == "app" else
               "The board is in update mode, so its flash can't be read first. Choose this unit's backup NOR (the one "
               "saved before the last attempt, or a programmer dump).")
        QMessageBox.information(win, "Flash firmware over USB", why)
        bak, _ = QFileDialog.getOpenFileName(win, "This unit's backup NOR", start_dir, "NOR image (*.bin);;All files (*)")
        if not bak:
            return None
        board_nor = open(bak, "rb").read()
        if uf.TARGETS[target]["readback"]:          # the A/B updater can read flash: check what stays matches
            low = _dump_nor(win, brd, "Checking the flash below 0x%X…" % uf.TARGETS[target]["start"], 0,
                            uf.TARGETS[target]["start"])
            if not uf._same_outside(low, board_nor, len(low)):
                raise RuntimeError("the board's flash below 0x%X doesn't match the backup file: wrong backup or wrong "
                                   "unit" % uf.TARGETS[target]["start"])
    try:
        p = uf.plan(image, target, board_nor, allow_same=(mode != "app"))
    except uf.FlashError as e:
        QMessageBox.warning(win, "Flash firmware over USB", str(e))
        win.log("[flash] not flashed: %s" % e)
        return None
    risk = ("If power or USB is lost after the erase, the board comes back as 1398:0051 on the same connector "
            "(its boot loader loads the FPGA itself), and Flash firmware can be run again."
            if target == "CD-boot" else
            "If power is lost after the erase, a 0.76/0.70 board's boot loader only listens on the C161's own USB port "
            "(1398:0051). It isn't known whether that port reaches a connector, so you may need the hardware "
            "programmer and your backup. If only USB drops, the updater keeps waiting: run Flash firmware again.")
    msg = ("Flash %s to unit %s over USB?\n\n"
           "Image: build %s (firmware %s)%s; %d bytes differ from what the board has.\n"
           "Board: %s mode; the %s will erase 0x%05X-0x7FFFF, write %d blocks of 256 bytes%s, then check the "
           "checksum at 0x%X (0x0B) and start the new firmware.\n"
           "Backup: %s\n\n%s\n\n"
           "The update protocol was traced from the firmware and tested against a simulator, but it has NEVER been "
           "run on a real board. Keep the backup and a programmer at hand." % (
               os.path.basename(src), serial, p["build"], p["version"], ", dongle check patched" if p["patched"] else "",
               p.get("changed_bytes", 0), mode, p["who"], p["start"], p["blocks"],
               ", reading each one back" if p["readback"] else "", p["header"], bak, risk))
    if QMessageBox.warning(win, "Flash firmware over USB", msg, QMessageBox.Yes | QMessageBox.Cancel,
                           QMessageBox.Cancel) != QMessageBox.Yes:
        return None
    typed, ok = QInputDialog.getText(win, "Flash firmware over USB", "Type the unit's serial (%s) to start:" % serial)
    if not ok or typed.strip() != serial:
        win.log("[flash] cancelled (serial not confirmed)")
        return None
    st.flashing = True
    saved_trace = brd.trace
    brd.trace = lambda m: None                       # ~3000 requests: keep them out of the log

    def work(job):
        prog = lambda done, total: job.progress.emit(done * 0x100, total * 0x100, "Writing firmware")
        canc = lambda: job.cancel
        return uf.Flasher(brd, log=job.message.emit, progress=prog, cancelled=canc).run(image, p, mode)

    def done(res):
        st.flashing, brd.trace = False, saved_trace
        win.log("[flash] done: %d blocks in %.0f s. The new firmware is starting; reconnecting in 8 s. Then run Dump "
                "flash and compare with %s to confirm." % (res["blocks"], res["seconds"], src))
        st.last_flashed = src
        QMessageBox.information(win, "Flash firmware over USB", "Done: the board accepted the new firmware (0x0B OK) and "
                                "is starting it. supern0va reconnects in 8 s; then use Dump flash and compare with the "
                                "image to confirm.")
        _later(8000, lambda: _safe(win, board_connect, win))

    job = run_job(win, "Flashing firmware", work, done)
    if job is not None:
        def failed(e):
            st.flashing, brd.trace = False, saved_trace
            QMessageBox.critical(win, "Flash firmware over USB",
                                 "The update stopped:\n\n%s\n\nThe board is most likely in update mode now (0x02 = 3 "
                                 "or 9). Don't power it off: run Flash firmware again with the same image to retry. "
                                 "Backup: %s" % (e.splitlines()[0], bak))
        job.failed.connect(failed)
    else:
        st.flashing, brd.trace = False, saved_trace
    return job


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
    from PySide6.QtWidgets import QFileDialog, QMessageBox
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
    keys = None
    if pg.info["kind"] == "iso_retail":
        from .backend import resign
        keys = (pg.retail_key.text().strip(), pg.debug_key.text().strip())
        resign.load_key(keys[0], "retail"); resign.load_key(keys[1], "debug")     # fail before asking where to save
    ios = pg.chosen_ios()
    if ios is not None:
        if QMessageBox.question(win, "Change IOS", "Change the game to IOS%d? It needs IOS%s.\n\nThis is what "
                                "rvthtool's --ios does: some games run fine on a nearby IOS, others fail if they use "
                                "something only their own IOS has. Keep the original ISO." % (
                                    ios, "/".join(map(str, pg.info.get("ios") or [])))) != QMessageBox.Yes:
            return None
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
                        progress=lambda d, t, l: job.progress.emit(d, t, l), keys=keys, ios=ios)

    def done(res):
        grvl, irvl, _ = res
        pg.built, pg.built_art = grvl, art or bool(pg.info.get("has_tpl") and grvl == src)
        pg.built_ios = ios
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
    ready = pg.built and (pg.built_art == want_art or (not want_art and pg.built == pg.iso.text().strip())) \
        and getattr(pg, "built_ios", None) == pg.chosen_ios()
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
    blank = (pg.blank_sum.isChecked(), pg.blank_count.isChecked())
    if blank[1] and pg.info.get("dual"):
        raise RuntimeError("a dual-layer game can't be written with a blank block count: the board uses the count to "
                           "know the game is dual-layer. Untick 'Blank block count'.")
    if blank[0]:
        warn += ("Blank checksum: the board won't check the data's block sum, and the title keeps 0 there "
                 "(harmless for every menu; Restore checks puts the real value back).\n\n")
    if blank[1]:
        m402 = menu_402(st)
        warn += ("Blank block count: the board won't check the number of blocks, and the title keeps 0 there.%s "
                 "Restore checks (Banks page) puts the real value back from the .irvl.\n\n" % (
                     "\n\nWARNING: this unit looks like it runs menu 4.02 (%s). 4.02 lists games by their block count, "
                     "so this game WON'T APPEAR in the menu until the count is restored." % m402 if m402 else ""))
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
                                        progress=prog, cancelled=lambda: job.cancel, blank=blank)
            title = bw.title_for_bank_file(path, name, bank, prog)
            return bw.write_to_board(brd, bank, path, title, log=job.message.emit,
                                     progress=prog, cancelled=lambda: job.cancel, blank=blank)
        finally:
            brd.trace = trace

    def done(status):
        if status == 0:
            win.log("[write] bank %d written: %s" % (bank, name))
            if any(blank):
                win.log("[write] bank %d's %s left blank (0) on the drive. To put the real values back, select the "
                        "bank on the Banks page and use Restore checks… with this game's .irvl." % (
                            bank, " and ".join(n for n, b in zip(("block sum", "block count"), blank) if b) + (" are" if all(blank) else " is")))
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


SEND_HINT = ("The Wii only reads a new disc when its own menu starts, so press RESET on the Wii now. On stock firmware "
             "the kiosk's menu-return then remounts bank 1 (the Starlight menu); with the 'Send to Wii lock' firmware "
             "patch a USB mount holds for about 20-35 s, like a game picked in the menu.")


def slot_mount(win, slot=0):
    """Send to Wii: eject (0x05), wait 2 s, mount (0x04). On stock units (ID 0x401F = 1) eject does nothing and the
    swap is invisible to a running Wii; with the 'real eject' patch the Wii sees the disc removed for those 2 s."""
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
    e = brd.ctrl_in(0x05, 0, slot, 1)[0]
    win.log("[wii] eject (0x05 slot %d) -> %d; mounting bank %d in 2 s" % (slot, e, b["bank"]))
    _later(2000, lambda: _safe(win, _send_mount, win, b, slot))
    return e


def _send_mount(win, b, slot):
    brd, dev = _board(win)
    st = win.state
    s = brd.ctrl_in(0x04, b["bank"], slot, 1)[0]          # wValue = bank (high byte, the "mode", is ignored), wIndex = slot
    win.log("[wii] send bank %d \"%s\" (0x04 slot %d) -> %d: %s" % (b["bank"], b["title"], slot, s, MOUNT.get(s, "?")))
    if s == 6:
        win.log("[wii] protected bank: clearing the host token (0x1D, 8 zero bytes) and retrying")
        brd.ctrl_out(0x1D, 0, 0, bytes(8))
        s = brd.ctrl_in(0x04, b["bank"], slot, 1)[0]
        win.log("[wii] retry -> %d: %s" % (s, MOUNT.get(s, "?")))
    if s == 0:
        st.mounted = b
        win.log("[wii] mounted. " + SEND_HINT)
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


def menu_402(st):
    """A description if the connected unit looks like it runs menu 4.02, else None.
    Signs: bank 1's title mentions 4.x, or firmware 1.40 (build C), the only one that serves 4.02's box art."""
    import re
    t = getattr(st, "menu", None) or ""
    if re.search(r"(menu|ver(sion)?)[ _]*4\.\d|\b4\.0\d\b", t, re.I):
        return "bank 1 is \"%s\"" % t
    fw = getattr(st, "firmware", None) or ""
    if fw.startswith("1.40") or "build C" in fw:
        return "firmware %s, the 4.02 menu's firmware" % fw
    return None


def bank_restore_checks(win):
    """Put the real block sum and block count back into a bank's title sector from its .irvl (0x0D + 0x5B),
    keeping the name the bank has now. For banks written with Blank checksum / Blank block count."""
    import struct
    from PySide6.QtWidgets import QFileDialog, QInputDialog
    from .backend import hdd
    brd, dev = _board(win)
    sel = _selected_bank(win)
    if not sel:
        raise RuntimeError("select the bank on the Banks page first")
    bank = sel["bank"]
    path, _ = QFileDialog.getOpenFileName(win, "The .irvl of the game in bank %d" % bank, "",
                                          "Title sector (*.irvl *.title.bin);;All files (*)")
    if not path:
        return None
    t = open(path, "rb").read()
    if len(t) < 0x100 or t[:4] != b"SES:":
        raise RuntimeError("%s is not a title sector (must start with 'SES:')" % path)
    bsum, cnt = struct.unpack_from("<II", t, 0x4C)
    if not bsum or not cnt:
        raise RuntimeError("%s has a blank block sum or count itself; rebuild the .irvl from the .grvl (Build) first" % path)
    name = sel["title"][4:] if sel["title"].startswith("SES:") else sel["title"]
    file_name = t[4:0x44].split(b"\0")[0].decode("latin-1")
    title = hdd.make_title_sector(name, bank, bsum, cnt, t[0x57] == 0x08, t[:hdd.ENTRY_SIZE].ljust(hdd.ENTRY_SIZE, b"\0"))
    note = "" if file_name == name else "\n\nNote: the .irvl is for \"%s\". Make sure it belongs to the game in this bank." % file_name
    typed, ok = QInputDialog.getText(win, "Restore checks",
        "Write the real checks into bank %d \"%s\"?\n\nBlock count: 0x%X   Block sum: 0x%08X   Box art flag: %s%s\n\n"
        "They must match the data really in the bank, or it won't mount or play correctly (the board doesn't check "
        "this command).\n\nType the bank number to confirm:"
        % (bank, name, cnt, bsum, "yes" if t[0x57] == 8 else "no", note))
    if not ok or typed.strip() != str(bank):
        win.log("[restore] cancelled")
        return None
    s = bb.write_title_sector(brd, bank, title, dev)
    win.log("[restore] bank %d: block sum 0x%08X, count 0x%X -> %s" % (bank, bsum, cnt, "written" if s == 0 else "reply %s" % s))
    bank_refresh(win)
    return s


def _report(win, what, bad):
    from PySide6.QtWidgets import QMessageBox
    for b in bad:
        win.log("[verify]   " + b)
    if bad:
        QMessageBox.warning(win, "Verify", "%s: %d problem(s)\n\n%s" % (what, len(bad), "\n".join(bad[:12])))
    else:
        win.log("[verify] %s: OK" % what)
        QMessageBox.information(win, "Verify", "%s: OK" % what)


def write_verify(win):
    from .backend import write as bw
    pg = _write_page(win)
    src = pg.iso.text().strip()
    path = pg.built or (src if src.lower().endswith((".grvl", ".bank")) else None)
    if not path or not os.path.exists(path):
        raise RuntimeError("choose a .grvl as the source (or build one) first")

    def work(job):
        return bw.verify_grvl(path, log=job.message.emit, progress=lambda d, t, l: job.progress.emit(d, t, l),
                              cancelled=lambda: job.cancel)
    run_job(win, "Verifying", work, lambda bad: _report(win, os.path.basename(path), bad))


def write_hdd_verify(win):
    from .backend import write as bw
    pg = _write_page(win)
    img, banks = pg.hdd.text().strip(), pg.checked_hdd_banks()
    if not img or not pg.hdd_banks:
        raise RuntimeError("choose an HDD image first")
    if not banks:
        raise RuntimeError("tick the banks to verify")
    total = sum(b["length"] for b in pg.hdd_banks if b["bank"] in banks) or 1

    def work(job):
        bad, base = [], 0
        for n in banks:
            ln = next(b["length"] for b in pg.hdd_banks if b["bank"] == n)
            bad += bw.verify_hdd_bank(img, n, log=job.message.emit, cancelled=lambda: job.cancel,
                                      progress=lambda d, t, l, b0=base: job.progress.emit(b0 + d, total, l))
            base += ln
        return bad
    run_job(win, "Verifying HDD image", work, lambda bad: _report(win, "%d bank(s)" % len(banks), bad))


# ---------------------------------------------------------------- menu builder
def _menu_page(win):
    from .pages.menuart import MenuArtPage
    return next(p for p in win.pages if isinstance(p, MenuArtPage))


def menu_open_disc(win):
    from .backend import menu as bm
    pg = _menu_page(win)
    src = pg.src.text().strip()
    if not src or not os.path.exists(src):
        raise RuntimeError("choose the menu disc first")

    def work(job):
        return bm.open_menu(src, log=job.message.emit, progress=lambda d, t, l: job.progress.emit(d, t, l),
                            cancelled=lambda: job.cancel)

    def done(res):
        info, menu = res
        pg.menu_info, pg.menu = info, menu
        v = menu["version"]
        kind = {"iso_debug": "plain ISO", "iso_retail": "retail ISO", "bank": ".grvl", "enc_disc": "scrambled rip", "enc_nopad": "scrambled rip"}[info["kind"]]
        if v in bm.DRIVE:
            pg.version.setCurrentText(v)
            pg.info.setText("Detected menu 1.02 (%s): no config.txt. The list below is its normal one (%d boxes, "
                            "art from the disc files its table names); a build replaces those files by position. "
                            "%d BOX_ files on the disc" % (
                kind, len(menu["games"]), sum(1 for f in menu["files"] if f.startswith("box_"))))
        elif v in bm.SUPPORTED:
            pg.version.setCurrentText(v)
            pg.info.setText("Detected menu %s (%s), %d game(s) in its config.txt, %d BOX_ files on the disc" % (
                v, kind, len(menu["games"]), sum(1 for f in menu["files"] if f.startswith("box_"))))
        else:
            pg.info.setText("This is menu %s: %s" % (v, "it has no config.txt game list" if v == "1.02" else
                            "it lists games from the drive itself; no menu rebuild is needed" if v == "4.02" else "unknown"))
        win.log("[menu] %s: menu %s, %d game(s) in config.txt" % (os.path.basename(src), v, len(menu["games"])))
        menu_from_config(win)
    run_job(win, "Reading the menu disc", work, done)


def _need_menu(pg):
    if not pg.menu:
        raise RuntimeError("open the menu disc first (Source → Open)")


def menu_from_config(win):
    pg = _menu_page(win)
    _need_menu(pg)
    pg.set_rows([{"bank": b, "name": n, "dl": False} for b, n in pg.menu["games"]])
    win.log("[menu] game list: %d entries from the menu's config.txt" % len(pg.menu["games"]))


def _match_rows(pg, found):
    """found: [(bank, title, dl or None)]. Keep the config's name (and so its art) when it is the same game."""
    from .backend import menu as bm
    cfg = {b: n for b, n in (pg.menu["games"] if pg.menu else [])}
    old = {r["bank"]: r for r in pg.rows()}
    rows = []
    for bank, title, dl in found:
        if bank < 2:
            continue
        name = cfg.get(bank) if cfg.get(bank) and bm.same_game(cfg[bank], title) else bm.token(title)
        prev = old.get(bank)
        if dl is None:
            dl = bool(prev and prev["name"] == name and prev["dl"])
        rows.append({"bank": bank, "name": name, "dl": dl,
                     "box": prev["box"] if prev and prev["name"] == name else None,
                     "rating": prev["rating"] if prev and prev["name"] == name else None})
    return rows


def menu_check_config(win):
    """Show how each menu's own loader reads a config.txt (menucfg: the loaders in main.dol, copied byte for byte)."""
    from PySide6.QtWidgets import QDialog, QVBoxLayout, QPlainTextEdit, QDialogButtonBox, QFileDialog
    from .backend import menucfg
    pg = _menu_page(win)
    path, _ = QFileDialog.getOpenFileName(win, "config.txt to check (Cancel: the open menu's own)", "",
                                          "config.txt (*.txt);;All files (*)")
    if path:
        with open(path, "rb") as f:
            text, label = f.read(), os.path.basename(path)
    elif pg.menu and pg.menu.get("config"):
        text, label = pg.menu["config"].encode("latin-1"), "the open menu's config.txt"
    else:
        return
    if len(text) > 4 << 20:
        raise RuntimeError("%s is %d bytes; a menu config.txt is a few KB" % (label, len(text)))
    order = [pg.version.currentText()] + [v for v in menucfg.VERSIONS if v != pg.version.currentText()]
    report = "\n\n".join(menucfg.describe(v, text) for v in order)
    win.log("[menu] checked %s with the %s loaders: %s" % (label, ", ".join(order), "; ".join(
        "%s %s" % (v, "ok" if not menucfg.problems(v, text) else "%d problem(s)" % len(menucfg.problems(v, text)))
        for v in order)))
    d = QDialog(win)
    d.setWindowTitle("config.txt as each menu reads it: " + label)
    d.resize(760, 620)
    lay = QVBoxLayout(d)
    t = QPlainTextEdit(report); t.setReadOnly(True); t.setObjectName("Log")
    lay.addWidget(t, 1)
    bb = QDialogButtonBox(QDialogButtonBox.Close); bb.rejected.connect(d.reject); bb.accepted.connect(d.accept)
    lay.addWidget(bb)
    d.exec()
    return report


def menu_from_unit(win):
    pg = _menu_page(win)
    st = win.state
    if not st.banks:
        raise RuntimeError("no game list from the unit: connect the board first")
    rows = _match_rows(pg, [(b["bank"], b["title"], None) for b in st.banks])
    pg.set_rows(rows)
    win.log("[menu] game list: %d bank(s) from the connected unit. The unit doesn't report which games are "
            "dual-layer over USB: tick Dual-layer for those." % len(rows))


def menu_from_hdd(win):
    from PySide6.QtWidgets import QFileDialog
    from .backend import write as bw
    pg = _menu_page(win)
    p, _ = QFileDialog.getOpenFileName(win, "HDD image", "", "Disk images (*.img *.bin *.dd *.raw);;All files (*)")
    if not p:
        return None
    banks = bw.hdd_banks(p)
    rows = _match_rows(pg, [(b["bank"], b["name"], b["dual"]) for b in banks])
    pg.set_rows(rows)
    win.log("[menu] game list: %d bank(s) from %s" % (len(rows), os.path.basename(p)))


def menu_add_channel(win):
    """Add a channel (WAD) entry: checks the menu can launch channels, then asks for the title, name and art."""
    from PySide6.QtWidgets import QDialog, QMessageBox
    from .backend import menu as bm
    from .pages.menuart import ChannelDialog
    pg = _menu_page(win)
    _need_menu(pg)
    version = pg.version.currentText()
    if version not in bm.CHANNELS:
        raise RuntimeError("menu %s can't launch channels. Only menus 1.01 and 3.00 have channel entries (4.02 has the "
                           "code but nothing reaches it; 2.00 and 1.02 have none)." % (pg.menu["version"] if pg.menu["version"] not in bm.SUPPORTED else version))
    unit = None
    m = getattr(win.state, "menu", None)
    if m:
        import re
        v = re.search(r"(\d)\.(\d\d?)", m)
        runs = "%s.%s" % (v.group(1), v.group(2)) if v else "?"
        unit = ("The connected unit's bank 1 is \"%s\"%s. Channel entries only work once this rebuilt menu is written "
                "to bank 1." % (m, "" if runs.startswith(("1.0", "3.0")) else " (a menu without channel support)"))
    dlg = ChannelDialog(win, version, unit, pg.next_free_bank())
    while dlg.exec() == QDialog.Accepted:
        try:
            row = dlg.result_row()
            bm.layout(version, pg.rows() + [row])
        except Exception as e:
            QMessageBox.warning(win, "Add channel", str(e))
            continue
        pg.append_row(row)
        t, code = bm.parse_wad_name(row["name"])
        win.log("[menu] channel entry %s: launches 0001000%d-%s%s" % (
            row["name"], t, code, "" if t == 1 else " (menu code patch applied at Build)"))
        return row
    return None


def menu_rebuild(win):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from .backend import menu as bm, wiidisc
    pg = _menu_page(win)
    _need_menu(pg)
    if pg.menu["version"] not in bm.BUILDABLE:
        raise RuntimeError("menu %s has no game list to rebuild" % pg.menu["version"])
    key = pg.key.text().strip()
    if not key or not os.path.isfile(key) or os.path.getsize(key) != 16:
        raise RuntimeError("choose the Wii debug common key (debug_common_key.bin, 16 bytes): it's needed to re-sign "
                           "the menu disc and isn't included with the program")
    version, rows, title = pg.version.currentText(), pg.rows(), pg.menu_title.text().strip()
    if not rows:
        raise RuntimeError("the game list is empty")
    if not title:
        raise RuntimeError("enter a title for bank 1")
    if version != pg.menu["version"]:
        if QMessageBox.question(win, "Menu version", "The disc looks like menu %s, but %s is selected. The config.txt "
                                "will use %s rules. Continue?" % (pg.menu["version"], version, version)) != QMessageBox.Yes:
            return None
    bm.layout(version, rows)                     # raises on bad names / double-used banks
    src = pg.src.text().strip()
    base = os.path.splitext(src)[0]
    if base.endswith(".enc"):
        base = base[:-4]
    out, _ = QFileDialog.getSaveFileName(win, "Save menu .grvl", base + " (new list).grvl", "Starlight bank (*.grvl)")
    if not out:
        return None
    if not out.lower().endswith(".grvl"):
        out += ".grvl"
    if os.path.abspath(out) == os.path.abspath(src):
        raise RuntimeError("choose a different file name: the source would be overwritten")
    wiidisc.COMMON_KEY_PATH = key
    info, cfg = pg.menu_info, pg.menu["config"]
    keep = os.path.splitext(out)[0] + " (plain).iso" if pg.keep_iso.isChecked() else None
    shortcuts = pg.shortcut_banks()
    mode102 = pg.mode102.currentData()

    def work(job):
        return bm.build_menu(src, info, out, version, rows, title, cfg, log=job.message.emit,
                             progress=lambda d, t, l: job.progress.emit(d, t, l), cancelled=lambda: job.cancel,
                             keep_iso=keep, shortcuts=shortcuts, mode102=mode102)

    def done(res):
        grvl, irvl, warn = res
        win.log("[menu] built %s + %s" % (grvl, os.path.basename(irvl)))
        msg = "Built %s\n\n%s" % (os.path.basename(grvl), ("Notes:\n" + "\n".join("• " + w for w in warn) + "\n\n") if warn else "")
        if QMessageBox.question(win, "Menu built", msg + "Open it on the Write a game page (bank 1)?") == QMessageBox.Yes:
            wp = _write_page(win)
            wp.iso.setText(grvl); wp.bank.setValue(1); wp.title_edit.setText(title); wp._inspect()
            i = win.pages.index(wp)
            win.nav.button(i).setChecked(True)
            win.show_page(i)
    run_job(win, "Building the menu", work, done)
    return out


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
    reg.implement("write.verify", write_verify)
    reg.implement("write.hdd_verify", write_hdd_verify)
    reg.implement("bank.restore_checks", bank_restore_checks)
    reg.implement("menu.open_disc", menu_open_disc)
    reg.implement("menu.from_config", menu_from_config)
    reg.implement("menu.from_unit", menu_from_unit)
    reg.implement("menu.from_hdd", menu_from_hdd)
    reg.implement("menu.rebuild", menu_rebuild)
    reg.implement("menu.add_channel", menu_add_channel)
    reg.implement("menu.check_config", menu_check_config)
    reg.implement("board.status_regs", board_status_regs)
    reg.implement("board.patch_dongle", board_patch_dongle)
    reg.implement("board.flash_firmware", board_flash_firmware)
    from . import impl_hdd
    impl_hdd.register(reg)
    reg.implement("slot.mount", slot_mount)
    reg.implement("slot.unmount", slot_unmount)
    reg.implement("board.verify", board_verify)
    reg.implement("bank.delete", bank_delete)
    reg.implement("bank.write_title", bank_write_title)
    reg.implement("board.unlock_magic", board_unlock_magic)
    reg.implement("board.unlock_tea", board_unlock_tea)
