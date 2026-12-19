"""Colours and the Qt style sheet for layout A (dark)."""
BG, PANEL, PANEL2, BORDER, ROWLINE = "#0F1217", "#151A21", "#1A2029", "#252C36", "#1E252E"
TEXT, MUTED, ACCENT, OK, WARN, DANGER = "#E6E9EE", "#AEB6C2", "#5B9DFF", "#7FD6A4", "#F2C46D", "#F2A3A3"

QSS = f"""
* {{ font-family: Inter, "Segoe UI", "SF Pro Text", Ubuntu, sans-serif; font-size: 13px; color: {TEXT}; }}
QMainWindow, QWidget#Content {{ background: {BG}; }}
QWidget#Sidebar {{ background: {PANEL}; border-right: 1px solid {BORDER}; }}
QLabel#AppTitle {{ font-size: 16px; font-weight: 700; }}
QLabel#Version {{ margin: 0 8px; padding: 3px 8px; border-radius: 6px; background: #1E2A3D; color: {ACCENT}; font-weight: 700; font-size: 12px; }}
QLabel#PageTitle {{ font-size: 22px; font-weight: 700; }}
QLabel#Muted {{ color: {MUTED}; font-size: 12px; }}
QLabel#TileValue {{ font-size: 22px; font-weight: 700; }}
QLabel#SectionTitle {{ font-size: 15px; font-weight: 700; }}
QPushButton#Nav {{ text-align: left; padding: 0 12px; min-height: 40px; border: 0; border-radius: 8px; color: {MUTED}; background: transparent; font-size: 14px; }}
QPushButton#Nav:hover {{ background: {PANEL2}; color: {TEXT}; }}
QPushButton#Nav:checked {{ background: #222A35; color: #FFFFFF; font-weight: 600; }}
QFrame#Card {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
QPushButton {{ min-height: 36px; padding: 0 14px; border-radius: 8px; border: 1px solid #343D4A; background: {PANEL2}; }}
QPushButton:hover {{ border-color: #4A5566; }}
QPushButton:disabled {{ color: #6B7380; }}
QPushButton#Primary {{ background: {ACCENT}; color: #0B1220; border: 0; font-weight: 600; }}
QPushButton#Danger {{ color: {DANGER}; border-color: #5A2A2A; }}
QTableWidget {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; gridline-color: {ROWLINE};
               font-family: "JetBrains Mono", Consolas, Menlo, monospace; selection-background-color: #1C2430; selection-color: {TEXT}; }}
QHeaderView::section {{ background: {PANEL}; color: {MUTED}; border: 0; border-bottom: 1px solid {BORDER}; padding: 10px; font-weight: 600; }}
QTableWidget::item {{ padding: 8px; border-bottom: 1px solid {ROWLINE}; }}
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit, QListWidget {{ background: {BG}; border: 1px solid #343D4A; border-radius: 8px; padding: 6px 8px; }}
QPlainTextEdit#Log {{ font-family: "JetBrains Mono", Consolas, Menlo, monospace; font-size: 12px; }}
QStatusBar {{ background: {PANEL}; color: {MUTED}; border-top: 1px solid {BORDER}; }}
QScrollArea {{ border: 0; background: transparent; }}
QCheckBox {{ spacing: 8px; }}
"""
