"""Редактирование профилей и настроек приложения."""

from datetime import datetime
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.config import AIProvider, ArchiveMode, Schedule, Settings
from app.database.models import SearchProfile
from app.database.schemas import BuyerData, ProfileData
from app.database.types import Portal


def split(value: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(x.strip() for x in value.split(";") if x.strip()))


class ProfileDialog(QDialog):
    def __init__(self, parent: QWidget, profile: SearchProfile | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Поисковый профиль")
        self.resize(620, 520)
        self.result_data: ProfileData | None = None
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel("Разделяйте значения точкой с запятой. Пустое поле снимает фильтр.")
        )
        form = QFormLayout()
        layout.addLayout(form)
        self.fields = {}
        for key, label in (
            ("name", "Название"),
            ("keywords", "Ключевые слова"),
            ("stop_words", "Стоп-слова"),
            ("regions", "Регионы"),
            ("procedures", "Виды процедур"),
            ("statuses", "Статусы портала"),
            ("min_budget", "Бюджет от, BYN"),
            ("max_budget", "Бюджет до, BYN"),
        ):
            value = (
                getattr(profile, key, None)
                if profile
                else ("Прием предложений; Активные" if key == "statuses" else None)
            )
            entry = QLineEdit(
                "; ".join(value)
                if isinstance(value, list)
                else str(value)
                if value is not None
                else ""
            )
            self.fields[key] = entry
            form.addRow(label, entry)
        self.buyers = QLineEdit()
        self.buyers.setPlaceholderText("100027309; Белмедтехника")
        self.normal_buyers = QLineEdit()
        if profile:
            for priority, field in ((True, self.buyers), (False, self.normal_buyers)):
                field.setText(
                    "; ".join(
                        (b.buyer_unp or b.buyer_name or "")
                        for b in profile.buyers
                        if b.priority == priority
                    )
                )
        form.addRow("Приоритетные покупатели", self.buyers)
        form.addRow("Остальные покупатели", self.normal_buyers)
        self.enabled = QCheckBox("Профиль включён")
        self.enabled.setChecked(profile.enabled if profile else True)
        self.only = QCheckBox("Ограничить поиск списком покупателей")
        self.only.setChecked(bool(profile and profile.buyers_only))
        self.portals = []
        line = QHBoxLayout()
        for portal, name in ((Portal.GIAS, "ГИАС"), (Portal.GOSZAKUPKI, "Госзакупки")):
            box = QCheckBox(name)
            box.setChecked(profile is None or portal.value in profile.portals)
            self.portals.append((portal, box))
            line.addWidget(box)
        form.addRow("Порталы", line)
        form.addRow(self.enabled)
        form.addRow(self.only)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def validate(self) -> None:
        try:
            values = {}
            for key, entry in self.fields.items():
                txt = entry.text().strip()
                values[key] = (
                    txt
                    if key == "name"
                    else (txt.replace(",", ".") or None)
                    if "budget" in key
                    else split(txt)
                )
            buyers = []
            for field, priority in ((self.buyers, True), (self.normal_buyers, False)):
                for value in split(field.text()):
                    identity = (
                        {"buyer_unp": value}
                        if value.isascii()
                        and len(value) == 9
                        and value.isalnum()
                        and any(c.isdigit() for c in value)
                        else {"buyer_name": value}
                    )
                    buyers.append(BuyerData.model_validate({**identity, "priority": priority}))
            self.result_data = ProfileData.model_validate(
                {
                    **values,
                    "buyers": buyers,
                    "enabled": self.enabled.isChecked(),
                    "buyers_only": self.only.isChecked(),
                    "portals": [p for p, box in self.portals if box.isChecked()],
                }
            )
        except ValidationError as exc:
            QMessageBox.warning(
                self,
                "Проверьте поля",
                "\n".join(
                    f"{e['loc'][0] if e['loc'] else 'Профиль'} · {e['msg']}" for e in exc.errors()
                ),
            )
            return
        self.accept()


