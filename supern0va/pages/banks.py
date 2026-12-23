from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QGridLayout, QTableWidget, QTableWidgetItem,
                               QHeaderView, QAbstractItemView, QLabel)
from .base import Page
from .. import DEV
from ..widgets import Card, StatTile, action_button, art_placeholder, muted

COLS = ["Bank", "Title", "Blocks", "Art", "Token", "Check"]


class BanksPage(Page):
    title = "Banks on this drive"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        self.header.addWidget(action_button("Refresh", "bank.refresh", registry))
        self.header.addWidget(action_button("Add game…", "bank.add_game", registry, "Primary"))

        self.banner = QLabel(""); self.banner.setWordWrap(True); self.banner.hide()
        self.banner.setStyleSheet("background:#1E2A3D; color:#E6E9EE; border:1px solid #2F4466; border-radius:8px; padding:10px 14px; font-size:13px;")
        self.lay.addWidget(self.banner)
        tiles = QGridLayout(); tiles.setSpacing(12)
        self.t_used, self.t_state = StatTile("Banks used"), StatTile("Board state")
        self.t_slots, self.t_menu = StatTile("Wii"), StatTile("Menu")
        for i, t in enumerate((self.t_used, self.t_state, self.t_slots, self.t_menu)):
            tiles.addWidget(t, 0, i)
        self.lay.addLayout(tiles)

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
        if not DEV:   # not filled in yet: block count/sum need build C (0x53/0x54), art display is parked
            for c in (COLS.index("Blocks"), COLS.index("Art"), COLS.index("Check")):
                self.table.setColumnHidden(c, True)
        self.table.itemSelectionChanged.connect(self._selected)
        row.addWidget(self.table, 3)

        self.detail = Card(); self.detail.setFixedWidth(280)
        self.d_bank = muted("No bank selected")
        self.d_name = QLabel(""); self.d_name.setObjectName("SectionTitle"); self.d_name.setWordWrap(True)
        self.detail.lay.addWidget(self.d_bank)
        self.detail.lay.addWidget(self.d_name)
        if DEV:   # box art display is not implemented yet
            self.detail.lay.addWidget(art_placeholder(size=248), 0, Qt.AlignHCenter)
        g = QGridLayout(); g.setSpacing(8)
        btns = [action_button("Send to Wii", "slot.mount", registry, slot=0),
                action_button("Replace art", "bank.replace_art", registry),
                action_button("Verify sum", "bank.verify_sum", registry),
                action_button("Delete…", "bank.delete", registry, "Danger"),
                action_button("Write title…", "bank.write_title", registry),
                action_button("Restore checks…", "bank.restore_checks", registry)]
        btns = [b for b in btns if not getattr(b, "unimplemented", False)]
        for i, b in enumerate(btns):
            g.addWidget(b, i // 2, i % 2)
        self.detail.lay.addLayout(g)
        self.detail.lay.addStretch(1)
        row.addWidget(self.detail, 0)
        self.lay.addLayout(row, 1)
        self.refresh()

    def refresh(self):
        msg = self.state.banner
        self.banner.setText(msg or ""); self.banner.setVisible(bool(msg))
        banks = self.state.banks
        self.table.setRowCount(len(banks))
        for r, b in enumerate(banks):
            for c, key in enumerate(("bank", "title", "blocks", "art", "token", "check")):
                it = QTableWidgetItem(str(b.get(key, "")))
                if key == "title":
                    it.setFont(self.font())
                self.table.setItem(r, c, it)
        self.t_used.set(f"{len(banks)} / {self.state.bank_count or '–'}")
        self.t_state.set(self.state.board_state or ("Initializing…" if self.state.connected else "Not connected"))
        self.t_slots.set(self.state.slots_text or "–")
        self.t_menu.set(self.state.menu or "–")
        if not banks:
            self.d_bank.setText("No banks loaded. Connect, then Refresh.")

    def _selected(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        b = self.state.banks[rows[0].row()]
        self.d_bank.setText(f"Bank {b['bank']}")
        self.d_name.setText(b["title"])
