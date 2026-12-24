from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QFormLayout, QLabel, QHBoxLayout
from .base import Page
from ..widgets import Card, action_button, muted


class BoardPage(Page):
    title = "Board and firmware"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        row = QHBoxLayout(); row.setSpacing(16)
        info = Card(pad=20)
        t = QLabel("Unit"); t.setObjectName("SectionTitle"); info.lay.addWidget(t)
        f = QFormLayout(); f.setSpacing(10)
        self.fields = {}
        for k in ("Serial", "Firmware", "Build", "USB", "Ready (0x02)", "State", "Bank count", "Unlocked", "Genuine", "ID block"):
            v = QLabel("–"); v.setTextInteractionFlags(Qt.TextSelectableByMouse); f.addRow(k, v); self.fields[k] = v
        info.lay.addLayout(f)
        g = QGridLayout(); g.setSpacing(8)
        g.addWidget(action_button("Read state", "board.state", registry), 0, 0)
        g.addWidget(action_button("Read ID block", "board.id_block", registry), 0, 1)
        g.addWidget(action_button("Read bank count", "board.bank_count", registry), 1, 0)
        g.addWidget(action_button("Read status bytes", "board.status_regs", registry), 1, 1)
        info.lay.addLayout(g)
        info.lay.addStretch(1)
        row.addWidget(info, 1)
        auth = Card(pad=20)
        t2 = QLabel("Unlock"); t2.setObjectName("SectionTitle"); auth.lay.addWidget(t2)
        auth.lay.addWidget(muted("Writing and reading titles need the board unlocked. "
                                 "Build 1.40 boards may also need the dongle."))
        auth.lay.addWidget(action_button("Unlock (magic 0x13)", "board.unlock_magic", registry, "Primary"))
        auth.lay.addWidget(action_button("Unlock (TEA)", "board.unlock_tea", registry))
        auth.lay.addWidget(action_button("Lock board", "board.lock", registry))
        auth.lay.addWidget(action_button("Verify board", "board.verify", registry))
        auth.lay.addWidget(action_button("Set host token…", "board.set_token", registry))
        t3 = QLabel("Firmware"); t3.setObjectName("SectionTitle"); auth.lay.addWidget(t3)
        auth.lay.addWidget(action_button("Dump flash…", "board.dump_flash", registry, "Primary"))
        auth.lay.addWidget(muted("Reads all 512 KB of the board's flash over USB (command 0x69) into a .bin file, "
                                 "then offers to compare it with an existing NOR dump."))
        auth.lay.addWidget(action_button("Patch firmware…", "board.patch_dongle", registry))
        auth.lay.addWidget(muted("Makes a patched copy of a NOR image (from Dump flash or a programmer): no dongle check, "
                                 "and optionally the Send to Wii fixes (lock, real eject). Known builds only: 0.70, 0.76, "
                                 "1.28, 1.40. Flash it to the same unit with a programmer or below. Untested on hardware."))
        auth.lay.addWidget(action_button("Flash firmware over USB…", "board.flash_firmware", registry, "Danger"))
        auth.lay.addWidget(muted("Writes a NOR image's app area with the board's own updater (0x09 erase, 0x0A blocks, "
                                 "0x0B check). Backs up the flash first; known builds and this unit's own image only. "
                                 "Traced and simulated, never run on a real board."))
        auth.lay.addStretch(1)
        row.addWidget(auth, 1)
        self.lay.addLayout(row, 1)

    def refresh(self):
        st, i = self.state, self.state.port_info
        self.fields["USB"].setText(("%s, 1398:%04X" % (i["port"], i["pid"])) if i else "–")
        self.fields["Firmware"].setText(i["firmware"] or "bcdDevice 0x%04X" % i["bcd"] if i else "–")
        self.fields["Build"].setText((i["build"] or "–") if i else "–")
        idb = st.id_block
        self.fields["Serial"].setText((idb and idb["text"]) or (i and i["serial"]) or "–")
        self.fields["State"].setText(st.board_state or "–")
        self.fields["Ready (0x02)"].setText(st.ready_text or "–")
        self.fields["Genuine"].setText(st.genuine or "–")
        self.fields["Bank count"].setText(str(st.bank_count) if st.bank_count is not None else "–")
        self.fields["Unlocked"].setText(st.unlocked or "–")
        self.fields["ID block"].setText(" ".join("%02x" % x for x in idb["raw"][:16]) + "\n" +
                                        " ".join("%02x" % x for x in idb["raw"][16:]) if idb else "–")
