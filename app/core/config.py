"""Пути локальной установки и проверяемые настройки пользователя."""

import os
from datetime import time
from enum import StrEnum
from pathlib import Path
from typing import Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

MINSK = ZoneInfo("Europe/Minsk")
GIAS_URL = "https://gias.by/gias/#/"
GOSZAKUPKI_URL = "https://goszakupki.by/"


def data_directory(override: Path | None = None) -> Path:
    if override is not None:
        return override.expanduser().resolve()
    if configured := os.getenv("RB_TENDER_HOME"):
        return Path(configured).expanduser().resolve()
    local = os.getenv("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / ".local" / "share"
    return (root / "RB Tender Monitor").resolve()


class ArchiveMode(StrEnum):
    ONLY_FOLDER = "folder"
    ONLY_ZIP = "zip"
    FOLDER = "folder"
    ZIP = "zip"
    BOTH = "both"


class AIProvider(StrEnum):
    OFF = "off"
    OPENAI = "openai"
    DEEPSEEK = "deepseek"
    OLLAMA = "ollama"


def api_key(provider: AIProvider) -> SecretStr | None:
    """Секреты не входят в сериализуемые настройки."""
    if provider in (AIProvider.OPENAI, AIProvider.DEEPSEEK):
        if value := os.getenv(f"{provider.value.upper()}_API_KEY"):
            return SecretStr(value)
        if os.name == "nt":
            from app.core.credentials import stored_key

            if value := stored_key(provider.value):
                return SecretStr(value)
    return None


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Schedule(ConfigModel):
    enabled: bool = False
    interval_minutes: int | None = Field(default=60, ge=1)
    daily_times: tuple[time, ...] = ()

    @model_validator(mode="after")
    def check_mode(self) -> Self:
        if (self.interval_minutes is not None) == bool(self.daily_times):
            raise ValueError("Укажите либо интервал, либо время запуска по Минску")
        if len(set(self.daily_times)) != len(self.daily_times):
            raise ValueError("Время запуска повторяется")
        if any(t.tzinfo or t.second or t.microsecond for t in self.daily_times):
            raise ValueError("Ожидается местное время с точностью до минуты")
        return self


class Settings(ConfigModel):
    archive_root: Path
    archive_mode: ArchiveMode = ArchiveMode.BOTH
    schedule: Schedule = Schedule()
    minimize_to_tray: bool = True
    notifications: bool = True
    ai_provider: AIProvider = AIProvider.OFF
    ai_model: str = Field(default="", max_length=128)
    ocr_enabled: bool = True
    timeout_seconds: int = Field(default=30, ge=1)
    retries: int = Field(default=3, ge=0)
    min_delay: float = Field(default=1.0, ge=0)
    max_delay: float = Field(default=3.0, ge=0)
    max_download_bytes: int = Field(default=512 * 1024 * 1024, ge=1)
    max_pages: int = Field(default=500, ge=1)

    @field_validator("archive_root")
    @classmethod
    def absolute_path(cls, path: Path) -> Path:
        if not path.is_absolute():
            raise ValueError("Укажите абсолютный путь к архивам")
        return path

    @model_validator(mode="after")
    def check_delay(self) -> Self:
        if self.min_delay > self.max_delay:
            raise ValueError("Минимальная задержка больше максимальной")
        return self
