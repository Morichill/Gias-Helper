"""Палитра рабочего окна и общие состояния элементов."""

STYLE = """
QMainWindow, QWidget#surface { background:#f4f6fb; }
QWidget#sidebar { background:#16233d; }
QLabel#brand { color:#ffffff; font-size:17px; font-weight:700; }
QLabel#brandCaption { color:#b6c5dc; font-size:12px; }
QListWidget#navigation { background:transparent; color:#d5e0f0; border:0; outline:0; }
QListWidget#navigation::item { padding:0 9px; margin:2px 0; border-radius:6px; }
QListWidget#navigation::item:hover { background:#243554; }
QListWidget#navigation::item:selected { background:#354a72; color:white; }
QLabel#screenTitle { color:#16233d; font-size:27px; font-weight:700; }
QLabel#meta, QLabel#muted { color:#4b5e78; }
QLabel#panelTitle { color:#18284b; font-size:17px; font-weight:700; }
QLabel#metricValue { color:#263e76; font-size:26px; font-weight:700; }
QLabel#selectionTitle { color:#1b2b4a; font-size:19px; font-weight:650; }
QLabel#number { color:#324b95; font-weight:650; }
QLabel#deadline { background:#eef1fa; color:#263e76; padding:10px; border-radius:6px; }
QFrame#card, QTabWidget::pane { background:white; border:1px solid #dce3f0; border-radius:8px; }
QPushButton, QLineEdit, QComboBox, QSpinBox {
    background:white; color:#1e304e; border:1px solid #ccd6e7; border-radius:5px; padding:8px 10px;
}
QPushButton:hover { background:#eef2ff; border-color:#879bd3; }
QPushButton:disabled { color:#5f6e86; background:#edf0f6; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color:#445bb3; }
QPushButton#primary { background:#324aa4; color:white; font-weight:650; border-color:#324aa4; }
QPushButton#primary:hover { background:#283d90; }
QPushButton#primary:disabled { background:#536589; }
QTableWidget, QTextBrowser, QListWidget, QPlainTextEdit {
    background:white; alternate-background-color:#f7f9fd; border:1px solid #dce3ef; border-radius:5px;
}
QTextBrowser#portfolioPreview { background:transparent; border:0; }
QHeaderView::section {
    background:#edf1f8; color:#25395c; padding:9px 7px; border:0; border-bottom:1px solid #dce3ef; font-weight:650;
}
QTableWidget::item:selected, QListWidget::item:selected { background:#e2eafe; color:#20356b; }
QCalendarWidget QWidget#qt_calendar_navigationbar { background:#e6ecf9; }
QCalendarWidget QToolButton { color:#21365e; padding:5px; }
QSplitter::handle { background:#e7edf7; width:4px; }
QStatusBar { color:#49607a; }
"""
