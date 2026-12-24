import os
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QPlainTextEdit, QLabel, QLineEdit, QPushButton, QFileDialog, QFormLayout,
                               QComboBox, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QSpinBox,
                               QInputDialog, QDialog, QDialogButtonBox, QVBoxLayout)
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
        self.src = QLineEdit(); self.src.setPlaceholderText("Menu 1.01, 1.02, 2.00 or 3.00: debug-signed ISO, scrambled rip or .grvl")
        r = QHBoxLayout(); r.addWidget(self.src, 1); r.addWidget(self._browse(self.src, "Menu discs (*.iso *.img *.grvl *.bank);;All files (*)"))
        r.addWidget(action_button("Open", "menu.open_disc", registry))
        form.addRow("Source", r)
        self.key = QLineEdit(); self.key.setPlaceholderText("debug_common_key.bin (16 bytes, not included)")
        k = QHBoxLayout(); k.addWidget(self.key, 1); k.addWidget(self._browse(self.key, "Key (*.bin);;All files (*)"))
        form.addRow("Debug common key", k)
        self.version = QComboBox(); self.version.addItems(["1.01", "1.02", "2.00", "3.00"])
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
        b1.addWidget(action_button("Check a config.txt…", "menu.check_config", registry))
        games.lay.addLayout(b1)
        b2 = QHBoxLayout()
        add = QPushButton("Add"); add.clicked.connect(self.add_row)
        rem = QPushButton("Remove"); rem.clicked.connect(self.remove_rows)
        art = QPushButton("Box art…"); art.clicked.connect(lambda: self.choose_art(3))
        rat = QPushButton("Rating…"); rat.clicked.connect(lambda: self.choose_art(4))
        keep = QPushButton("Use disc's art"); keep.clicked.connect(self.clear_art)
        for w in (add, rem, art, rat, keep):
            b2.addWidget(w)
        b2.addWidget(action_button("Add channel…", "menu.add_channel", registry))
        b2.addStretch(1)
        games.lay.addLayout(b2)
        row.addWidget(games, 3)

        prev = Card(pad=16, spacing=8)
        self.preview_title = section("config.txt preview")
        prev.lay.addWidget(self.preview_title)
        self.preview = QPlainTextEdit(); self.preview.setObjectName("Log"); self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(QPlainTextEdit.NoWrap)
        prev.lay.addWidget(self.preview, 1)
        self.warn = QLabel(""); self.warn.setObjectName("Muted"); self.warn.setWordWrap(True)
        prev.lay.addWidget(self.warn)
        row.addWidget(prev, 2)
        self.lay.addLayout(row, 1)

        b = QHBoxLayout()
        b.addWidget(action_button("Build menu .grvl + .irvl", "menu.rebuild", registry, "Primary"))
        from PySide6.QtWidgets import QCheckBox
        self.keep_iso = QCheckBox("Also keep the plain ISO (to test in Dolphin first; +4.4 GB)")
        b.addWidget(self.keep_iso)
        b.addStretch(1)
        self.lay.addLayout(b)
        k = QHBoxLayout()
        self.shortcuts = QCheckBox("3.00: Wii Remote shortcuts (hold for 1.5 s)")
        self.shortcuts.setToolTip("Switches on 3.00's own button check, which ships switched off (main.dol patch). "
                                  "Holding the buttons on Wii Remote 1 boots that bank from anywhere in the menu.")
        k.addWidget(self.shortcuts)
        self.sc_banks = {}
        from ..backend import remotekeys
        for key in remotekeys.LADDER:
            k.addWidget(QLabel(remotekeys.LABELS[key] + " → bank"))
            sp = QSpinBox(); sp.setRange(*remotekeys.BANKS); sp.setValue(remotekeys.DEFAULT[key])
            self.sc_banks[key] = sp
            k.addWidget(sp)
        from ..backend import menu as _bm
        k.addWidget(QLabel("1.02 list:"))
        self.mode102 = QComboBox()
        for key, label in _bm.MODES_102.items():
            self.mode102.addItem(label, key)
        self.mode102.setToolTip("Disc files: what 1.02 normally does. Box art and rating screens go into the disc-root "
                                "files its table names for each position; the box count is patched only if it isn't 23.\n"
                                "Drive mode: a leftover from the GameCube side that reads a list and art from deep in the "
                                "game partition, only while R on GameCube controller 1 is held at boot (or always, with "
                                "a main.dol patch).")
        self.mode102.currentIndexChanged.connect(self.refresh_preview)
        k.addWidget(self.mode102)
        k.addStretch(1)
        self.lay.addLayout(k)
        self.shortcuts.toggled.connect(self._shortcuts_enable)
        self.version.currentTextChanged.connect(self._shortcuts_enable)
        self._shortcuts_enable()
        self.lay.addWidget(muted("1.01 and 2.00 boot bank = position in the list + 2, so gaps get a filler box, and they "
                                 "can't take dual-layer games. 3.00 uses the bank numbers as given and skips a dual-layer "
                                 "game's second bank. The board boots banks 2-28 only. 4.02 needs no list: it reads the "
                                 "games from the drive. Every config.txt built here is checked with a byte-for-byte copy "
                                 "of the menu's own loader before it goes on the disc. 1.02 has no config.txt: its boxes "
                                 "and rating screens are disc files named by a fixed table, so a new list replaces those "
                                 "files by position (boot = position + 2); its leftover drive mode is optional."))
        self.menu = None            # read_menu() result
        self.menu_info = None       # write.inspect() of the source
        self._fill_key()

    # ---- helpers
    def _shortcuts_enable(self, *_):
        self.mode102.setEnabled(self.version.currentText() == "1.02")
        ok = self.version.currentText() == "3.00"
        self.shortcuts.setEnabled(ok)
        if not ok:
            self.shortcuts.setChecked(False)
        for sp in self.sc_banks.values():
            sp.setEnabled(ok and self.shortcuts.isChecked())

    def shortcut_banks(self):
        """{'-+12','-+1','-+2'} -> bank, or None when the option is off."""
        if not (self.shortcuts.isEnabled() and self.shortcuts.isChecked()):
            return None
        return {k: sp.value() for k, sp in self.sc_banks.items()}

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

    def next_free_bank(self):
        used = {r["bank"] for r in self.rows()} | {r["bank"] + 1 for r in self.rows() if r["dl"]}
        b = 2
        while b in used:
            b += 1
        return b

    def append_row(self, row):
        self.table.blockSignals(True)
        self._append(row)
        self.table.blockSignals(False)
        self.refresh_preview()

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
            is102 = self.version.currentText() in bm.DRIVE
            self.preview_title.setText("1.02 list" if is102 else "config.txt preview")
            if is102:
                text = bm.preview_102(entries, self.rows(), self.menu, self.mode102.currentData())
            else:
                text = bm.make_config(self.version.currentText(), entries, self.menu["config"] if self.menu else "",
                                      "built by supern0va", splash=bm.disc_splash(self.menu) or ["NintendoRacetrack"],
                                      warn=warn)
            missing = [r["name"] for r in self.rows() if not r["box"] and self.menu and
                       ("box_%s.tpl" % r["name"]).lower() not in self.menu["files"]]
            if missing:
                warn.append("no box art for: " + ", ".join(missing))
            self.preview.setPlainText(text)
            self.warn.setText("\n".join("• " + w for w in warn))
        except Exception as e:
            self.preview.setPlainText("")
            self.warn.setText("• " + str(e))


