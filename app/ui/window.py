"""Главное окно, навигация и системный трей."""

import logging
import sys
from html import escape
from pathlib import Path
from typing import Any

from app.analyzer.models import Report
from app.analyzer.rules import LABELS
from app.core.bid import CHECKS, DECISIONS, BidPlan
from app.core.config import MINSK, Settings, data_directory
from app.core.portfolio import PORTFOLIO_STATES, PRIORITIES, FollowUp, PortfolioEntry
from app.core.procurement_search import import_batch
from app.database.models import SearchProfile, Tender
from app.database.repository import BuyerScope, FeedFilters
from app.database.types import Portal, Workflow

# Shiboken inspects imports after Qt is loaded. Initialize the domain models first.
# isort: split
from PySide6.QtCore import (
    QEvent,
    QLocale,
    QPropertyAnimation,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QFont,
    QKeySequence,
    QPalette,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .backend import PAGE_SIZE, Backend, UiLog
from .bid import BidDialog
from .calendar import CalendarTab
from .expert import ExpertDialog
from .forms import ProfileDialog, SettingsForm
from .market import MarketPage
from .portfolio import FollowUpDialog, PortfolioPage
from .revisions import RevisionsDialog
from .theme import STYLE, icon

WORKFLOWS = PORTFOLIO_STATES
PORTALS = {Portal.GIAS: "ГИАС", Portal.GOSZAKUPKI: "Госзакупки"}

SECTIONS = (
    "Закупки", "Анализ лотов", "Календарь", "Поисковые профили", "Настройки и журнал",
    "Исследование рынка",
    "Портфель закупок",
)
SECTION_ICONS = ("feed", "analysis", "calendar", "filter", "settings", "market", "portfolio")
SUBTITLES = (
    "Выберите закупку для анализа и сверки предложений",
    "Требования, подтверждающие документы и подготовка заявки",
    "Сроки подачи, торгов и разъяснений",
    "Условия поиска по двум площадкам",
    "Параметры приложения и история проверок",
    "Поиск аналогов, расчёт стоимости и подготовка задания",
    "Отобранные закупки, приоритеты и следующие действия",
)


class Pages(QTabWidget):
    """Минимум определяется только открытым разделом."""

    def minimumSizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.minimumSizeHint() if page else QSize(0, 0)

    def sizeHint(self) -> QSize:
        return self.minimumSizeHint()


def label(text: str, role: str = "", *, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    widget.setWordWrap(wrap)
    return widget


def button(label: str, slot: Any, primary: bool = False) -> QPushButton:
    widget = QPushButton(label)
    if primary:
        widget.setObjectName("primary")
    widget.clicked.connect(slot)
    return widget


def table(headers: list[str], stretch: int) -> QTableWidget:
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.setShowGrid(False)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(46)
    header = widget.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    return widget


def display_report(row: Tender, report: Report | None) -> str:
    h = escape
    text = f"<h2>{h(row.title)}</h2><p>№ {h(row.external_id)} · {h(row.buyer_name)}</p>"
    text += (
        f'<p><a href="{h(row.url)}">Карточка на портале</a></p>'
        if row.url.startswith("https://")
        else ""
    )
    if not report:
        return (
            text + "<p>Анализ пока отсутствует. После архивации нажмите «Пересчитать анализ».</p>"
        )
    text += (
        f"<h3>{report.score} / 100 · Рекомендация продавцу</h3><p>{h(report.recommendation)}</p>"
    )
    text += "<ul>" + "".join(f"<li>{h(x)}</li>" for x in report.actions) + "</ul>"
    text += "".join(f'<p style="color:#805600">{h(x)}</p>' for x in report.warnings)
    text += "<h3>Лоты</h3><table cellpadding='5'><tr><th>Лот</th><th>Позиция</th><th>ОКРБ</th><th>Количество</th></tr>"
    for item in report.positions:
        if not item.component:
            qty = format(item.quantity.normalize(), "f") if item.quantity is not None else "—"
            text += f"<tr><td>{h(item.lot)}</td><td>{h(item.name)}</td><td>{h(item.okrb)}</td><td>{qty} {h(item.unit)}</td></tr>"
    text += "</table>"
    if report.ai_note:
        text += "<h3>Пояснение ИИ</h3>" + h(report.ai_note).replace("\n", "<br>")
    return text


class Window(QMainWindow):
    def __init__(self, directory: Path | None = None, *, start_worker: bool = True) -> None:
        super().__init__()
        self.setWindowTitle("RB Tender Monitor")
        self.setMinimumSize(960, 640)
        available = self.screen().availableGeometry()
        self.resize(min(1440, available.width() - 16), min(850, available.height() - 40))
        self.settings: Settings | None = None
        self.profiles: list[SearchProfile] = []
        self.page = 0
        self.generation = 0
        self.portfolio_generation = 0
        self.revision_request = 0
        self.selected: int | None = None
        self.row: Tender | None = None
        self.report: Report | None = None
        self.bid_dialog: BidDialog | None = None
        self.expert_dialog: ExpertDialog | None = None
        self.tracking_dialog: FollowUpDialog | None = None
        self.alert_id: int | None = None
        self.running = False
        self.exiting = False
        self.shutdown_complete = False
        self.loaded = False
        self.history_loaded = False
        self.buyer_scope: BuyerScope | None = None
        self.tray = QSystemTrayIcon(icon("logo", "#0f9985"), self)
        self.setWindowIcon(self.tray.icon())
        self.tray.setToolTip("RB Tender Monitor")
        menu = QMenu(self)
        self.open_action = QAction("Открыть", self)
        self.open_action.triggered.connect(self.restore)
        self.scan_action = QAction("Запустить поиск сейчас", self)
        self.scan_action.triggered.connect(self.scan)
        exit_action = QAction("Выйти", self)
        exit_action.triggered.connect(self.exit_app)
        for action in (self.open_action, self.scan_action, exit_action):
            menu.addAction(action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: (
                self.restore()
                if reason
                in (
                    QSystemTrayIcon.ActivationReason.Trigger,
                    QSystemTrayIcon.ActivationReason.DoubleClick,
                )
                else None
            )
        )
        self.tray.messageClicked.connect(self.open_alert)
        if self.tray.isSystemTrayAvailable():
            self.tray.show()
        self.worker = Backend(directory, self.tray.isVisible() and self.tray.supportsMessages())
        self.worker.ready.connect(self.ready)
        self.worker.completed.connect(self.complete)
        self.worker.failed.connect(self.failure)
        self.worker.cycle.connect(self.cycle_changed)
        self.worker.alert.connect(self.notify)
        self.worker.finished.connect(self.finished)
        self.worker.log.connect(self.append_log)
        self.handler = UiLog(self.worker.log.emit)
        self.handler.setFormatter(
            logging.Formatter("%(asctime)s · %(levelname)s · %(message)s", "%H:%M:%S")
        )
        logging.getLogger().addHandler(self.handler)
        logging.getLogger().setLevel(logging.INFO)
        self.build()
        self.tabs.setEnabled(False)
        self.run_button.setEnabled(False)
        self.scan_action.setEnabled(False)
        if start_worker:
            self.worker.start()

    def build(self) -> None:
        root = QWidget()
        root.setObjectName("surface")
        self.setCentralWidget(root)
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        sidebar = QWidget()
        self.sidebar = sidebar
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(226)
        nav = QVBoxLayout(sidebar)
        nav.setContentsMargins(12, 22, 12, 18)
        nav.setSpacing(4)
        brand = QHBoxLayout()
        mark = label("", "logo")
        mark.setPixmap(icon("logo", "#102f40").pixmap(26, 26))
        brand.addWidget(mark)
        self.wordmark = QWidget()
        names = QVBoxLayout(self.wordmark)
        names.setContentsMargins(3, 0, 0, 0)
        names.setSpacing(1)
        names.addWidget(label("Tender Monitor", "brand"))
        names.addWidget(label("Госзакупки Беларуси", "brandCaption"))
        brand.addWidget(self.wordmark, 1)
        nav.addLayout(brand)
        nav.addSpacing(25)
        self.navigation = QListWidget()
        self.navigation.setObjectName("navigation")
        self.navigation.setAccessibleName("Разделы приложения")
        self.navigation.addItems(SECTIONS)
        self.navigation.setIconSize(QSize(20, 20))
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for index in range(self.navigation.count()):
            entry = self.navigation.item(index)
            entry.setIcon(icon(SECTION_ICONS[index]))
            entry.setSizeHint(QSize(36, 48))
            entry.setToolTip(SECTIONS[index])
            entry.setData(Qt.ItemDataRole.AccessibleTextRole, SECTIONS[index])
        nav.addWidget(self.navigation, 1)
        self.meta = label("Открываем локальную базу…", "meta", wrap=True)
        nav.addWidget(self.meta)
        self.run_button = button("Проверить порталы", self.scan)
        self.run_button.setObjectName("scan")
        self.run_button.setIcon(icon("scan", "#12384a"))
        self.run_button.setToolTip("Проверить порталы")
        self.run_button.setAccessibleName("Проверить порталы")
        nav.addWidget(self.run_button)
        shell.addWidget(sidebar)
        body = QWidget()
        shell.addWidget(body, 1)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(20, 17, 20, 8)
        layout.setSpacing(15)
        top = QHBoxLayout()
        heading = QVBoxLayout()
        heading.setSpacing(3)
        self.screen_title = label(SECTIONS[0], "screenTitle")
        heading.addWidget(self.screen_title)
        self.subtitle = label(SUBTITLES[0], "muted", wrap=True)
        heading.addWidget(self.subtitle)
        top.addLayout(heading, 1)
        self.expert_button = button("Эксперт при выборе", self.open_expert, True)
        self.expert_button.setIcon(icon("expert", "#ffffff"))
        self.expert_button.setIconSize(QSize(20, 20))
        self.expert_button.setEnabled(False)
        self.expert_button.setToolTip("Выберите закупку для сверки задания с предложениями участников")
        top.addWidget(self.expert_button)
        effect = QGraphicsOpacityEffect(self.screen_title)
        effect.setOpacity(1)
        self.screen_title.setGraphicsEffect(effect)
        self.reveal = QPropertyAnimation(effect, b"opacity", self)
        self.reveal.setDuration(145)
        self.reveal.setStartValue(0.55)
        self.reveal.setEndValue(1.0)
        layout.addLayout(top)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.tabs = Pages()
        self.tabs.setObjectName("pages")
        self.tabs.tabBar().hide()
        self.navigation.currentRowChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.switch_section)
        self.page_scroll = QScrollArea()
        self.page_scroll.setWidgetResizable(True)
        self.page_scroll.setWidget(self.tabs)
        layout.addWidget(self.page_scroll, 1)
        self.build_feed()
        self.build_analysis()
        self.calendar = CalendarTab()
        self.calendar.opened.connect(self.open_detail)
        self.tabs.addTab(self.calendar, "Календарь сроков")
        self.build_profiles()
        self.build_settings()
        self.market = MarketPage(data_directory(self.worker.directory) / "market-draft.json")
        self.market.setEnabled(False)
        self.market.search_requested.connect(
            lambda query, online, content: self.worker.submit(
                "market", self.worker.market, query, online, content,
            )
        )
        self.market.cancel_requested.connect(self.worker.cancel_market)
        self.market.procurement.batch_requested.connect(
            lambda urls: self.worker.submit("procurement-batch", import_batch, urls)
        )
        self.market.procurement.analogues_requested.connect(
            lambda specs, cards: self.worker.submit("procurement-search", self.worker.procurement_matches, specs, cards)
        )
        self.market.procurement.cancel_requested.connect(self.worker.cancel_request)
        self.market.archive_requested.connect(lambda reference: self.worker.submit(
            "market-file", self.worker.open_market_file, reference,
        ))
        self.tabs.addTab(self.market, "Исследование рынка")
        self.portfolio = PortfolioPage()
        self.portfolio.opened.connect(self.open_detail)
        self.portfolio.edited.connect(self.edit_tracking)
        self.portfolio.removed.connect(self.remove_tracking)
        self.portfolio.revisions_requested.connect(self.request_revisions)
        self.tabs.addTab(self.portfolio, "Портфель закупок")
        self.navigation.setCurrentRow(0)
        self.find_action = QAction("Поиск по ленте", self)
        self.find_action.setShortcut(QKeySequence.StandardKey.Find)
        self.find_action.triggered.connect(self.focus_search)
        self.addAction(self.find_action)
        self.statusBar().showMessage("Инициализация")

    def switch_section(self, index: int) -> None:
        if index >= 0:
            self.navigation.setCurrentRow(index)
            self.screen_title.setText(SECTIONS[index])
            self.subtitle.setText(SUBTITLES[index])
            self.expert_button.setVisible(index in (0, 1))
            self.expert_button.setEnabled(self.row is not None and (index == 1 or self.analysis_button.isEnabled()))
            self.tabs.updateGeometry()
            self.page_scroll.horizontalScrollBar().setValue(0)
            self.page_scroll.verticalScrollBar().setValue(0)
            if self.style().styleHint(QStyle.StyleHint.SH_Widget_Animate):
                self.reveal.stop()
                self.reveal.start()

    def focus_search(self) -> None:
        self.tabs.setCurrentIndex(0)
        self.search.setFocus()
        self.search.selectAll()

    def build_feed(self) -> None:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(13)
        filter_panel = QFrame()
        filter_panel.setObjectName("card")
        panel = QVBoxLayout(filter_panel)
        panel.setContentsMargins(13, 12, 13, 12)
        panel.setSpacing(9)
        layout.addWidget(filter_panel)
        filters = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Номер, предмет, заказчик или УНП")
        self.search.setObjectName("feedSearch")
        self.search.addAction(icon("search", "#56717f"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(300)
        self.search.setAccessibleName("Поиск закупок")
        self.portal = QComboBox()
        self.portal.addItem("Все порталы")
        for portal, name in PORTALS.items():
            self.portal.addItem(name, portal.value)
        self.status = QComboBox()
        self.status.addItem("Все рабочие статусы")
        for key, name in WORKFLOWS.items():
            self.status.addItem(name, key.value)
        self.debounce = QTimer(self, singleShot=True, interval=280)
        self.debounce.timeout.connect(lambda: self.refresh_feed(True))
        self.search.textChanged.connect(lambda: self.debounce.start())
        for combo in (self.portal, self.status):
            combo.currentIndexChanged.connect(lambda: self.refresh_feed(True))
        filters.addWidget(self.search, 1)
        filters.addWidget(self.portal)
        filters.addWidget(self.status)
        panel.addLayout(filters)
        order = QHBoxLayout()
        self.feed_period = QComboBox()
        self.feed_period.setAccessibleName("Срок подачи предложений")
        for value, name in (
            ("all", "Все сроки"), ("future", "Срок не истёк"),
            ("week", "Подать в течение 7 дней"), ("unknown", "Без срока подачи"),
        ):
            self.feed_period.addItem(name, value)
        self.feed_order = QComboBox()
        self.feed_order.setAccessibleName("Порядок закупок")
        for value, name in (
            ("new", "Сначала новые"), ("deadline", "По сроку подачи"),
            ("score", "По оценке продавцу"), ("budget", "По бюджету BYN"),
        ):
            self.feed_order.addItem(name, value)
        self.feed_tracked = QCheckBox("Только из портфеля")
        for combo in (self.feed_period, self.feed_order):
            combo.currentIndexChanged.connect(lambda: self.refresh_feed(True))
            order.addWidget(combo)
        self.feed_tracked.toggled.connect(lambda: self.refresh_feed(True))
        order.addWidget(self.feed_tracked)
        order.addStretch(1)
        order.addWidget(button("Сбросить", self.reset_feed_filters))
        panel.addLayout(order)
        self.buyer_scope_label = label("", "number", wrap=True)
        self.buyer_scope_label.hide()
        layout.addWidget(self.buyer_scope_label)
        self.feed_table = table(
            ["Номер", "Предмет закупки", "Портал", "Заказчик", "Подать до", "Балл", "Статус"], 1
        )
        self.feed_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Interactive
        )
        self.feed_table.setColumnWidth(3, 145)
        self.feed_table.itemSelectionChanged.connect(self.feed_selection)
        self.feed_table.cellDoubleClicked.connect(lambda row, col: self.show_analysis())
        work = QHBoxLayout()
        work.setSpacing(12)
        listing = QVBoxLayout()
        listing.setSpacing(6)
        self.feed_caption = label("Лента закупок", "panelTitle")
        listing.addWidget(self.feed_caption)
        listing.addWidget(self.feed_table, 1)
        self.feed_empty = label("", "empty", wrap=True)
        self.feed_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.feed_empty.hide()
        self.empty_panel = QFrame()
        self.empty_panel.setObjectName("card")
        blank = QVBoxLayout(self.empty_panel)
        blank.addStretch()
        blank.addWidget(self.feed_empty)
        self.empty_action = button("Создать профиль", self.empty_feed_action, True)
        blank.addWidget(self.empty_action, 0, Qt.AlignmentFlag.AlignHCenter)
        blank.addStretch()
        self.empty_panel.hide()
        listing.addWidget(self.empty_panel, 1)
        work.addLayout(listing, 1)
        self.preview = self.build_preview()
        work.addWidget(self.preview)
        layout.addLayout(work, 1)
        foot = QHBoxLayout()
        self.workflow = QComboBox()
        self.workflow.addItem("Изменить статус…")
        for key, name in WORKFLOWS.items():
            self.workflow.addItem(name, key.value)
        self.workflow.activated.connect(self.change_workflow)
        self.folder_button = button("Папка", lambda: self.open_file("folder_path"))
        self.folder_button.setIcon(icon("folder", "#426170"))
        self.zip_button = button("ZIP", lambda: self.open_file("zip_path"))
        foot.addWidget(self.workflow)
        foot.addWidget(self.folder_button)
        foot.addWidget(self.zip_button)
        self.analysis_button = button("Анализ лотов", self.show_analysis, True)
        self.track_button = button("В портфель", lambda: self.edit_tracking(self.row))
        for action in (
            self.workflow, self.folder_button, self.zip_button, self.analysis_button, self.track_button,
        ):
            action.setEnabled(False)
        foot.addWidget(self.analysis_button)
        foot.addWidget(self.track_button)
        foot.addStretch()
        self.back = button("←", lambda: self.turn_page(-1))
        self.forward = button("→", lambda: self.turn_page(1))
        self.page_label = QLabel()
        for w in (self.back, self.page_label, self.forward):
            foot.addWidget(w)
        layout.addLayout(foot)
        self.tabs.addTab(widget, "Дашборд и лента")

    def build_preview(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(292)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 15, 14, 14)
        layout.setSpacing(12)
        layout.addWidget(label("Выбрано в ленте", "panelTitle"))
        self.preview_number = label("Выберите строку в ленте", "number", wrap=True)
        self.preview_title = label("", "selectionTitle", wrap=True)
        self.preview_buyer = label("", "muted", wrap=True)
        self.preview_deadline = label("", "deadline", wrap=True)
        self.preview_stats = label("", "muted", wrap=True)
        self.preview_tracking = label("", "number", wrap=True)
        self.preview_advice = label("", wrap=True)
        for field in (
            self.preview_number,
            self.preview_title,
            self.preview_buyer,
            self.preview_deadline,
            self.preview_stats,
            self.preview_tracking,
            self.preview_advice,
        ):
            layout.addWidget(field)
        self.preview_deadline.hide()
        self.buyer_history = button("Закупки заказчика в архиве", self.show_buyer_history)
        self.buyer_history.setEnabled(False)
        layout.addWidget(self.buyer_history)
        layout.addStretch()
        return card

    def build_analysis(self) -> None:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        line = QHBoxLayout()
        self.analysis_label = QLabel("Выберите закупку в ленте или календаре")
        line.addWidget(self.analysis_label, 1)
        self.recheck = button("Пересчитать анализ", self.reanalyze)
        self.recheck.setEnabled(False)
        line.addWidget(self.recheck)
        self.bid_button = button("Подготовить заявку", self.open_bid, primary=True)
        self.bid_button.setEnabled(False)
        line.addWidget(self.bid_button)
        self.market_button = button("Сравнить цены", self.open_market)
        self.market_button.setEnabled(False)
        line.addWidget(self.market_button)
        layout.addLayout(line)
        follow_up = QHBoxLayout()
        follow_up.addStretch()
        self.analysis_buyer_history = button("Архив заказчика", self.show_buyer_history)
        self.analysis_buyer_history.setEnabled(False)
        follow_up.addWidget(self.analysis_buyer_history)
        self.analysis_track = button("В портфель", lambda: self.edit_tracking(self.row))
        self.analysis_track.setEnabled(False)
        self.history_button = button("Редакции", lambda: self.request_revisions(self.row.id) if self.row else None)
        self.history_button.setEnabled(False)
        follow_up.addWidget(self.analysis_track)
        follow_up.addWidget(self.history_button)
        layout.addLayout(follow_up)
        self.details = QTextBrowser(openExternalLinks=True)
        self.evidence = QTextBrowser()
        self.evidence_filter = QComboBox()
        self.evidence_filter.addItem("Все требования")
        for key, label in LABELS.items():
            self.evidence_filter.addItem(label, key)
        self.evidence_filter.currentIndexChanged.connect(self.render_evidence)
        self.lot_filter = QComboBox()
        self.lot_filter.currentIndexChanged.connect(self.render_evidence)
        splitter = QSplitter()
        splitter.addWidget(self.details)
        right = QWidget()
        side = QVBoxLayout(right)
        side.setContentsMargins(8, 0, 0, 0)
        line = QHBoxLayout()
        line.addWidget(self.evidence_filter, 1)
        line.addWidget(self.lot_filter)
        side.addLayout(line)
        side.addWidget(self.evidence, 1)
        splitter.addWidget(right)
        splitter.setSizes([620, 580])
        layout.addWidget(splitter, 1)
        self.tabs.addTab(widget, "Анализ лота и требования")

    def build_profiles(self) -> None:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        line = QHBoxLayout()
        line.addWidget(button("Новый профиль", lambda: self.edit_profile(False), True))
        line.addWidget(button("Изменить", lambda: self.edit_profile(True)))
        line.addWidget(button("Удалить", self.delete_profile))
        line.addStretch()
        layout.addLayout(line)
        self.profile_table = table(
            ["Профиль", "Включён", "Порталы", "Ключевые слова", "Покупатели"], 3
        )
        self.profile_table.cellDoubleClicked.connect(lambda row, col: self.edit_profile(True))
        layout.addWidget(self.profile_table)
        self.tabs.addTab(widget, "Поисковые профили")

    def build_settings(self) -> None:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        self.form = SettingsForm()
        self.form.save.clicked.connect(self.save_settings)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.form)
        layout.addWidget(scroll, 4)
        side = QVBoxLayout()
        side.addWidget(QLabel("Журнал мониторинга"))
        self.logs = QPlainTextEdit(readOnly=True)
        self.logs.document().setMaximumBlockCount(1200)
        side.addWidget(self.logs, 1)
        layout.addLayout(side, 5)
        self.tabs.addTab(widget, "Настройки и логи")

    def ready(self) -> None:
        self.loaded = True
        if self.exiting:
            self.worker.shutdown()
            return
        self.market.restore_draft()
        self.market.procurement.restore_draft()
        self.market.setEnabled(True)
        self.tabs.setEnabled(True)
        self.run_button.setEnabled(True)
        self.scan_action.setEnabled(True)
        self.statusBar().showMessage("Готово")
        self.refresh()

    def refresh(self) -> None:
        self.worker.submit("snapshot", self.worker.snapshot)
        self.refresh_feed()
        self.refresh_portfolio()

    def refresh_portfolio(self) -> None:
        self.portfolio_generation += 1
        self.worker.submit(f"portfolio:{self.portfolio_generation}", self.worker.portfolio)

    def refresh_feed(self, reset: bool = False) -> None:
        if not self.loaded:
            return
        if reset:
            self.page = 0
        self.generation += 1
        portal, status = self.portal.currentData(), self.status.currentData()
        self.worker.submit(
            f"feed:{self.generation}",
            self.worker.feed,
            FeedFilters(
                search=self.search.text(), portal=Portal(portal) if portal else None,
                status=Workflow(status) if status else None, period=self.feed_period.currentData(),
                order=self.feed_order.currentData(), tracked=self.feed_tracked.isChecked(),
                buyer=self.buyer_scope,
            ),
            self.page,
        )

    def reset_feed_filters(self) -> None:
        self.buyer_scope = None
        self.apply_feed_defaults()

    def apply_feed_defaults(self) -> None:
        controls = (self.search, self.portal, self.status, self.feed_period, self.feed_order, self.feed_tracked)
        blockers = [QSignalBlocker(widget) for widget in controls]
        self.search.clear()
        for combo in (self.portal, self.status, self.feed_period, self.feed_order):
            combo.setCurrentIndex(0)
        self.feed_tracked.setChecked(False)
        for blocker in blockers:
            blocker.unblock()
        self.debounce.stop()
        scope = self.buyer_scope
        self.buyer_scope_label.setVisible(scope is not None)
        if scope is not None:
            identity = f"УНП {scope.unp}" if scope.unp else "точное название без УНП"
            self.buyer_scope_label.setText(f"Архив заказчика · {scope.name} · {identity}")
        self.refresh_feed(True)

    def show_buyer_history(self) -> None:
        if self.row is not None:
            self.buyer_scope = BuyerScope(self.row.buyer_name, self.row.buyer_unp)
            self.tabs.setCurrentIndex(0)
            self.apply_feed_defaults()

    def turn_page(self, step: int) -> None:
        self.page = max(0, self.page + step)
        self.refresh_feed()

    def empty_feed_action(self) -> None:
        if self.filtered():
            self.reset_feed_filters()
        elif self.profiles:
            self.scan()
        else:
            self.tabs.setCurrentIndex(3)
            self.edit_profile(False)

    def filtered(self) -> bool:
        return bool(self.search.text().strip() or self.portal.currentData() or self.status.currentData()
                    or self.feed_period.currentIndex() or self.feed_tracked.isChecked() or self.buyer_scope)

    def show_feed(self, rows: list[Tender]) -> None:
        current = self.selected
        visible_ids = {row.id for row in rows[:PAGE_SIZE]}
        self.feed_table.blockSignals(True)
        self.feed_table.clearContents()
        self.feed_table.setRowCount(min(PAGE_SIZE, len(rows)))
        for i, row in enumerate(rows[:PAGE_SIZE]):
            date = (
                row.submission_deadline.astimezone(MINSK).strftime("%d.%m.%Y %H:%M")
                if row.submission_deadline
                else "—"
            )
            for j, value in enumerate(
                (
                    row.external_id,
                    row.title,
                    PORTALS[row.portal],
                    row.buyer_name,
                    date,
                    str(row.score) if row.score else "—",
                    WORKFLOWS[row.workflow],
                )
            ):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                item.setData(Qt.ItemDataRole.UserRole, row.id)
                self.feed_table.setItem(i, j, item)
            if row.id == current:
                self.feed_table.selectRow(i)
        self.feed_table.blockSignals(False)
        self.feed_table.setVisible(bool(rows))
        self.feed_empty.setVisible(not rows)
        self.empty_panel.setVisible(not rows)
        self.preview.setVisible(bool(rows) and self.width() >= 1310 and self.height() >= 720)
        self.feed_empty.setText(
            "Совпадений нет. Измените запрос или сбросьте фильтры." if self.filtered()
            else "Закупок пока нет. Проверьте порталы по вашим профилям." if self.profiles
            else "Задайте ключевые слова и заказчиков, чтобы найти первые закупки."
        )
        self.empty_action.setText(
            "Сбросить фильтры" if self.filtered()
            else "Проверить порталы" if self.profiles else "Создать профиль"
        )
        self.feed_caption.setText(
            f"Лента закупок  ·  {min(PAGE_SIZE, len(rows))}" if rows else "Лента закупок"
        )
        if current not in visible_ids:
            self.disable_feed_actions()
            if self.tabs.currentIndex() == 0:
                self.selected = None
                self.row = None
                self.report = None
                self.update_preview(None)
                self.analysis_label.setText("Выберите закупку в ленте или календаре")
                self.details.clear()
                self.evidence.clear()
                self.recheck.setEnabled(False)
                self.bid_button.setEnabled(False)
                self.market_button.setEnabled(False)
                self.analysis_track.setEnabled(False)
                self.analysis_buyer_history.setEnabled(False)
                self.history_button.setEnabled(False)
        else:
            self.update_feed_actions()
            if self.row and any(
                row.id == self.row.id and row.revision != self.row.revision
                for row in rows[:PAGE_SIZE]
            ):
                self.select(self.row.id)
        self.back.setEnabled(self.page > 0)
        self.forward.setEnabled(len(rows) > PAGE_SIZE)
        self.page_label.setText(f"Страница {self.page + 1}")

    def feed_selection(self) -> None:
        if item := self.feed_table.item(self.feed_table.currentRow(), 0):
            self.select(item.data(Qt.ItemDataRole.UserRole))

    def disable_feed_actions(self) -> None:
        if self.tabs.currentIndex() == 0:
            self.expert_button.setEnabled(False)
        for control in (
            self.workflow, self.folder_button, self.zip_button, self.analysis_button, self.track_button,
        ):
            control.setEnabled(False)

    def update_feed_actions(self) -> None:
        item = self.feed_table.item(self.feed_table.currentRow(), 0)
        row = self.row
        if not item or not row or item.data(Qt.ItemDataRole.UserRole) != row.id:
            self.disable_feed_actions()
            return
        self.workflow.setEnabled(True)
        self.expert_button.setEnabled(True)
        self.analysis_button.setEnabled(True)
        self.track_button.setEnabled(True)
        self.track_button.setText("В портфеле" if row.follow_up is not None else "В портфель")
        self.folder_button.setEnabled(bool(row.folder_path))
        self.zip_button.setEnabled(bool(row.zip_path))

    def update_preview(self, row: Tender | None, report: Report | None = None) -> None:
        self.preview_number.setText(
            f"{PORTALS[row.portal]} · № {row.external_id}" if row else "Выберите строку в ленте"
        )
        self.preview_title.setText(row.title if row else "")
        self.preview_buyer.setText(row.buyer_name if row else "")
        self.buyer_history.setEnabled(row is not None)
        date = row.submission_deadline if row else None
        self.preview_deadline.setVisible(bool(row))
        self.preview_deadline.setText(
            f"Подать до {date.astimezone(MINSK):%d.%m.%Y %H:%M} (Минск)"
            if date
            else "Срок не опубликован"
        )
        score = f"{row.score}/100" if row and row.score is not None else "нет оценки"
        self.preview_stats.setText(f"{WORKFLOWS[row.workflow]} · {score}" if row else "")
        self.preview_tracking.clear()
        if row and row.follow_up is not None:
            tracking = FollowUp.model_validate(row.follow_up)
            lines = [f"В портфеле · {PRIORITIES[tracking.priority]} приоритет"]
            if tracking.seen_revision < row.revision:
                lines.append(f"Новая редакция № {row.revision}")
            self.preview_tracking.setText("\n".join(lines))
        if report:
            advice = report.recommendation
            self.preview_advice.setText(
                advice if len(advice) <= 235 else advice[:235].rsplit(" ", 1)[0] + "…"
            )
            self.preview_advice.setToolTip(advice)
        else:
            self.preview_advice.setText("")
            self.preview_advice.setToolTip("")

    def select(self, key: int) -> None:
        self.selected = key
        self.expert_button.setEnabled(False)
        self.row = None
        self.report = None
        self.recheck.setEnabled(False)
        self.bid_button.setEnabled(False)
        self.market_button.setEnabled(False)
        self.analysis_track.setEnabled(False)
        self.analysis_buyer_history.setEnabled(False)
        self.history_button.setEnabled(False)
        self.bid_button.setText("Подготовить заявку")
        self.disable_feed_actions()
        self.update_preview(None)
        self.preview_number.setText("Открываем карточку…")
        self.details.clear()
        self.evidence.clear()
        self.worker.submit(f"detail:{key}", self.worker.detail, key)

    def open_detail(self, key: int) -> None:
        self.select(key)
        self.show_analysis()

    def edit_tracking(self, row: Tender | None) -> None:
        if row is None or self.tracking_dialog is not None:
            return
        dialog = FollowUpDialog(row, self)
        self.tracking_dialog = dialog
        dialog.review_requested.connect(self.request_revisions)
        dialog.save_requested.connect(lambda value: self.worker.submit(
            "tracking", self.worker.save_tracking, row.id, dialog.previous, value,
        ))
        try:
            dialog.exec()
        finally:
            self.tracking_dialog = None
            dialog.deleteLater()

    def remove_tracking(self, entry: PortfolioEntry) -> None:
        self.worker.submit("untrack", self.worker.save_tracking, entry.tender.id, entry.tracking, None)

    def request_revisions(self, key: int) -> None:
        self.revision_request += 1
        self.worker.submit(f"revisions:{self.revision_request}", self.worker.revision_history, key)

    def show_analysis(self) -> None:
        self.tabs.setCurrentIndex(1)

    def open_expert(self) -> None:
        if self.row is None or self.expert_dialog is not None:
            return
        try:
            dialog = ExpertDialog(self.row, self.worker, self.settings.ocr_enabled if self.settings else True, self)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Ошибка чтения черновика", str(exc))
            return
        self.expert_dialog = dialog
        try:
            dialog.exec()
        finally:
            self.expert_dialog = None
            dialog.deleteLater()

    def render_evidence(self) -> None:
        if not self.report:
            self.evidence.clear()
            return
        kind = self.evidence_filter.currentData()
        lot = self.lot_filter.currentData()
        parts = []
        for f in self.report.findings:
            if (kind and kind != f.kind) or (lot and f.lots and lot not in f.lots):
                continue
            excerpt = escape(f.quote).replace(
                escape(f.trigger), f'<span style="background:#ffe5a7">{escape(f.trigger)}</span>', 1
            )
            parts.append(
                f"<b>{escape(LABELS[f.kind])} · {escape(f.value or f.scope)}</b><p>{excerpt}</p><small>{escape(f.source)} · {escape(f.location)}{' · OCR' if f.ocr else ''}</small><hr>"
            )
        self.evidence.setHtml("".join(parts) or "Совпадений для выбранного фильтра нет.")

    def show_detail(self, row: Tender, report: Report | None) -> None:
        self.row, self.report = row, report
        self.expert_button.setEnabled(True)
        self.bid_button.setEnabled(True)
        self.market_button.setEnabled(True)
        self.analysis_track.setEnabled(True)
        self.analysis_buyer_history.setEnabled(True)
        self.analysis_track.setText("В портфеле" if row.follow_up is not None else "В портфель")
        self.history_button.setEnabled(True)
        self.update_bid_caption()
        self.analysis_label.setText(f"№ {row.external_id} · {PORTALS[row.portal]}")
        self.details.setHtml(display_report(row, report))
        self.recheck.setEnabled(row.processed_revision == row.revision)
        self.update_feed_actions()
        self.update_preview(row, report)
        self.lot_filter.blockSignals(True)
        self.lot_filter.clear()
        self.lot_filter.addItem("Все лоты")
        lots = sorted(
            {p.lot_number for p in row.lots}
            | ({p.lot for p in report.positions if p.lot} if report else set()),
            key=lambda x: (int(x) if x.isdecimal() else 0, x),
        )
        for lot in lots:
            self.lot_filter.addItem("Лот " + lot, lot)
        self.lot_filter.blockSignals(False)
        self.render_evidence()

    def update_bid_caption(self) -> None:
        text = "Подготовить заявку"
        if self.row and self.row.bid_plan:
            plan = BidPlan.model_validate(self.row.bid_plan)
            if plan.revision == self.row.revision:
                text = f"Заявка · {DECISIONS[plan.decision]} · {len(set(plan.checked))}/{len(CHECKS)}"
            else:
                text = "Заявка · проверить новую редакцию"
        self.bid_button.setText(text)

    def open_market(self) -> None:
        if not self.row or not self.market.local.isEnabled():
            return
        lot_number = self.lot_filter.currentData()
        positions = [item for item in self.row.lots if item.lot_number == lot_number]
        item = positions[0] if len(positions) == 1 else None
        self.market.query.setText(item.name if item else self.row.title)
        if not self.market.sources and not self.market.subject.text():
            self.market.subject.setText(self.market.query.text())
            if item and item.quantity is not None:
                self.market.amount.setText(f"{item.quantity.normalize():f}")
                self.market.unit.setText(item.unit or "")
        self.tabs.setCurrentWidget(self.market)
        self.market.search(False)

    def open_bid(self) -> None:
        if self.row is None or self.exiting or self.bid_dialog is not None:
            return
        tender = self.row
        lots = [self.lot_filter.itemData(i) for i in range(1, self.lot_filter.count())]
        dialog = BidDialog(self, tender, lots, PORTALS[tender.portal])
        self.bid_dialog = dialog
        dialog.save_requested.connect(
            lambda plan: self.worker.submit(
                "bid", self.worker.save_bid, tender.id, dialog.original, plan
            )
        )
        dialog.exec()
        self.bid_dialog = None
        dialog.deleteLater()

    def reanalyze(self) -> None:
        if self.selected is not None:
            self.recheck.setEnabled(False)
            self.statusBar().showMessage("Выполняется повторный анализ")
            self.worker.submit(f"analysis:{self.selected}", self.worker.analyze, self.selected)

    def change_workflow(self, index: int) -> None:
        if index and self.selected is not None:
            self.worker.submit(
                "workflow",
                self.worker.workflow,
                self.selected,
                Workflow(self.workflow.itemData(index)),
            )
        self.workflow.setCurrentIndex(0)

    def open_file(self, field: str) -> None:
        if self.row and (location := getattr(self.row, field)):
            if not Path(location).exists() or not QDesktopServices.openUrl(
                QUrl.fromLocalFile(location)
            ):
                QMessageBox.warning(self, "Не удалось открыть", location)

    def edit_profile(self, existing: bool) -> None:
        i = self.profile_table.currentRow()
        if existing and i < 0:
            return
        row = self.profiles[i] if existing else None
        dialog = ProfileDialog(self, row)
        if dialog.exec() and dialog.result_data:
            self.worker.submit(
                "profile", self.worker.profile, dialog.result_data, row.id if row else None
            )

    def delete_profile(self) -> None:
        index = self.profile_table.currentRow()
        if index < 0:
            return
        row = self.profiles[index]
        if (
            QMessageBox.question(self, "Удаление профиля", f"Удалить профиль «{row.name}»?")
            == QMessageBox.StandardButton.Yes
        ):
            self.worker.submit("profile", self.worker.remove_profile, row.id)

    def save_settings(self) -> None:
        try:
            settings, secret = self.form.values()
        except ValueError as exc:
            QMessageBox.warning(self, "Проверьте настройки", str(exc))
            return
        self.form.save.setEnabled(False)
        self.worker.submit("settings", self.worker.settings, settings, secret)

    def complete(self, name: str, data: Any) -> None:
        if name == "market":
            results, message = data
            self.market.show_results(self.market.results if results is None else results, message)
        elif name == "procurement-batch" and not self.exiting:
            self.market.procurement.show_batch(data)
        elif name == "procurement-search" and not self.exiting:
            self.market.procurement.show_comparisons(data)
        elif name == "market-file":
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(data))):
                QMessageBox.warning(self, "Не удалось открыть файл", str(data))
        elif name == f"portfolio:{self.portfolio_generation}":
            self.portfolio.populate(data)
        elif name == f"revisions:{self.revision_request}" and not self.exiting:
            row, revisions = data
            revision_dialog = RevisionsDialog(row, revisions, self.tracking_dialog or self)
            revision_dialog.exec()
            revision_dialog.deleteLater()
        elif name in ("tracking", "untrack"):
            if name == "tracking" and self.tracking_dialog:
                self.tracking_dialog.accept()
            self.refresh()
            if self.selected == data:
                self.worker.submit(f"detail:{data}", self.worker.detail, data)
            self.statusBar().showMessage(
                "Карточка сохранена в портфель" if name == "tracking" else "Закупка убрана из портфеля"
            )
        elif name == "snapshot":
            settings, self.profiles, events, logs, next_run = data
            if self.settings is None or self.settings != settings:
                self.form.populate(settings)
            self.settings = settings
            self.meta.setText(f"Следующая проверка · {next_run}")
            self.calendar.populate(events)
            self.profile_table.setRowCount(len(self.profiles))
            for i, p in enumerate(self.profiles):
                for j, value in enumerate(
                    (
                        p.name,
                        "Да" if p.enabled else "Нет",
                        ", ".join(PORTALS[Portal(v)] for v in p.portals),
                        ", ".join(p.keywords),
                        str(len(p.buyers)),
                    )
                ):
                    self.profile_table.setItem(i, j, QTableWidgetItem(value))
            if not self.history_loaded:
                self.history_loaded = True
                lines = [
                    f"{entry.created_at.astimezone(MINSK):%d.%m %H:%M} · {entry.level.value} · {entry.message}"
                    for entry in reversed(logs)
                ]
                current = self.logs.toPlainText()
                self.logs.clear()
                self.append_log("\n".join(filter(None, (*lines, current))))
        elif name == f"feed:{self.generation}":
            self.show_feed(data)
        elif name in (f"detail:{self.selected}", f"analysis:{self.selected}"):
            self.show_detail(*data)
            if name.startswith("analysis"):
                self.refresh_feed()
                self.statusBar().showMessage("Анализ обновлён")
        elif name == "bid" and (dialog := self.bid_dialog):
            dialog.accept()
            if self.row and self.row.id == dialog.tender.id:
                self.row.bid_plan = data.model_dump(mode="json")
                self.update_bid_caption()
            self.refresh_portfolio()
            self.statusBar().showMessage("Подготовка заявки сохранена")
        elif name in ("profile", "workflow", "settings"):
            if name == "settings":
                self.form.save.setEnabled(True)
                self.form.key.clear()
                self.form.remove_key.setChecked(False)
            self.refresh()
            if name == "workflow" and self.selected is not None:
                self.worker.submit(f"detail:{self.selected}", self.worker.detail, self.selected)
            self.statusBar().showMessage("Изменения сохранены")

    def append_log(self, text: str) -> None:
        self.logs.appendPlainText(text)

    def failure(self, name: str, message: str) -> None:
        if name.startswith("expert:"):
            return  # Ошибка отображается в соответствующем редакторе документа.
        if name == "market":
            self.market.show_results(self.market.results, message)
        if name in ("procurement-batch", "procurement-search"):
            self.market.procurement.failed(message)
            self.statusBar().showMessage(message)
            return
        self.append_log(f"Ошибка · {message}")
        self.statusBar().showMessage(message)
        if name == "settings":
            self.form.save.setEnabled(True)
        if name == "bid" and self.bid_dialog:
            self.bid_dialog.set_pending(False)
            if self.selected == self.bid_dialog.tender.id:
                self.worker.submit(f"detail:{self.selected}", self.worker.detail, self.selected)
        if name == "tracking" and self.tracking_dialog:
            self.tracking_dialog.restore(message)
            return
        if name == "untrack":
            self.refresh()
        if name.startswith("analysis") and self.row:
            self.recheck.setEnabled(self.row.processed_revision == self.row.revision)
        if name == "startup":
            self.meta.setText("Не удалось открыть рабочую базу")
        if self.isVisible():
            QMessageBox.warning(self, "Ошибка", message)

    def scan(self) -> None:
        if self.loaded and not self.running and not self.exiting:
            self.worker.submit("check", self.worker.check)

    def cycle_changed(self, running: bool, message: str) -> None:
        self.running = running
        self.progress.setVisible(running)
        self.update_scan_caption()
        self.run_button.setEnabled(not running and not self.exiting)
        self.scan_action.setEnabled(not running and not self.exiting)
        self.statusBar().showMessage(message)
        self.tray.setToolTip(message)
        if not running and not self.exiting:
            self.refresh()
            if self.selected is not None:
                self.worker.submit(f"detail:{self.selected}", self.worker.detail, self.selected)

    def notify(self, key: int, number: str, title: str) -> None:
        self.alert_id = key
        self.tray.showMessage(
            f"Новая закупка № {number}", title, QSystemTrayIcon.MessageIcon.Information, 10000
        )

    def open_alert(self) -> None:
        self.restore()
        if self.alert_id is not None:
            self.open_detail(self.alert_id)

    def restore(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def can_hide(self) -> bool:
        return bool(self.settings and self.settings.minimize_to_tray and self.tray.isVisible())

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized() and self.can_hide():
            QTimer.singleShot(0, self.hide)

    def update_scan_caption(self) -> None:
        title = "Проверяем порталы…" if self.running else "Проверить порталы"
        self.run_button.setText(title if self.width() >= 1190 else "")
        self.run_button.setToolTip(title + "\n" + self.meta.text())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "preview"):
            full = self.width() >= 1190
            self.sidebar.setFixedWidth(226 if full else 66)
            self.wordmark.setVisible(full)
            self.meta.setVisible(full)
            for index, name in enumerate(SECTIONS):
                self.navigation.item(index).setText(name if full else "")
            self.update_scan_caption()
            wide = self.width() >= 1310 and self.height() >= 720
            self.preview.setVisible(wide and self.feed_table.rowCount() > 0)
            self.feed_table.setColumnHidden(3, self.width() < 1050 or (wide and self.width() < 1400))

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.shutdown_complete:
            event.accept()
            return
        event.ignore()
        if self.can_hide() and not self.exiting:
            self.hide()
        else:
            self.exit_app()

    def exit_app(self) -> None:
        if self.exiting:
            return
        if self.market.draft_timer.isActive():
            self.market.flush_draft()
        if self.market.procurement.timer.isActive():
            self.market.procurement.flush_draft()
        self.exiting = True
        self.tabs.setEnabled(False)
        self.run_button.setEnabled(False)
        self.scan_action.setEnabled(False)
        self.statusBar().showMessage("Завершаем текущие операции")
        if self.worker.isRunning():
            if self.loaded:
                self.worker.shutdown()
        else:
            self.finished()

    def finished(self) -> None:
        if self.exiting and not self.shutdown_complete:
            self.shutdown_complete = True
            logging.getLogger().removeHandler(self.handler)
            self.tray.hide()
            QTimer.singleShot(0, QApplication.quit)


def configure_app(app: QApplication) -> None:
    app.setApplicationName("RB Tender Monitor")
    app.setQuitOnLastWindowClosed(False)
    QLocale.setDefault(QLocale("ru_BY"))
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI" if sys.platform == "win32" else "DejaVu Sans", 10))
    palette = QPalette()
    for role, color in {
        QPalette.ColorRole.Window: "#f2f5f7",
        QPalette.ColorRole.WindowText: "#193749",
        QPalette.ColorRole.Base: "#ffffff",
        QPalette.ColorRole.AlternateBase: "#edf5f8",
        QPalette.ColorRole.Text: "#152e43",
        QPalette.ColorRole.Button: "#e3edf2",
        QPalette.ColorRole.ButtonText: "#152e43",
        QPalette.ColorRole.Highlight: "#d6f1eb",
        QPalette.ColorRole.HighlightedText: "#104944",
        QPalette.ColorRole.PlaceholderText: "#596f7d",
        QPalette.ColorRole.Link: "#00685d",
    }.items():
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#64748b"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#64748b"))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)


def launch(directory: Path | None = None) -> int:
    app = QApplication([])
    configure_app(app)
    window = Window(directory)
    window.show()
    return app.exec()
