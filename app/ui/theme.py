"""Единая тема настольного приложения и масштабируемые пиктограммы."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICONS = {
    "feed": "M3 5h18v14H3z M3 10h18 M9 10v9 M3 14.5h18",
    "analysis": "M14 3H5v18h14v-7M10 15l3-1L21 6l-3-3-8 8zM15 6l3 3",
    "calendar": "M3 6h18v15H3zM7 3v5M17 3v5M3 11h18M7 15h2M12 15h2M7 18h2",
    "filter": "M3 7h6M13 7h8M3 17h10M17 17h4M9 4h4v6H9zM13 14h4v6h-4z",
    "settings": "M4 5h16M4 12h16M4 19h16M8 3v4M16 10v4M10 17v4",
    "market": "M4 3v17h17M8 15l4-5 3 2 6-7M17 5h4v4",
    "portfolio": "M3 7h18v13H3zM8 7V4h8v3M3 12q9 4 18 0M12 13v3",
    "search": "M17 17l4 4M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0",
    "expert": "M9 5H4v16h16V5h-5M9 3h6v4H9zM8 14l3 3 5-6",
    "scan": "M4 12a8 8 0 0 1 14-5l2 2M20 4v5h-5M20 12a8 8 0 0 1-14 5l-2-2M4 20v-5h5",
    "folder": "M3 6h7l2 2h9v12H3zM3 10h18",
    "logo": "M4 4h11M4 9h8M4 14h4M10 17l3 3 8-11",
}


def icon(name: str, color: str = "#c0d8dd") -> QIcon:
    result = QIcon()
    for mode, stroke in (
        (QIcon.Mode.Normal, color),
        (QIcon.Mode.Selected, "#8bf1d6"),
        (QIcon.Mode.Disabled, "#889caa"),
    ):
        xml = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            f'<path d="{ICONS[name]}" stroke="{stroke}" stroke-width="1.85" '
            'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>'
        )
        pixmap = QPixmap(72, 72)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        QSvgRenderer(xml.encode()).render(painter)
        painter.end()
        result.addPixmap(pixmap, mode)
    return result


STYLE = """
QMainWindow, QDialog, QWidget#surface { background:#f2f5f7; }
QWidget#sidebar { background:qlineargradient(x1:0,y1:0,x2:0.2,y2:1,stop:0 #142f40,stop:1 #0e2331); }
QLabel#logo { background:#71e1c2; border-radius:10px; padding:5px; }
QLabel#brand { color:#ffffff; font-size:17px; font-weight:700; }
QLabel#brandCaption { color:#abc6cf; font-size:12px; }
QLabel#meta { color:#bfd1da; font-size:12px; padding:4px 2px; }
QListWidget#navigation { background:transparent; color:#d5e4eb; border:0; outline:0; }
QListWidget#navigation::item { padding:0 6px; margin:3px 0; border-radius:8px; }
QListWidget#navigation::item:hover { background:#213f50; }
QListWidget#navigation::item:selected { background:#23505a; color:white; }
QLabel#screenTitle { color:#132e40; font-size:27px; font-weight:700; }
QLabel#muted { color:#536b7d; }
QLabel#empty { color:#496376; padding:20px; font-size:15px; }
QLabel#panelTitle { color:#193449; font-size:17px; font-weight:700; }
QLabel#metricValue { color:#056c62; font-size:25px; font-weight:700; }
QLabel#selectionTitle { color:#183448; font-size:18px; font-weight:650; }
QLabel#number { color:#076c60; font-weight:650; }
QLabel#deadline { background:#e4f5f0; color:#0a584f; padding:10px; border-radius:7px; }
QLabel#deadline[risk="true"] { background:#fff0e4; color:#893414; }
QFrame#card, QTabWidget::pane { background:white; border:1px solid #dce5e9; border-radius:10px; }
QTabWidget#pages::pane { border:0; background:transparent; }
QTabBar::tab { background:#e6edef; color:#445f70; padding:9px 13px; margin-right:3px;
    border-top-left-radius:7px; border-top-right-radius:7px; border-bottom:2px solid transparent; }
QTabBar::tab:hover { background:#d8e7e8; }
QTabBar::tab:selected { background:white; color:#075d52; border-bottom:2px solid #088570; }
QPushButton, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QDateTimeEdit {
    background:white; color:#1e3a4b; border:1px solid #cbd9df; border-radius:7px; padding:7px 10px;
}
QLineEdit#feedSearch { padding:10px 12px; font-size:14px; }
QComboBox::drop-down { border:0; width:19px; }
QComboBox::down-arrow { image:url(:/qt-project.org/styles/commonstyle/images/arrow-down-16.png); width:11px; height:11px; }
QComboBox { padding-right:19px; }
QComboBox QAbstractItemView { background:white; color:#173449; outline:0; selection-background-color:#d8f2ed; selection-color:#134c4b; }
QCheckBox { spacing:7px; }
QPushButton:hover { background:#e9f6f2; border-color:#83bdb0; color:#07584d; }
QPushButton:pressed { background:#ccede5; }
QPushButton:disabled, QComboBox:disabled, QLineEdit:disabled { color:#697c89; background:#edf2f4; border-color:#dce4e8; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus { border-color:#188776; }
QPushButton#primary { background:#076d60; color:white; font-weight:650; border-color:#076d60; }
QPushButton#primary:hover { background:#06594f; }
QPushButton#primary:pressed { background:#064c43; }
QPushButton#primary:disabled { background:#e2ebec; border-color:#d5e3e5; color:#617681; }
QPushButton#scan { background:#72e0c3; color:#0d3440; border:0; font-weight:650; padding:11px 6px; }
QPushButton#scan:hover { background:#99eed7; }
QPushButton#scan:disabled { color:#bbcfd5; background:#294753; }
QTableWidget, QTextBrowser, QListWidget, QPlainTextEdit {
    background:white; alternate-background-color:#f6f9fa; border:1px solid #dbe4e8; border-radius:7px;
    gridline-color:#e4ebef; outline:0; selection-background-color:#d7f0eb; selection-color:#113f42;
}
QTableWidget::item { padding:5px 6px; }
QTextBrowser, QPlainTextEdit { padding:5px; }
QPlainTextEdit#references { background:#f2f7f8; color:#405c6b; border:0; }
QTextBrowser#portfolioPreview { background:transparent; border:0; }
QHeaderView::section {
    background:#e9f0f3; color:#375261; padding:10px 7px; border:0; border-bottom:1px solid #dbe5e9; font-weight:650;
}
QTableWidget::item:hover { background:#eaf5f3; }
QTableWidget::item:selected, QListWidget::item:selected { background:#d6f1eb; color:#104944; }
QCalendarWidget QWidget#qt_calendar_navigationbar { background:#deecee; }
QCalendarWidget QToolButton { color:#193c4f; padding:5px; }
QSplitter::handle { background:#dbe5e9; width:4px; }
QProgressBar { background:#e0e9ed; border:none; }
QProgressBar::chunk { background:#10947d; }
QStatusBar { color:#536b7d; background:#f2f5f7; }
QScrollArea { background:transparent; border:0; }
QScrollBar:vertical { width:11px; background:transparent; }
QScrollBar:horizontal { height:11px; background:transparent; }
QScrollBar::handle { background:#b9cbd2; border-radius:4px; margin:2px; min-height:24px; min-width:24px; }
QScrollBar::handle:hover { background:#8eaab4; }
QScrollBar::add-line, QScrollBar::sub-line { height:0; width:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
"""
