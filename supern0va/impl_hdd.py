"""HDD image mode actions (page pages/hdd.py, backend backend/hddimage.py + backend/ataunlock.py)."""
import os
from .jobs import run_job
from .backend import hdd as H


def _page(win):
    from .pages.hdd import HddPage
    return next(p for p in win.pages if isinstance(p, HddPage))


def _img(win, write=False):
    im = getattr(win.state, "hdd", None)
    if im is None:
        raise RuntimeError("open an HDD image or drive first")
    if write and not im.writable:
        raise RuntimeError("opened read-only: tick 'Allow changes' first")
    return im


def _slot(win, used=True):
    n = _page(win).selected_slot()
    if n is None:
        raise RuntimeError("select a bank in the list first")
    if used and not _img(win).entry(n).used:
        raise RuntimeError("slot %d is empty" % n)
    return n


def _confirm(win, title, text, device_word=False):
    from PySide6.QtWidgets import QMessageBox, QInputDialog
    im = _img(win)
    if QMessageBox.warning(win, title, text, QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
        return False
    if im.is_device and device_word:
        typed, ok = QInputDialog.getText(win, title, "This changes the drive %s itself. Type WRITE to go ahead:" % im.path)
        return ok and typed.strip() == "WRITE"
    return True


def _done(win, msg):
    win.log("[hdd] " + msg)
    _page(win).reload()


def hdd_open(win, path=None, writable=False):
    from PySide6.QtWidgets import QFileDialog
    from .backend import hddimage as hi
    if path is None:
        path, _ = QFileDialog.getOpenFileName(win, "Open HDD image", "", "Disk images (*.img *.bin *.dd *.raw);;All files (*)")
        if not path:
            return None
    try:
        im = hi.HddImage(path, writable=writable)
    except hi.HddError as e:
        raise RuntimeError(str(e))
    win.state.hdd = im
    used = [e for e in im.entries() if e.used]
    win.log("[hdd] opened %s %s (%s, %.1f GB): %d banks, room for %d full-size slots%s" % (
        "drive" if im.is_device else "image", path, "writable" if writable else "read-only", im.size / 1e9, len(used),
        im.slots_that_fit(), "; junk in title sectors %s" % im.junk_slots if im.junk_slots else ""))
    _page(win).reload()
    return im


def hdd_set_writable(win, on):
    im = getattr(win.state, "hdd", None)
    if im is None:
        return None
    if on and im.is_device:
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.warning(win, "Allow changes", "Allow changes to the physical drive %s? Every change backs up the "
                               "bank table first, but the bank data itself can't be undone." % im.path,
                               QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            _page(win).reload()
            return None
    return hdd_open(win, im.path, writable=on)


def hdd_open_drive(win):
    from PySide6.QtWidgets import QInputDialog
    from .backend import hddimage as hi
    drives = hi.list_drives()
    if not drives:
        raise RuntimeError("no drives found under /sys/block (Linux only). On Windows, open an image file instead.")
    items = ["%s  %.1f GB  %s%s" % (d["path"], d["size"] / 1e9, d["model"], "  (removable)" if d["removable"] else "")
             for d in drives]
    pick, ok = QInputDialog.getItem(win, "Open drive", "Starlight drive (opened read-only; needs root):", items, 0, False)
    if not ok:
        return None
    return hdd_open(win, drives[items.index(pick)]["path"])


def hdd_unlock(win):
    """ATA SECURITY UNLOCK with the password from the user's NOR image."""
    from PySide6.QtWidgets import QInputDialog, QFileDialog, QMessageBox
    from .backend import hddimage as hi, ataunlock as au
    drives = hi.list_drives()
    if not drives:
        raise RuntimeError("no drives found under /sys/block (Linux only)")
    items = ["%s  %.1f GB  %s" % (d["path"], d["size"] / 1e9, d["model"]) for d in drives]
    pick, ok = QInputDialog.getItem(win, "Unlock drive", "Drive to unlock:", items, 0, False)
    if not ok:
        return None
    dev = drives[items.index(pick)]["path"]
    st = au.security_state(dev)
    win.log("[ata] %s %s (serial %s): security %s, %s%s%s" % (
        dev, st["model"], st["serial"], "enabled" if st["enabled"] else "not enabled",
        "LOCKED" if st["locked"] else "unlocked", ", FROZEN" if st["frozen"] else "",
        ", attempts used up" if st["count_expired"] else ""))
    if not st["enabled"] or not st["locked"]:
        QMessageBox.information(win, "Unlock drive", "%s isn't locked; open it with Open drive." % dev)
        return st
    nor_path = getattr(win.state, "flash_dump", None)
    if not nor_path or not os.path.exists(nor_path):
        nor_path, _ = QFileDialog.getOpenFileName(win, "NOR image with the drive password (any Starlight board)", "",
                                                  "NOR image (*.bin);;All files (*)")
        if not nor_path:
            return None
    pw = au.password_from_nor(open(nor_path, "rb").read())
    if QMessageBox.question(win, "Unlock drive", "Send ATA SECURITY UNLOCK (user password from %s) to %s %s?\n\nOne "
                            "attempt. A wrong password does no harm but uses one of about 5 tries until the drive is "
                            "power-cycled." % (os.path.basename(nor_path), dev, st["model"])) != QMessageBox.Yes:
        return None
    r = au.unlock(dev, pw)
    win.log("[ata] %s: %s" % (dev, r["result"]))
    if r["result"] == "UNLOCKED" and QMessageBox.question(win, "Unlock drive", "Unlocked. Open %s now?" % dev) == QMessageBox.Yes:
        hdd_open(win, dev)
    return r


def hdd_backup_table(win):
    p = _img(win).backup_table()
    win.log("[hdd] table backed up to %s" % p)
    return p


def hdd_info(win):
    n = _slot(win)
    i = _img(win).info(n)
    lines = ["bank %d: %s" % (n, i["name"]),
             "  offset %#x, %#x bytes (%#x blocks), block sum %#010x, flags %#x, bank byte %d" % (
                 i["offset"], i["length"], i["units"], i["blocksum"], i["flags"], i["bank_byte"])]
    if i.get("token"):
        lines.append("  start token %s" % i["token"])
    if "sdk" in i:
        s = i["sdk"]
        lines.append("  SDK header: CRC %s, data CRC %#06x, disc %d" % ("ok" if s["header_crc_ok"] else "BAD",
                                                                       s["data_crc"], s["disc_number"]))
    if "disc" in i:
        d = i["disc"]
        lines.append("  disc %s '%s' (Wii magic %s)" % (d["id"], d["title"], "ok" if d["magic_ok"] else "missing"))
        for p in i.get("partitions", []):
            kind = {0: "game", 1: "update", 2: "channel"}.get(p["type"], hex(p["type"]))
            sig = "debug" if "CA00000002" in p["issuer"] else "retail" if "CA00000001" in p["issuer"] else p["issuer"]
            lines.append("    %s partition @%#x, %s-signed, IOS%d" % (kind, p["offset"], sig, p["ios"]))
    if "tpl" in i:
        lines.append("  box art %s, rating %s" % ("present" if i["tpl"]["box"] else "missing",
                                                 "present" if i["tpl"]["rating"] else "missing"))
    if i["notes"]:
        lines.append("  notes: " + ", ".join(i["notes"]))
    win.log("[hdd] " + "\n".join(lines))
    return i


def hdd_verify(win):
    im, n = _img(win), _slot(win)
    return run_job(win, "Verifying bank %d" % n, lambda job: im.verify(n),
            lambda r: win.log("[hdd] bank %d: computed %#010x / %#x blocks, table %#010x / %#x -> %s" % (
                n, r[1], r[2], r[3].blocksum, r[3].units, "MATCH" if r[0] else "MISMATCH")))


def hdd_extract(win):
    from PySide6.QtWidgets import QFileDialog
    im, n = _img(win), _slot(win)
    e = im.entry(n)
    base = "bank%02d_%s" % (n, "".join(c if c.isalnum() else "_" for c in e.name[4:])[:40])
    out, _ = QFileDialog.getSaveFileName(win, "Save .grvl (the .irvl goes next to it)", base + ".grvl", "Bank (*.grvl)")
    if not out:
        return None
    prefix = out[:-5] if out.endswith(".grvl") else out
    return run_job(win, "Extracting bank %d" % n,
            lambda job: im.extract(n, prefix, lambda d, t: job.progress.emit(d, t, "extract"), lambda: job.cancel),
            lambda r: win.log("[hdd] bank %d -> %s + %s" % (n, r[0], r[1])))


def hdd_export_art(win):
    from PySide6.QtWidgets import QFileDialog
    im, n = _img(win), _slot(win)
    d = QFileDialog.getExistingDirectory(win, "Folder for the box art")
    if not d:
        return None
    made = im.export_art(n, d)
    win.log("[hdd] bank %d art: %s" % (n, ", ".join(made) or "nothing (no TPL magic)"))
    return made


def hdd_write_bank(win):
    from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox
    im, n = _img(win, write=True), _slot(win, used=False)
    g, _ = QFileDialog.getOpenFileName(win, "Bank to write into slot %d" % n, "", "Bank (*.grvl *.bank);;All files (*)")
    if not g:
        return None
    irvl = os.path.splitext(g)[0] + ".irvl"
    name = None
    if os.path.exists(irvl) and QMessageBox.question(win, "Write bank", "Use %s as its title sector (keeps its name, "
                                                     "block sum and count)?" % os.path.basename(irvl)) == QMessageBox.Yes:
        pass
    else:
        irvl = None
        guess = ""
        try:
            guess = H.DiscView(g, H.PRE_SIZE, encrypted=True).header()["title"]
        except Exception:
            pass
        name, ok = QInputDialog.getText(win, "Write bank", "Name in the title sector:", text=guess)
        if not ok or not name.strip():
            return None
    e = im.entry(n)
    force = False
    try:
        p = im.plan_write(n, g, irvl)
    except Exception as ex:
        if "Tick 'Overwrite'" not in str(ex):
            raise
        force = True
        p = im.plan_write(n, g, irvl, force=True)
    text = "Write %s (%.2f GB%s) into slot %d of %s?" % (os.path.basename(g), p["size"] / 1e9,
                                                       ", dual-layer: also slot %d" % (n + 1) if p["dual"] else "", n, im.path)
    if p["overwrites"]:
        text += "\n\nThis replaces " + ", ".join('slot %d "%s"' % x for x in p["overwrites"]) + "."
    if p["grows"]:
        text += "\n\nThe image file grows to %.1f GB; a real drive must be at least that big." % (p["end"] / 1e9)
    if n == 1:
        text += "\n\nSlot 1 is the menu bank."
    text += "\n\nThe title sector(s) are cleared first and the new one is written last; the table is backed up."
    if not _confirm(win, "Write bank", text, device_word=True):
        return None
    return run_job(win, "Writing bank %d" % n,
            lambda job: im.write_bank(n, g, irvl, name, force, lambda d, t: job.progress.emit(d, t, "write"),
                                      lambda: job.cancel),
            lambda r: _done(win, 'wrote %s to slot %d: "%s", block sum %#010x, %#x blocks (table backup %s)' % (
                g, n, r["name"], r["blocksum"], r["count"], r["backup"])))


def hdd_rename(win):
    from PySide6.QtWidgets import QInputDialog
    im, n = _img(win, write=True), _slot(win)
    cur = im.entry(n).name
    name, ok = QInputDialog.getText(win, "Rename bank %d" % n, "New name (max 63 characters):",
                                    text=cur[4:] if cur.startswith("SES:") else cur)
    if not ok or not name.strip() or not _confirm(win, "Rename", 'Rename slot %d to "%s"?' % (n, name.strip()), True):
        return None
    bak = im.rename(n, name)
    _done(win, 'slot %d renamed to "%s" (table backup %s)' % (n, name.strip(), bak))


def hdd_delete(win):
    im, n = _img(win, write=True), _slot(win)
    e = im.entry(n)
    if not _confirm(win, "Delete bank", 'Clear the title sector of slot %d ("%s")? The data stays on the drive; the '
                    'menu and board stop listing it. The table is backed up first.' % (n, e.name), True):
        return None
    bak = im.delete(n)
    _done(win, "slot %d cleared (table backup %s)" % (n, bak))


def hdd_clear_token(win):
    im, n = _img(win, write=True), _slot(win)
    if not _confirm(win, "Clear start token", "Zero the start token of slot %d (so it mounts without a host token)?" % n, True):
        return None
    bak = im.clear_token(n)
    _done(win, "slot %d token cleared (table backup %s)" % (n, bak))


def hdd_checks_from_irvl(win):
    from PySide6.QtWidgets import QFileDialog
    im, n = _img(win, write=True), _slot(win)
    irvl, _ = QFileDialog.getOpenFileName(win, "This bank's .irvl", "", "Title sector (*.irvl);;All files (*)")
    if not irvl or not _confirm(win, "Restore checks", "Copy the block sum, block count and art flag from %s into slot "
                                "%d?" % (os.path.basename(irvl), n), True):
        return None
    bak, bs, cnt = im.checks_from_irvl(n, irvl)
    _done(win, "slot %d checks set from %s: block sum %#010x, %#x blocks (table backup %s)" % (n, irvl, bs, cnt, bak))


def hdd_recompute(win):
    im, n = _img(win, write=True), _slot(win)
    if not _confirm(win, "Recompute block sum", "Read slot %d's data and store its block sum in the title sector?" % n, True):
        return None
    return run_job(win, "Block sum of bank %d" % n, lambda job: im.recompute_blocksum(n),
            lambda r: _done(win, "slot %d block sum set to %#010x (table backup %s)" % (n, r[1], r[0])))


def hdd_replace_art(win):
    from PySide6.QtWidgets import QFileDialog
    im, n = _img(win, write=True), _slot(win)
    filt = "Images or TPL (*.png *.jpg *.jpeg *.tpl);;All files (*)"
    box, _ = QFileDialog.getOpenFileName(win, "Box art (cancel to keep the current one)", "", filt)
    rating, _ = QFileDialog.getOpenFileName(win, "Rating screen (cancel to keep the current one)", "", filt)
    if not box and not rating:
        return None
    if not _confirm(win, "Replace box art", "Write the new art into slot %d (block sum and count are updated)?" % n, True):
        return None
    return run_job(win, "Box art for bank %d" % n, lambda job: im.replace_art(n, box or None, rating or None),
            lambda bak: _done(win, "slot %d art replaced (table backup %s)" % (n, bak)))


def register(reg):
    for name, fn in (("hdd.open", hdd_open), ("hdd.open_drive", hdd_open_drive), ("hdd.unlock", hdd_unlock),
                     ("hdd.backup_table", hdd_backup_table), ("hdd.info", hdd_info), ("hdd.verify", hdd_verify),
                     ("hdd.extract", hdd_extract), ("hdd.export_art", hdd_export_art),
                     ("hdd.write_bank", hdd_write_bank), ("hdd.rename", hdd_rename), ("hdd.delete", hdd_delete),
                     ("hdd.clear_token", hdd_clear_token), ("hdd.checks_from_irvl", hdd_checks_from_irvl),
                     ("hdd.recompute", hdd_recompute), ("hdd.replace_art", hdd_replace_art)):
        reg.implement(name, fn)
