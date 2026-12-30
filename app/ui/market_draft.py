"""Автосохранение последнего исследования в каталоге данных приложения."""

from pathlib import Path

from app.core.market import MarketSource
from app.database.schemas import Input

from .files import JsonDraftStore


class MarketDraft(Input):
    subject: str = ""
    quantity: str = ""
    unit: str = ""
    sources: tuple[MarketSource, ...] = ()


class DraftStore(JsonDraftStore[MarketDraft]):
    def __init__(self, path: Path) -> None:
        super().__init__(path, MarketDraft)
