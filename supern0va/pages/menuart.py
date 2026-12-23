import os
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QPlainTextEdit, QLabel, QLineEdit, QPushButton, QFileDialog, QFormLayout,
                               QComboBox, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QSpinBox,
                               QInputDialog)
from .base import Page
from ..widgets import Card, action_button, muted, section

COLS = ["Bank", "Name in config.txt", "Dual-layer", "Box art", "Rating"]
IMG_FILTER = "Images or TPL (*.png *.jpg *.jpeg *.tpl);;All files (*)"


class MenuArtPage(Page):
    title = "Menu builder"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        self.state = state
        top = Card(pad=20, spacing=10)
        top.lay.addWidget(section("Menu disc"))
        form = QFormLayout(); form.setSpacing(10)
        self.src = QLineEdit(); self.src.setPlaceholderText("Menu 1.01, 2.00 or 3.00: debug-signed ISO, scrambled rip or .grvl")
        r = QHBoxLayout(); r.addWidget(self.src, 1); r.addWidget(self._browse(self.src, "Menu discs (*.iso *.img *.grvl *.bank);;All files (*)"))
        r.addWidget(action_button("Open", "menu.open_disc", registry))
        form.addRow("Source", r)
        self.key = QLineEdit(); self.key.setPlaceholderText("debug_common_key.bin (16 bytes, not included)")
        k = QHBoxLayout(); k.addWidget(self.key, 1); k.addWidget(self._browse(self.key, "Key (*.bin);;All files (*)"))
        form.addRow("Debug common key", k)
        self.version = QComboBox(); self.version.addItems(["1.01", "2.00", "3.00"])
        self.version.currentTextChanged.connect(self.refresh_preview)
        self.info = QLabel("–"); self.info.setObjectName("Muted"); self.info.setWordWrap(True)
        v = QHBoxLayout(); v.addWidget(self.version); v.addWidget(self.info, 1)
        form.addRow("Menu version", v)
        self.menu_title = QLineEdit(); self.menu_title.setMaxLength(63); self.menu_title.setText("FunCenter Menu")
        form.addRow("Title (bank 1)", self.menu_title)
        top.lay.addLayout(form)
        self.lay.addWidget(top)

        row = QHBoxLayout(); row.setSpacing(16)
        games = Card(pad=16, spacing=8)
        games.lay.addWidget(section("Games"))
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.itemChanged.connect(lambda *_: self.refresh_preview())
        games.lay.addWidget(self.table, 1)
        b1 = QHBoxLayout()
        b1.addWidget(muted("Fill from:"))
        b1.addWidget(action_button("Menu's config", "menu.from_config", registry))
        b1.addWidget(action_button("Connected unit", "menu.from_unit", registry))
        b1.addWidget(action_button("HDD image…", "menu.from_hdd", registry))
        b1.addStretch(1)
        games.lay.addLayout(b1)
        b2 = QHBoxLayout()
        add = QPushButton("Add"); add.clicked.connect(self.add_row)
        rem = QPushButton("Remove"); rem.clicked.connect(self.remove_rows)
        art = QPushButton("Box art…"); art.clicked.connect(lambda: self.choose_art(3))
        rat = QPushButton("Rating…"); rat.clicked.connect(lambda: self.choose_art(4))
        keep = QPushButton("Use disc's art"); keep.clicked.connect(self.clear_art)
        for w in (add, rem, art, rat, keep):
            b2.addWidget(w)
        b2.addStretch(1)
        games.lay.addLayout(b2)
        row.addWidget(games, 3)

        prev = Card(pad=16, spacing=8)
        prev.lay.addWidget(section("config.txt preview"))
        self.preview = QPlainTextEdit(); self.preview.setObjectName("Log"); self.preview.setReadOnly(True)
        prev.lay.addWidget(self.preview, 1)
        self.warn = QLabel(""); self.warn.setObjectName("Muted"); self.warn.setWordWrap(True)
        prev.lay.addWidget(self.warn)
        row.addWidget(prev, 2)
        self.lay.addLayout(row, 1)

        b = QHBoxLayout()
        b.addWidget(action_button("Build menu .grvl + .irvl", "menu.rebuild", registry, "Primary"))
        b.addStretch(1)
        self.lay.addLayout(b)
        self.lay.addWidget(muted("1.01 and 2.00 boot bank = position in the list + 2, so gaps and the second half of a "
                                 "dual-layer game get a filler box; 3.00 uses the bank numbers as given. The board boots "
                                 "banks 2-28 only. 4.02 needs no list: it reads the games from the drive."))
        self.menu = None            # read_menu() result
        self.menu_info = None       # write.inspect() of the source
        self._fill_key()

    # ---- helpers
    def _browse(self, edit, filt):
        btn = QPushButton("Browse…")

        def go():
            p, _ = QFileDialog.getOpenFileName(self, "Choose file", os.path.dirname(edit.text()), filt)
            if p:
                edit.setText(p)
        btn.clicked.connect(go)
        return btn

    def _fill_key(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for k in (2, 3, 4):
            p = os.path.abspath(os.path.join(here, *([".."] * k), "debug_common_key.bin"))
            if os.path.isfile(p):
                self.key.setText(p)
                return

    def rows(self):
        out = []
        for i in range(self.table.rowCount()):
            g = lambda c: self.table.item(i, c)
            try:
                bank = int(g(0).text())
            except (ValueError, AttributeError):
                continue
            name = (g(1).text() if g(1) else "").strip()
            if not name:
                continue
            out.append({"bank": bank, "name": name, "dl": g(2).checkState() == Qt.Checked,
                        "box": g(3).data(Qt.UserRole), "rating": g(4).data(Qt.UserRole)})
        return out

    def set_rows(self, rows):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for r in sorted(rows, key=lambda r: r["bank"]):
            self._append(r)
        self.table.blockSignals(False)
        self.refresh_preview()

    def _append(self, r):
        i = self.table.rowCount()
        self.table.insertRow(i)
        self.table.setItem(i, 0, QTableWidgetItem(str(r["bank"])))
        self.table.setItem(i, 1, QTableWidgetItem(r["name"]))
        dl = QTableWidgetItem(""); dl.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
        dl.setCheckState(Qt.Checked if r.get("dl") else Qt.Unchecked)
        self.table.setItem(i, 2, dl)
        for c, key in ((3, "box"), (4, "rating")):
            it = QTableWidgetItem(); it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            it.setData(Qt.UserRole, r.get(key))
            self.table.setItem(i, c, it)
        self._art_labels(i)

    def _art_labels(self, i):
        files = self.menu["files"] if self.menu else set()
        name = self.table.item(i, 1).text().strip() if self.table.item(i, 1) else ""
        for c, pre in ((3, "BOX"), (4, "ESRB")):
            it = self.table.item(i, c)
            p = it.data(Qt.UserRole)
            if p:
                it.setText(os.path.basename(p))
            elif ("%s_%s.tpl" % (pre, name)).lower() in files:
                it.setText("on disc")
            elif pre == "ESRB" and name.startswith("WAD"):
                it.setText("(channel)")
            else:
                it.setText("MISSING" if self.menu else "–")

    def add_row(self):
        used = {r["bank"] for r in self.rows()} | {r["bank"] + 1 for r in self.rows() if r["dl"]}
        b = 2
        while b in used:
            b += 1
        self.table.blockSignals(True)
        self._append({"bank": b, "name": "NewGame"})
        self.table.blockSignals(False)
        self.refresh_preview()

    def remove_rows(self):
        for i in sorted({ix.row() for ix in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(i)
        self.refresh_preview()

    def choose_art(self, col):
        rows = sorted({ix.row() for ix in self.table.selectedIndexes()})
        if not rows:
            return
        p, _ = QFileDialog.getOpenFileName(self, "Box art" if col == 3 else "Rating screen", "", IMG_FILTER)
        if not p:
            return
        self.table.blockSignals(True)
        for i in rows:
            self.table.item(i, col).setData(Qt.UserRole, p)
            self._art_labels(i)
        self.table.blockSignals(False)
        self.refresh_preview()

    def clear_art(self):
        self.table.blockSignals(True)
        for i in sorted({ix.row() for ix in self.table.selectedIndexes()}):
            for c in (3, 4):
                self.table.item(i, c).setData(Qt.UserRole, None)
            self._art_labels(i)
        self.table.blockSignals(False)
        self.refresh_preview()

    def refresh_preview(self):
        from ..backend import menu as bm
        self.table.blockSignals(True)
        for i in range(self.table.rowCount()):
            if self.table.item(i, 3):
                self._art_labels(i)
        self.table.blockSignals(False)
        try:
            entries, warn = bm.layout(self.version.currentText(), self.rows())
            text = bm.make_config(self.version.currentText(), entries, self.menu["config"] if self.menu else "",
                                  "built by supern0va")
            missing = [r["name"] for r in self.rows() if not r["box"] and self.menu and
                       ("box_%s.tpl" % r["name"]).lower() not in self.menu["files"] and not r["name"].startswith("WAD")]
            if missing:
                warn.append("no box art for: " + ", ".join(missing))
            self.preview.setPlainText(text)
            self.warn.setText("\n".join("• " + w for w in warn))
        except Exception as e:
            self.preview.setPlainText("")
            self.warn.setText("• " + str(e))
