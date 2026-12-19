from PySide6.QtWidgets import QLabel, QHBoxLayout
from .base import Page
from ..widgets import Card, action_button, muted

WII_SLOT = 0   # the firmware keeps a 4-entry slot table, but a Starlight unit has one Wii: slot 0


class SlotsPage(Page):
    title = "Wii"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        self.header.addWidget(action_button("Check Wii", "board.slot_table", registry))
        card = Card(pad=20, spacing=12)
        card.lay.addWidget(muted("Wii console"))
        self.status = QLabel("Not checked"); self.status.setObjectName("SectionTitle")
        card.lay.addWidget(self.status)
        self.bank = muted("Bank presented: unknown")
        card.lay.addWidget(self.bank)
        row = QHBoxLayout()
        row.addWidget(action_button("Send to Wii…", "slot.mount", registry, "Primary", slot=WII_SLOT))
        row.addWidget(action_button("Eject", "slot.unmount", registry, slot=WII_SLOT))
        row.addStretch(1)
        card.lay.addLayout(row)
        self.lay.addWidget(card)
        self.lay.addWidget(muted("Send to Wii presents a bank to the Wii as its disc (command 0x04, slot 0). "
                                 "Bank 1 is normally the menu."))
        self.lay.addStretch(1)

    def refresh(self):
        t = self.state.slot_table
        if t is None:
            self.status.setText("Not checked")
        elif t[WII_SLOT] == 0x0F:
            self.status.setText("Wii present")
        else:
            self.status.setText("Wii not detected (slot 0 = 0x%02X)" % t[WII_SLOT])
        m = self.state.mounted
        self.bank.setText("Bank presented: %s" % ("%d  %s" % (m["bank"], m["title"]) if m else "none sent from this program"))