class SettingsForm(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.data: Settings | None = None
        form = QFormLayout(self)
        self.folder = QLineEdit()
        choose = QPushButton("Выбрать…")
        choose.clicked.connect(self.choose)
        line = QHBoxLayout()
        line.addWidget(self.folder, 1)
        line.addWidget(choose)
        form.addRow("Папка архивов", line)
        self.mode = QComboBox()
        for label, mode in (
            ("Папка и ZIP", ArchiveMode.BOTH),
            ("Только папка", ArchiveMode.ONLY_FOLDER),
            ("Только ZIP", ArchiveMode.ONLY_ZIP),
        ):
            self.mode.addItem(label, mode.value)
        form.addRow("Режим хранения", self.mode)
        self.schedule = QCheckBox("Автоматический поиск включён")
        form.addRow(self.schedule)
        self.pattern = QComboBox()
        self.pattern.addItems(["Через интервал", "В заданное время"])
        self.pattern.currentIndexChanged.connect(self.update_schedule)
        form.addRow("Расписание", self.pattern)
        self.minutes = QSpinBox()
        self.minutes.setRange(1, 525600)
        self.minutes.setSuffix(" мин")
        form.addRow("Интервал", self.minutes)
        self.times = QLineEdit()
        self.times.setPlaceholderText("09:00; 14:00")
        form.addRow("Время по Минску", self.times)
        self.tray = QCheckBox("Скрывать в трей при сворачивании или закрытии")
        self.notifications = QCheckBox("Уведомлять о новых подходящих закупках")
        self.ocr = QCheckBox("Распознавать сканы Windows OCR")
        for field in (self.tray, self.notifications, self.ocr):
            form.addRow(field)
        self.provider = QComboBox()
        self.provider.addItems(list(AIProvider))
        self.provider.currentTextChanged.connect(self.update_provider)
        self.model = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Введите новый ключ")
        self.remove_key = QCheckBox("Удалить сохранённый ключ выбранного провайдера")
        form.addRow("Поставщик ИИ", self.provider)
        form.addRow("Модель", self.model)
        form.addRow("API-ключ Windows", self.key)
        form.addRow(self.remove_key)
        self.save = QPushButton("Сохранить настройки")
        self.save.setObjectName("primary")
        form.addRow(self.save)

    def choose(self) -> None:
        if path := QFileDialog.getExistingDirectory(self, "Папка архивов", self.folder.text()):
            self.folder.setText(path)

    def update_schedule(self) -> None:
        self.minutes.setEnabled(self.pattern.currentIndex() == 0)
        self.times.setEnabled(self.pattern.currentIndex() == 1)

    def update_provider(self) -> None:
        self.key.clear()
        self.remove_key.setChecked(False)
        enabled = self.provider.currentText() in ("openai", "deepseek")
        self.key.setEnabled(enabled)
        self.remove_key.setEnabled(enabled)
        self.model.setEnabled(self.provider.currentText() != "off")

    def populate(self, settings: Settings) -> None:
        self.data = settings
        self.folder.setText(str(settings.archive_root))
        self.mode.setCurrentIndex(self.mode.findData(settings.archive_mode.value))
        self.schedule.setChecked(settings.schedule.enabled)
        self.pattern.setCurrentIndex(int(settings.schedule.interval_minutes is None))
        self.minutes.setValue(settings.schedule.interval_minutes or 60)
        self.times.setText("; ".join(t.strftime("%H:%M") for t in settings.schedule.daily_times))
        self.tray.setChecked(settings.minimize_to_tray)
        self.notifications.setChecked(settings.notifications)
        self.ocr.setChecked(settings.ocr_enabled)
        self.provider.setCurrentText(settings.ai_provider.value)
        self.model.setText(settings.ai_model)
        self.update_schedule()
        self.update_provider()

    def values(self) -> tuple[Settings, str | None]:
        assert self.data
        daily = self.pattern.currentIndex() == 1
        schedule = Schedule(
            enabled=self.schedule.isChecked(),
            interval_minutes=None if daily else self.minutes.value(),
            daily_times=tuple(
                datetime.strptime(x, "%H:%M").time() for x in split(self.times.text())
            )
            if daily
            else (),
        )
        provider = AIProvider(self.provider.currentText())
        model = self.model.text().strip()
        if provider != AIProvider.OFF and not model:
            raise ValueError("Укажите имя модели")
        secret = (
            (self.key.text().strip() or ("" if self.remove_key.isChecked() else None))
            if self.key.isEnabled()
            else None
        )
        settings = Settings.model_validate(
            {
                **self.data.model_dump(),
                "archive_root": str(Path(self.folder.text().strip())),
                "archive_mode": self.mode.currentData(),
                "schedule": schedule,
                "minimize_to_tray": self.tray.isChecked(),
                "notifications": self.notifications.isChecked(),
                "ocr_enabled": self.ocr.isChecked(),
                "ai_provider": provider,
                "ai_model": model,
            }
        )
        return settings, secret
