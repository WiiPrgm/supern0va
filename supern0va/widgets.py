"""Small reusable widgets: cards, stat tiles, buttons wired to actions."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QPushButton


class Card(QFrame):
    def __init__(self, parent=None, pad=16, spacing=10):
        super().__init__(parent)
        self.setObjectName("Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(pad, pad, pad, pad)
        self.lay.setSpacing(spacing)


class StatTile(Card):
    def __init__(self, label, value="–"):
        super().__init__(pad=14, spacing=4)
        cap = QLabel(label); cap.setObjectName("Muted")
        self.value = QLabel(value); self.value.setObjectName("TileValue")
        self.lay.addWidget(cap); self.lay.addWidget(self.value)

    def set(self, text):
        self.value.setText(text)


def muted(text):
    l = QLabel(text); l.setObjectName("Muted"); l.setWordWrap(True)
    return l


def action_button(text, action, registry, kind=None, ctx=None, **kw):
    """A QPushButton that runs registry action `action` when clicked.

    Release builds hide the button when the action is not implemented (see DEV)."""
    from . import DEV
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    b.setCursor(Qt.PointingHandCursor)
    a = registry.by_name[action]
    if DEV:
        b.setToolTip(f"{a.label}  ·  {action}  ·  {a.source}" + ("  ·  DESTRUCTIVE" if a.destructive else ""))
    else:
        b.setToolTip(a.label + ("  ·  changes the board" if a.destructive else ""))
    if not DEV and a.fn is None:
        b.setVisible(False)
        b.unimplemented = True
    b.clicked.connect(lambda: registry.run(action, ctx, **kw))
    return b


def art_placeholder(text="Box art (TPL1)", size=220):
    l = QLabel(text)
    l.setAlignment(Qt.AlignCenter)
    l.setFixedSize(size, size)
    l.setStyleSheet("background:#1E252E; border-radius:8px; color:#AEB6C2; font-size:12px;")
    return l


def section(text):
    """Bold heading inside a card."""
    t = QLabel(text)
    t.setObjectName("SectionTitle")
    return t
