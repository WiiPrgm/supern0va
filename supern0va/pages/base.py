from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel


class Page(QWidget):
    title = ""

    def __init__(self, registry, state):
        super().__init__()
        self.reg, self.state = registry, state
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(28, 24, 28, 24)
        self.lay.setSpacing(18)
        self.header = QHBoxLayout()
        t = QLabel(self.title); t.setObjectName("PageTitle")
        self.header.addWidget(t, 1)
        self.lay.addLayout(self.header)

    def refresh(self):
        """Called when the page is shown or the connection changes."""
