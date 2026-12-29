"""Типы данных, не зависящие от неявного преобразования чисел и дат в SQLite."""

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import DateTime, Integer
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


class Portal(StrEnum):
    GIAS = "gias"
    GOSZAKUPKI = "goszakupki"


class Workflow(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"
    ARCHIVED = "archived"


class DownloadState(StrEnum):
    PENDING = "pending"
    DOWNLOADED = "downloaded"
    FAILED = "failed"


class LogLevel(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


def utc_now() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("Дата должна содержать часовой пояс")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


class FixedDecimal(TypeDecorator[Decimal]):
    """BYN в копейках, количество в миллионных долях. Никакого округления."""

    impl = Integer
    cache_ok = True

    def __init__(self, scale: int) -> None:
        super().__init__()
        self.scale = scale

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> int | None:
        if value is None:
            return None
        if not isinstance(value, (Decimal, int)) or not Decimal(value).is_finite():
            raise ValueError("Ожидается конечное десятичное число")
        numerator, denominator = Decimal(value).as_integer_ratio()
        factor: int = 10**self.scale
        units, remainder = divmod(numerator * factor, denominator)
        if remainder or not 0 <= units <= 2**63 - 1:
            raise ValueError("Недопустимая точность или диапазон числа")
        return units

    def process_result_value(self, value: int | None, dialect: Dialect) -> Decimal | None:
        return Decimal(value).scaleb(-self.scale) if value is not None else None