class ChannelDialog(QDialog):
    """Ask for what a channel (WAD) entry needs: title ID and type, a name, box art, and its place in the list."""

    def __init__(self, parent, version, unit_note, bank):
        from ..backend import menu as bm
        super().__init__(parent)
        self.setWindowTitle("Add a channel to the menu")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        form = QFormLayout(); form.setSpacing(10)
        self.preset = QComboBox()
        self.preset.addItem("Custom", None)
        for name, t, code in bm.CHANNEL_PRESETS:
            self.preset.addItem("%s  (0001000%d-%s)" % (name, t, code), (name, t, code))
        self.preset.currentIndexChanged.connect(self._preset)
        form.addRow("Channel", self.preset)
        self.tid = QLineEdit(); self.tid.setPlaceholderText("HAAA, 00010002-HAAA or 0001000248414141")
        self.tid.textChanged.connect(self._tid_typed)
        self.tid.textEdited.connect(lambda _: self.preset.setCurrentIndex(0))
        form.addRow("Title ID", self.tid)
        self.ttype = QComboBox()
        for t, desc in bm.TITLE_TYPES.items():
            self.ttype.addItem("0001000%d  %s" % (t, desc), t)
        form.addRow("Type", self.ttype)
        self.label = QLineEdit(); self.label.setPlaceholderText("Name in config.txt after the code, e.g. PhotoChannel")
        form.addRow("Name", self.label)
        self.box = QLineEdit(); self.box.setPlaceholderText("Box art: any image or TPL (256 x 256)")
        br = QHBoxLayout(); br.addWidget(self.box, 1)
        bb = QPushButton("Browse…"); bb.clicked.connect(self._browse); br.addWidget(bb)
        form.addRow("Box art", br)
        self.bank = QSpinBox(); self.bank.setRange(2, 254); self.bank.setValue(bank)
        form.addRow("Bank / position" if version == "1.01" else "Number in list", self.bank)
        lay.addLayout(form)
        notes = ["Menu %s can launch channels." % version]
        if version == "1.01":
            notes.append("1.01 counts by position, so a channel uses up its bank's place in the list (it can fill a gap "
                         "instead of an Empty box).")
        notes.append("A type other than 00010001 needs a small patch to the menu's code; Build applies it automatically.")
        notes.append("The channel must already be installed on the unit's Wii: the menu only launches it. A missing "
                     "channel won't start.")
        if unit_note:
            notes.append(unit_note)
        info = QLabel("\n".join("• " + n for n in notes)); info.setWordWrap(True); info.setObjectName("Muted")
        lay.addWidget(info)
        bx = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bx.accepted.connect(self.accept); bx.rejected.connect(self.reject)
        lay.addWidget(bx)

    def _browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Box art", "", IMG_FILTER)
        if p:
            self.box.setText(p)

    def _preset(self):
        d = self.preset.currentData()
        if d and self.tid.text() != d[2]:
            name, t, code = d
            self.tid.setText(code)
            self.ttype.setCurrentIndex(self.ttype.findData(t))
            self.label.setText(name.split(" (")[0].replace(" ", ""))

    def _tid_typed(self, text):
        from ..backend import menu as bm
        try:
            t, _ = bm.parse_title_id(text)
        except Exception:
            return
        if t is not None and self.ttype.findData(t) >= 0:
            self.ttype.setCurrentIndex(self.ttype.findData(t))

    def result_row(self):
        from ..backend import menu as bm
        t, code = bm.parse_title_id(self.tid.text())
        t = self.ttype.currentData() if t is None else t
        if t not in bm.TITLE_TYPES:
            raise ValueError("title type 0001000%X isn't supported (1, 2 or 8)" % t)
        if not self.box.text().strip():
            raise ValueError("choose box art for the channel")
        return {"bank": self.bank.value(), "name": bm.wad_name(t, code, self.label.text()), "dl": False,
                "box": self.box.text().strip(), "rating": None}
