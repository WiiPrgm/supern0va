"""Main window: sidebar + stacked pages (layout A)."""
import sys, time
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QLabel,
                               QPushButton, QStackedWidget, QButtonGroup, QPlainTextEdit, QFrame)
from . import __version__, DEV
from .version import label as version_label
from .theme import QSS, ACCENT
from .actions import ActionRegistry
from .widgets import action_button
from .pages import PAGES
from . import impl


class State:
    """What the GUI knows about the board. Filled in by actions once they exist."""
    def __init__(self):
        self.connected = False
        self.unit = None            # e.g. "SESWIIFC000056"
        self.firmware = None        # e.g. "0.76 · build A"
        self.board_state = None
        self.bank_count = None
        self.slots_text = None
        self.menu = None
        self.banks = []             # dicts: bank, title, blocks, art, token, check
        self.log_widget = None
        self.unlocked = None        # text, set by the unlock actions
        self.id_block = None
        self.board_log = None
        self.slot_table = None
        self.flash_dump = None
        self.mounted = None         # bank dict currently sent to the Wii (slot 0)
        self.banner = None          # Banks page banner text (initializing / errors)
        self.ready_text = None      # last 0x02 result
        self.genuine = None         # device authentication result
        self.ready_last = None
        self.board = None           # backend.usb.Board once connected
        self.port = None            # "high-speed port" or "dev port"
        self.port_info = None


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"supern0va {version_label()}" + (" [dev]" if DEV else ""))
        self.resize(1280, 800)
        self.state = State()
        self.state.log_widget = QPlainTextEdit(); self.state.log_widget.setObjectName("Log")
        self.state.log_widget.setReadOnly(True)
        self.busy = False
        self.reg = ActionRegistry(self.log, self)
        impl.register(self.reg)

        root = QWidget(); self.setCentralWidget(root)
        h = QHBoxLayout(root); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(0)

        side = QWidget(); side.setObjectName("Sidebar"); side.setFixedWidth(240)
        sv = QVBoxLayout(side); sv.setContentsMargins(14, 20, 14, 14); sv.setSpacing(4)
        title = QLabel("★  supern0va"); title.setObjectName("AppTitle")
        title.setStyleSheet("padding: 4px 8px 2px; color: #E6E9EE;")
        sv.addWidget(title)
        ver = QLabel(version_label()); ver.setObjectName("Version")
        ver.setToolTip("Program version · git commit (* = files changed locally since that commit). Compare with the latest commit on GitHub.")
        ver.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sv.addWidget(ver)
        sv.addSpacing(12)
        self.stack = QStackedWidget()
        content = QWidget(); content.setObjectName("Content")
        cv = QVBoxLayout(content); cv.setContentsMargins(0, 0, 0, 0); cv.addWidget(self.stack)
        self.nav = QButtonGroup(self); self.nav.setExclusive(True)
        self.pages = []
        pages = [(l, c) for l, c in PAGES if DEV or not getattr(c, "dev_only", False)]
        self.page_labels = [l for l, _ in pages]
        for i, (label, cls) in enumerate(pages):
            b = QPushButton(label); b.setObjectName("Nav"); b.setCheckable(True); b.setCursor(Qt.PointingHandCursor)
            self.nav.addButton(b, i); sv.addWidget(b)
            page = cls(self.reg, self.state)
            self.pages.append(page); self.stack.addWidget(page)
        self.nav.idClicked.connect(self.show_page)
        sv.addStretch(1)

        unit = QFrame(); unit.setObjectName("Card")
        from PySide6.QtWidgets import QSizePolicy
        unit.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        uv = QVBoxLayout(unit); uv.setContentsMargins(12, 12, 12, 12); uv.setSpacing(6)
        self.unit_name = QLabel("No board connected"); self.unit_name.setStyleSheet("font-weight:600;")
        self.unit_info = QLabel("USB 1398:000A or 1398:0051"); self.unit_info.setObjectName("Muted")
        uv.addWidget(self.unit_name); uv.addWidget(self.unit_info)
        self.connect_btn = action_button("Connect", "board.connect", self.reg, "Primary")
        self.connect_btn.setMinimumHeight(52)
        uv.addWidget(self.connect_btn)
        sv.addWidget(unit)

        h.addWidget(side); h.addWidget(content, 1)
        self.nav.button(0).setChecked(True)
        perm = QLabel(version_label()); perm.setObjectName("Muted"); perm.setStyleSheet("padding-right: 8px;")
        self.statusBar().addPermanentWidget(perm)
        self.statusBar().showMessage("Not connected")
        self.log(f"supern0va {version_label()}{' (dev mode)' if DEV else ''} started. {len(self.reg.by_name)} actions registered, "
                 f"{sum(self.reg.is_implemented(n) for n in self.reg.by_name)} implemented.")

    def auto_connect(self):
        self.log("Looking for a board…")
        self.reg.run("board.connect")

    def set_unit(self, name, info, connected=None):
        self.unit_name.setText(name)
        self.unit_info.setText(info)
        if connected is not None:
            self.connect_btn.setText("Connected\nclick to refresh" if connected else "Connect")

    def refresh_pages(self):
        for p in self.pages:
            p.refresh()
        self.statusBar().showMessage(("Connected · " + self.state.port) if self.state.connected else "Not connected")

    def show_page(self, i):
        self.stack.setCurrentIndex(i)
        self.pages[i].refresh()

    def log(self, msg):
        self.state.log_widget.appendPlainText(time.strftime("%H:%M:%S  ") + msg)
        self.statusBar().showMessage(msg, 6000)


def main(argv=None):
    app = QApplication(argv or sys.argv)
    app.setApplicationName("supern0va")
    app.setStyleSheet(QSS)
    w = MainWindow(); w.show()
    if "--no-connect" not in (argv or sys.argv) and "--screenshots" not in (argv or sys.argv):
        from PySide6.QtCore import QTimer
        QTimer.singleShot(200, w.auto_connect)   # connect + automatic reads on startup
    if "--screenshots" in (argv or sys.argv):        # dev aid: save one PNG per page
        import os
        out = os.path.join(os.path.dirname(__file__), "..", "screenshots"); os.makedirs(out, exist_ok=True)
        for i in range(len(w.pages)):
            w.nav.button(i).setChecked(True); w.show_page(i); app.processEvents()
            w.grab().save(os.path.join(out, f"{i}_{w.page_labels[i].replace(' ', '_')}.png"))
        return 0
    return app.exec()
