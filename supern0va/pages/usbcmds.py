import os
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QLabel, QFormLayout, QLineEdit, QCheckBox, QPlainTextEdit
from .base import Page
from ..widgets import Card, action_button, muted

TSV = os.path.join(os.path.dirname(__file__), "..", "data", "commands.tsv")   # copy of starlight_usb/_commands.tsv


def load_commands():
    try:
        rows = [l.rstrip("\n").split("\t") for l in open(TSV, encoding="utf-8") if l.strip()]
        return [dict(op=r[0], script=r[1], status=r[2], desc=r[3]) for r in rows]
    except OSError:
        return []


class UsbCommandsPage(Page):
    dev_only = True   # Send is not implemented yet
    title = "USB commands"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        self.cmds = load_commands()
        row = QHBoxLayout(); row.setSpacing(16)
        self.list = QListWidget()
        for c in self.cmds:
            self.list.addItem(f"{c['op']}  {os.path.basename(c['script'])[5:-3]}   [{c['status']}]")
        self.list.setFixedWidth(340)
        self.list.currentRowChanged.connect(self._pick)
        row.addWidget(self.list)
        right = Card(pad=20)
        self.name = QLabel("Pick a command"); self.name.setObjectName("SectionTitle"); right.lay.addWidget(self.name)
        self.desc = muted(f"{len(self.cmds)} USB commands known" if self.cmds
                          else "data/commands.tsv is missing")
        right.lay.addWidget(self.desc)
        f = QFormLayout(); f.setSpacing(10)
        self.value, self.index, self.length = QLineEdit("0x0000"), QLineEdit("0x0000"), QLineEdit("1")
        f.addRow("wValue", self.value); f.addRow("wIndex", self.index); f.addRow("wLength", self.length)
        right.lay.addLayout(f)
        self.dry = QCheckBox("Dry run (print the packet only)"); self.dry.setChecked(True)
        right.lay.addWidget(self.dry)
        right.lay.addWidget(action_button("Send", "usb.send_raw", registry, "Primary"))
        self.reply = QPlainTextEdit(); self.reply.setObjectName("Log"); self.reply.setReadOnly(True)
        self.reply.setPlaceholderText("Reply hex dump")
        right.lay.addWidget(self.reply, 1)
        row.addWidget(right, 1)
        self.lay.addLayout(row, 1)

    def _pick(self, i):
        if 0 <= i < len(self.cmds):
            c = self.cmds[i]
            self.name.setText(f"{c['op']}  {os.path.basename(c['script'])}")
            self.desc.setText(f"[{c['status']}] {c['desc']}")
