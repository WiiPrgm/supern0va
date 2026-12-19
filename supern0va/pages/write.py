import os
from PySide6.QtWidgets import (QFormLayout, QLineEdit, QSpinBox, QHBoxLayout, QPushButton, QFileDialog, QLabel)
from .base import Page
from ..widgets import Card, action_button, muted


class WritePage(Page):
    title = "Write a game"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        card = Card(pad=20, spacing=14)
        form = QFormLayout(); form.setSpacing(12)
        self.iso = QLineEdit(); self.iso.setPlaceholderText("Wii ISO (retail or debug), or an encrypted bank / disc (.bank, .img, .iso)")
        self.iso.editingFinished.connect(self._inspect)
        r = QHBoxLayout(); r.addWidget(self.iso, 1); r.addWidget(self._browse_btn(self.iso, "Wii images and banks (*.iso *.img *.bank *.bin);;All files (*)", self._inspect))
        form.addRow("Source", r)
        self.kind = QLabel("–"); self.kind.setObjectName("Muted"); self.kind.setWordWrap(True); form.addRow("", self.kind)
        self.bank = QSpinBox(); self.bank.setRange(1, 254); self.bank.setValue(2); form.addRow("Target bank", self.bank)
        self.title_edit = QLineEdit(); self.title_edit.setPlaceholderText("Name in the title sector (max 63 characters)")
        self.title_edit.setMaxLength(63); form.addRow("Title", self.title_edit)
        self.art = QLineEdit(); self.art.setPlaceholderText("Box art image or TPL (optional)")
        r2 = QHBoxLayout(); r2.addWidget(self.art, 1); r2.addWidget(self._browse_btn(self.art, "Images or TPL (*.png *.jpg *.tpl);;All files (*)")); form.addRow("Box art", r2)
        self.rating = QLineEdit(); self.rating.setPlaceholderText("Rating screen image or TPL (optional)")
        r3 = QHBoxLayout(); r3.addWidget(self.rating, 1); r3.addWidget(self._browse_btn(self.rating, "Images or TPL (*.png *.jpg *.tpl);;All files (*)")); form.addRow("Rating", r3)
        self.rvth = QLineEdit(); self.rvth.setPlaceholderText("Only for retail ISOs: path to rvthtool (blank = next to the program or on PATH)")
        form.addRow("rvthtool", self.rvth)
        self.bankfile = QLabel("–"); self.bankfile.setObjectName("Muted"); self.bankfile.setWordWrap(True)
        form.addRow("Bank file", self.bankfile)
        card.lay.addLayout(form)
        b = QHBoxLayout()
        b.addWidget(action_button("Build bank file", "write.build_bank", registry))
        b.addWidget(action_button("Write to board", "write.write_bank", registry, "Primary"))
        b.addStretch(1)
        card.lay.addLayout(b)
        self.lay.addWidget(card)
        self.lay.addWidget(muted("Writing overwrites the target bank: its title is cleared as soon as the write starts. "
                                 "Test on a spare drive first. A dual-layer game also uses the next bank."))
        self.lay.addStretch(1)
        self.info = None
        self.built = None          # path of a bank file built from the current source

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

    def _inspect(self):
        from ..backend import write as bw
        p = self.iso.text().strip()
        self.info, self.built = None, None
        if not p or not os.path.exists(p):
            self.kind.setText("–"); self.bankfile.setText("–")
            return
        try:
            self.info = bw.inspect(p)
        except Exception as e:
            self.kind.setText("Not usable: %s" % e)
            return
        k = self.info
        short = " · short bank, %d blocks (0x%X)%s" % (k["size"] // 0x20000, k["size"] // 0x20000,
                                                       ", menu size" if k["size"] == 0x20000000 else "") if k.get("short") and k["kind"] == "bank" else ""
        desc = {"bank": "Encrypted bank%s (%.2f GB)%s%s" % (" %s \"%s\"" % (k["id"], k["title"]) if k.get("id") else "", k["size"] / 1e9,
                                                          ", has a .title.bin" if os.path.exists(p + ".title.bin") else "", short),
                "enc_disc": ("Encrypted full bank %s \"%s\" missing only the 0x8000 header (0x18000 tail present): the header is added when writing" % (k["id"], k["title"])
                             if k.get("has_tail") else
                             "Encrypted disc %s \"%s\" without the 0x8000 header and 0x18000 tail: they are added when writing" % (k["id"], k["title"])
                             if not k.get("short") else
                             "Encrypted short disc %s \"%s\" (%.2f GB) without a header: header and fill are added when writing" % (k["id"], k["title"], k["size"] / 1e9)),
                "enc_nopad": "Encrypted bank %s \"%s\" missing the 0x18000 tail: it is added when writing" % (k["id"], k["title"]),
                "iso_debug": "Debug-signed Wii disc %s \"%s\": ready to build" % (k["id"], k["title"]),
                "iso_retail": "Retail Wii disc %s \"%s\": will be re-signed with rvthtool" % (k["id"], k["title"])}[k["kind"]]
        if k["dual"]:
            desc += " · DUAL-LAYER (uses two banks)"
        self.kind.setText(desc)
        if k["kind"] == "bank":
            self.built = p
            self.bankfile.setText(p)
        elif k["kind"] in ("enc_disc", "enc_nopad"):
            self.bankfile.setText("not needed: Write adds the missing parts on the fly (Build bank file saves a complete copy)")
        else:
            guess = os.path.splitext(p)[0] + ".enc.bank"
            if os.path.exists(guess) and os.path.exists(guess + ".title.bin"):
                self.built = guess
                self.bankfile.setText(guess + " (built earlier)")
            else:
                self.bankfile.setText("not built yet")
        if not self.title_edit.text() and k.get("title"):
            self.title_edit.setText(k["title"][:63])
