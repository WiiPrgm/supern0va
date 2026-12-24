from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QGridLayout, QTableWidget, QTableWidgetItem, QHeaderView,
                               QAbstractItemView, QLabel, QCheckBox)
from .base import Page
from ..widgets import Card, action_button, muted

COLS = ["Slot", "Name", "Blocks", "Block sum", "Flags", "Token", "Notes"]


class HddPage(Page):
    title = "HDD image"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        self.header.addWidget(action_button("Open image…", "hdd.open", registry, "Primary"))
        self.header.addWidget(action_button("Open drive…", "hdd.open_drive", registry))
        self.header.addWidget(action_button("Unlock drive…", "hdd.unlock", registry))
        top = Card(pad=16)
        self.where = QLabel("No image open. Open an HDD image file (.img), or on Linux an unlocked Starlight drive.")
        self.where.setWordWrap(True); self.where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        top.lay.addWidget(self.where)
        r = QHBoxLayout()
        self.allow = QCheckBox("Allow changes")
        self.allow.setToolTip("Re-opens the image for writing. Every change backs up the bank table first.")
        self.allow.toggled.connect(self._allow)
        r.addWidget(self.allow)
        r.addWidget(action_button("Back up table", "hdd.backup_table", registry))
        r.addStretch(1)
        top.lay.addLayout(r)
        top.lay.addWidget(muted("Works on the image or drive directly, no board needed. Banks stay encrypted exactly as "
                                "the board stores them; .grvl/.irvl files from Write a game or Extract go straight in. "
                                "Tested on synthetic images only."))
        self.lay.addWidget(top)
        row = QHBoxLayout(); row.setSpacing(16)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._selected)
        row.addWidget(self.table, 3)
        self.detail = Card(); self.detail.setFixedWidth(300)
        self.d_slot = muted("No slot selected")
        self.d_name = QLabel(""); self.d_name.setObjectName("SectionTitle"); self.d_name.setWordWrap(True)
        self.detail.lay.addWidget(self.d_slot); self.detail.lay.addWidget(self.d_name)
        g = QGridLayout(); g.setSpacing(8)
        read = [("Info", "hdd.info", None), ("Verify", "hdd.verify", None), ("Extract…", "hdd.extract", None),
                ("Export art…", "hdd.export_art", None)]
        write = [("Write bank here…", "hdd.write_bank", "Primary"), ("Rename…", "hdd.rename", None),
                 ("Replace art…", "hdd.replace_art", None), ("Checks from .irvl…", "hdd.checks_from_irvl", None),
                 ("Recompute sum", "hdd.recompute", None), ("Clear token", "hdd.clear_token", None),
                 ("Delete…", "hdd.delete", "Danger")]
        self.write_btns = []
        for i, (t, a, k) in enumerate(read + write):
            b = action_button(t, a, registry, k)
            g.addWidget(b, i // 2, i % 2)
            if (t, a, k) in write:
                self.write_btns.append(b)
        self.detail.lay.addLayout(g)
        self.detail.lay.addStretch(1)
        row.addWidget(self.detail, 0)
        self.lay.addLayout(row, 1)
        self.slots = []
        self.reload()

    def _allow(self, on):
        if self._loading:
            return
        from ..impl_hdd import hdd_set_writable
        win = self.window()
        try:
            hdd_set_writable(win, on)
        except Exception as e:
            win.log("[error] Allow changes: %s" % e)
            self.reload()

    def selected_slot(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self.slots[rows[0].row()] if rows else None

    def _selected(self):
        im, n = getattr(self.state, "hdd", None), self.selected_slot()
        if im is None or n is None:
            self.d_slot.setText("No slot selected"); self.d_name.setText("")
            return
        e = im.entry(n)
        self.d_slot.setText("Slot %d · offset %#x" % (n, 0x100000 + n * 0x118C30000))
        self.d_name.setText(e.name[4:] if e.used and e.name.startswith("SES:") else e.name if e.used else "(empty)")

    def reload(self):
        self._loading = True
        im = getattr(self.state, "hdd", None)
        self.allow.setEnabled(im is not None)
        self.allow.setChecked(bool(im and im.writable))
        for b in self.write_btns:
            b.setEnabled(bool(im and im.writable))
        if im is None:
            self.table.setRowCount(0); self.slots = []
            self._loading = False
            return
        ents = im.entries()
        used = [e for e in ents if e.used]
        fit = im.slots_that_fit()
        self.where.setText("%s %s · %.1f GB · %d banks · room for %d full-size slots · %s" % (
            "Drive" if im.is_device else "Image", im.path, im.size / 1e9, len(used), fit,
            "changes allowed" if im.writable else "read-only"))
        last = max([e.n + (1 if e.is_dl else 0) for e in used] + [fit, 1])
        self.slots = list(range(1, min(last + 1, 63) + 1))
        sel = self.selected_slot()
        self.table.setRowCount(len(self.slots))
        for r, n in enumerate(self.slots):
            e = ents[n - 1]
            vals = ([str(n), e.name[4:] if e.name.startswith("SES:") else e.name, "%#x" % e.units, "%#010x" % e.blocksum,
                     "%#x" % e.flags, e.token.hex() if any(e.token) else "", ", ".join(im.notes(e, ents))] if e.used else
                    [str(n), "–", "", "", "", "", ", ".join(im.notes(e, ents))])
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if not e.used:
                    it.setForeground(Qt.gray)
                self.table.setItem(r, c, it)
        if sel in self.slots:
            self.table.selectRow(self.slots.index(sel))
        self._loading = False
        self._selected()

    def refresh(self):
        pass
