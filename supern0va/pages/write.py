import os
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFormLayout, QLineEdit, QSpinBox, QHBoxLayout, QPushButton, QFileDialog, QLabel,
                               QCheckBox, QListWidget, QListWidgetItem, QComboBox)
from .base import Page
from ..widgets import Card, action_button, muted, section

IMG_FILTER = "Images or TPL (*.png *.jpg *.jpeg *.tpl);;All files (*)"


class WritePage(Page):
    title = "Write a game"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        # ---- build / write
        card = Card(pad=20, spacing=14)
        card.lay.addWidget(section("Build a .grvl and .irvl"))
        form = QFormLayout(); form.setSpacing(12)
        self.iso = QLineEdit(); self.iso.setPlaceholderText("Wii ISO (retail or debug-signed), scrambled disc (.img/.iso) or .grvl")
        self.iso.editingFinished.connect(self._inspect)
        r = QHBoxLayout(); r.addWidget(self.iso, 1)
        r.addWidget(self._browse_btn(self.iso, "Wii images and banks (*.iso *.img *.grvl *.bank *.bin);;All files (*)", self._inspect))
        form.addRow("Source", r)
        self.kind = QLabel("–"); self.kind.setObjectName("Muted"); self.kind.setWordWrap(True); form.addRow("", self.kind)
        self.retail_key = QLineEdit(); self.retail_key.setPlaceholderText("Retail common key (16 bytes, not included)")
        self.debug_key = QLineEdit(); self.debug_key.setPlaceholderText("debug_common_key.bin (16 bytes, not included)")
        self.keys_rows = []
        for label, edit in (("Retail common key", self.retail_key), ("Debug common key", self.debug_key)):
            kr = QHBoxLayout(); kr.addWidget(edit, 1); kr.addWidget(self._browse_btn(edit, "Key (*.bin);;All files (*)"))
            lab = QLabel(label)
            form.addRow(lab, kr)
            self.keys_rows.append((lab, edit, kr))
        self.ios = QComboBox(); self.ios.setMinimumWidth(220)
        self.ios_lab = QLabel("IOS")
        form.addRow(self.ios_lab, self.ios)
        self.bank = QSpinBox(); self.bank.setRange(1, 254); self.bank.setValue(2); form.addRow("Bank", self.bank)
        self.title_edit = QLineEdit(); self.title_edit.setPlaceholderText("Name in the title sector (max 63 characters)")
        self.title_edit.setMaxLength(63); form.addRow("Title", self.title_edit)
        self.with_art = QCheckBox("Append box art and rating screen (TPLs)")
        self.with_art.toggled.connect(self._art_toggled)
        form.addRow("", self.with_art)
        self.art = QLineEdit(); self.art.setPlaceholderText("Box art image or TPL")
        self.art_row = QHBoxLayout(); self.art_row.addWidget(self.art, 1)
        self.art_btn = self._browse_btn(self.art, IMG_FILTER); self.art_row.addWidget(self.art_btn)
        form.addRow("Box art", self.art_row)
        self.rating = QLineEdit(); self.rating.setPlaceholderText("Rating screen image or TPL (optional)")
        r3 = QHBoxLayout(); r3.addWidget(self.rating, 1)
        self.rating_btn = self._browse_btn(self.rating, IMG_FILTER); r3.addWidget(self.rating_btn)
        form.addRow("Rating", r3)
        self.bankfile = QLabel("–"); self.bankfile.setObjectName("Muted"); self.bankfile.setWordWrap(True)
        form.addRow("Output", self.bankfile)
        card.lay.addLayout(form)
        self.blank_sum = QCheckBox("Blank checksum (block sum, +0x4C)")
        self.blank_sum.setToolTip("The board skips its block-sum check when this is 0, and stores 0.\n"
                                  "No menu reads it. Restore checks (Banks page) puts the real value back.")
        self.blank_count = QCheckBox("Blank block count (+0x50)")
        self.blank_count.setToolTip("The board skips its block-count check when this is 0, and stores 0.\n"
                                    "Menu 4.02 won't list the game, and a dual-layer game can't be written this way.\n"
                                    "Restore checks (Banks page) puts the real value back from the .irvl.")
        bl = QHBoxLayout(); bl.addWidget(muted("Skip the board's checks after writing:"))
        bl.addWidget(self.blank_sum); bl.addWidget(self.blank_count); bl.addStretch(1)
        card.lay.addLayout(bl)
        b = QHBoxLayout()
        b.addWidget(action_button("Build .grvl + .irvl", "write.build_bank", registry))
        b.addWidget(action_button("Verify .grvl", "write.verify", registry))
        b.addWidget(action_button("Write to board", "write.write_bank", registry, "Primary"))
        b.addStretch(1)
        card.lay.addLayout(b)
        self.lay.addWidget(card)

        # ---- from an HDD image
        hcard = Card(pad=20, spacing=10)
        hcard.lay.addWidget(section("From an HDD image"))
        hr = QHBoxLayout()
        self.hdd = QLineEdit(); self.hdd.setPlaceholderText("Image of a Starlight drive (.img / .bin)")
        self.hdd.editingFinished.connect(self._load_hdd)
        hr.addWidget(self.hdd, 1); hr.addWidget(self._browse_btn(self.hdd, "Disk images (*.img *.bin *.dd *.raw);;All files (*)", self._load_hdd))
        hcard.lay.addLayout(hr)
        self.hdd_list = QListWidget(); self.hdd_list.setMinimumHeight(140)
        hcard.lay.addWidget(self.hdd_list, 1)
        hb = QHBoxLayout()
        allb = QPushButton("Select all"); allb.clicked.connect(lambda: self._check_all(True))
        noneb = QPushButton("Select none"); noneb.clicked.connect(lambda: self._check_all(False))
        hb.addWidget(allb); hb.addWidget(noneb)
        hb.addWidget(action_button("Extract .irvl + .grvl…", "write.hdd_extract", registry))
        hb.addWidget(action_button("Verify", "write.hdd_verify", registry))
        hb.addStretch(1)
        hcard.lay.addLayout(hb)
        self.lay.addWidget(hcard, 1)
        self.lay.addWidget(muted(".irvl = the bank's title sector from the start of the drive; .grvl = the bank itself "
                                 "(scrambled). Writing overwrites the target bank: its title is cleared as soon as the "
                                 "write starts. A dual-layer game also uses the next bank."))
        self.info = None
        self.built = None          # .grvl for the current source (made by Build, or the source itself)
        self.built_art = False     # that .grvl has the art the checkbox asks for
        self.hdd_banks = []
        self._art_toggled(False)
        self._show_keys(False)
        self.ios_lab.setVisible(False); self.ios.setVisible(False)
        from ..backend import resign
        self.retail_key.setText(resign.find_key(resign.RETAIL_KEY_NAMES) or "")
        self.debug_key.setText(resign.find_key(resign.DEBUG_KEY_NAMES) or "")

    def _fill_ios(self, k):
        """IOS choice: keep, or (plain ISOs only) change to one the SES games use."""
        from ..backend.resign import SES_IOS
        self.ios.clear()
        cur = k.get("ios") or []
        if not cur:
            self.ios_lab.setVisible(False); self.ios.setVisible(False)
            return
        self.ios.addItem("Keep IOS%s" % "/".join(map(str, cur)), None)
        if k["kind"].startswith("iso_"):
            for i in reversed(SES_IOS):
                if i not in cur:
                    self.ios.addItem("Change to IOS%d" % i, i)
        self.ios_lab.setVisible(True); self.ios.setVisible(True)

    def chosen_ios(self):
        return self.ios.currentData() if self.ios.isVisible() else None

    def _show_keys(self, on):
        for lab, edit, kr in self.keys_rows:
            lab.setVisible(on)
            for i in range(kr.count()):
                kr.itemAt(i).widget().setVisible(on)

    def _browse_btn(self, edit, filt, after=None):
        btn = QPushButton("Browse…")

        def go():
            p, _ = QFileDialog.getOpenFileName(self, "Choose file", os.path.dirname(edit.text()), filt)
            if p:
                edit.setText(p)
                if after:
                    after()
        btn.clicked.connect(go)
        return btn

    def _art_toggled(self, on):
        for w in (self.art, self.art_btn, self.rating, self.rating_btn):
            w.setEnabled(on)
        self._show_output()

    def want_art(self):
        return self.with_art.isChecked()

    def _show_output(self):
        if not hasattr(self, "bankfile"):
            return
        k, p = self.info, self.iso.text().strip()
        if not k:
            self.bankfile.setText("–")
            return
        if k["kind"] == "bank" and not self.want_art():
            self.bankfile.setText("the source is a .grvl; Build only makes its .irvl" +
                                  (" (one exists)" if os.path.exists(os.path.splitext(p)[0] + ".irvl") else ""))
        elif k["kind"] in ("enc_disc", "enc_nopad") and not self.built:
            self.bankfile.setText("not built yet (Write can also add the missing parts on the fly)")
        elif not self.built:
            self.bankfile.setText("not built yet")

    def _inspect(self):
        from ..backend import write as bw
        p = self.iso.text().strip()
        self.info, self.built, self.built_art = None, None, False
        self.built_ios = None
        if not p or not os.path.exists(p):
            self.kind.setText("–"); self.bankfile.setText("–")
            return
        try:
            self.info = bw.inspect(p)
        except Exception as e:
            self.kind.setText("Not usable: %s" % e)
            self.bankfile.setText("–")
            return
        k = self.info
        sig = {"debug": "dev-signed", "unknown": "signing not checked"}.get(k.get("sig"), k.get("sig", ""))
        name = " %s \"%s\"" % (k["id"], k["title"]) if k.get("id") else ""
        if k["kind"] == "bank":
            n = k["size"] // 0x20000
            desc = "Scrambled bank (.grvl)%s, %s, %.2f GB, %d blocks%s" % (
                name, sig, k["size"] / 1e9, n, ", has TPLs" if k.get("has_tpl") else "")
            if k.get("short"):
                desc += ", short (menu) bank: no art can be added"
        elif k["kind"] == "enc_disc":
            desc = "Scrambled disc%s, %s, without the 0x8000 header%s" % (
                name, sig, "" if k.get("has_tail") else " and 0x18000 tail")
            if k.get("short"):
                desc += " (short, %.2f GB)" % (k["size"] / 1e9)
        elif k["kind"] == "enc_nopad":
            desc = "Scrambled disc%s with its header, %s, missing the 0x18000 tail" % (name, sig)
        elif k["kind"] == "iso_retail":
            desc = ("Plain Wii disc%s, RETAIL-signed: Build re-signs it with the debug keys on the fly (and drops "
                    "the retail update partition). Needs the retail and debug common keys." % name)
        else:
            desc = "Plain Wii disc%s, dev-signed: ready to build" % name
        if k["dual"]:
            desc += " · DUAL-LAYER (uses two banks)"
        note = bw.ios_note(k.get("ios"))
        if note:
            desc += "\n" + note[0].upper() + note[1:]
        self.kind.setText(desc)
        self._show_keys(k["kind"] == "iso_retail")
        self._fill_ios(k)
        if k["kind"] == "bank":
            self.built, self.built_art = p, bool(k.get("has_tpl"))
        else:
            guess = os.path.splitext(p)[0] + ".grvl"
            if os.path.exists(guess) and os.path.exists(os.path.splitext(guess)[0] + ".irvl"):
                self.built = guess
                self.built_art = bw.hdd.length_has_tpl(os.path.getsize(guess))
                self.bankfile.setText(guess + " (built earlier)")
        if not self.title_edit.text() and k.get("title"):
            self.title_edit.setText(k["title"][:63])
        self._show_output()

    # ---- HDD image
    def _load_hdd(self):
        from ..backend import write as bw
        self.hdd_list.clear()
        self.hdd_banks = []
        p = self.hdd.text().strip()
        if not p or not os.path.exists(p):
            return
        try:
            self.hdd_banks = bw.hdd_banks(p)
        except Exception as e:
            it = QListWidgetItem("Not usable: %s" % e); it.setFlags(Qt.NoItemFlags)
            self.hdd_list.addItem(it)
            return
        for b in self.hdd_banks:
            notes = []
            if b["dual"]:
                notes.append("dual-layer")
            if b["has_tpl"]:
                notes.append("TPLs")
            if b["length"] < 0x118260000:
                notes.append("short, %d MiB" % (b["length"] >> 20))
            if b.get("blank_count"):
                notes.append("block count blank")
            elif b.get("blank_sum"):
                notes.append("block sum blank")
            if not b["fits"]:
                notes.append("RUNS PAST THE END OF THE IMAGE")
            it = QListWidgetItem("%3d   %s   %.2f GB%s" % (b["bank"], b["name"], b["length"] / 1e9,
                                                           ("   (" + ", ".join(notes) + ")") if notes else ""))
            it.setData(Qt.UserRole, b["bank"])
            it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled if b["fits"] else Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
            self.hdd_list.addItem(it)

    def _check_all(self, on):
        for i in range(self.hdd_list.count()):
            it = self.hdd_list.item(i)
            if it.flags() & Qt.ItemIsEnabled:
                it.setCheckState(Qt.Checked if on else Qt.Unchecked)

    def checked_hdd_banks(self):
        return [self.hdd_list.item(i).data(Qt.UserRole) for i in range(self.hdd_list.count())
                if self.hdd_list.item(i).checkState() == Qt.Checked]
