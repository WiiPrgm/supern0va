from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QLabel
from .base import Page
from ..widgets import Card, action_button, art_placeholder, muted


class MenuArtPage(Page):
    dev_only = True   # nothing on this page is implemented yet
    title = "Menu and box art"

    def __init__(self, registry, state):
        super().__init__(registry, state)
        self.header.addWidget(action_button("Open menu disc…", "menu.open_disc", registry))
        self.header.addWidget(action_button("Rebuild menu", "menu.rebuild", registry, "Primary"))
        row = QHBoxLayout(); row.setSpacing(16)
        cfg = Card()
        t = QLabel("config.txt"); t.setObjectName("SectionTitle"); cfg.lay.addWidget(t)
        cfg.lay.addWidget(muted("Menus 1.01, 2.00 and 3.00 list games from config.txt. 4.02 reads the title sectors instead."))
        self.config = QPlainTextEdit(); self.config.setObjectName("Log")
        self.config.setPlaceholderText("Open a menu disc to edit its config.txt")
        cfg.lay.addWidget(self.config, 1)
        cfg.lay.addWidget(action_button("Apply config.txt", "menu.edit_config", registry))
        row.addWidget(cfg, 2)
        art = Card()
        t2 = QLabel("Box art"); t2.setObjectName("SectionTitle"); art.lay.addWidget(t2)
        art.lay.addWidget(art_placeholder("Preview", 248))
        art.lay.addWidget(action_button("Make TPL from image…", "menu.make_tpl", registry))
        art.lay.addStretch(1)
        row.addWidget(art, 1)
        self.lay.addLayout(row, 1)
