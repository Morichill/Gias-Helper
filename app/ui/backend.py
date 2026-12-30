"""Единый цикл asyncio для SQLite, Playwright и планировщика."""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal
from sqlalchemy import or_, select

from app.analyzer.models import Report
from app.analyzer.service import AnalysisService
from app.core.bid import BidPlan
from app.core.calendar_events import DEADLINES, deadlines
from app.core.config import Settings
from app.core.credentials import save_key
from app.core.market import (
    ArchiveReference,
    MarketSource,
    archived_market_file,
    local_market,
    online_market,
)
from app.core.monitor_service import TenderMonitorService
from app.core.portfolio import FollowUp, PortfolioEntry
from app.core.procurement_search import Comparison, find_comparisons
from app.core.product_card import ProductCard
from app.core.purchase_spec import PurchaseSpec
from app.core.scheduler import MonitorScheduler
from app.core.text import norm
from app.database import repository as repo
from app.database.connection import Database
from app.database.models import Tender, TenderMatch, TenderRevision
from app.database.schemas import ProfileData
from app.database.types import Workflow, utc_now

PAGE_SIZE = 100


class Backend(QThread):
    ready = Signal()
    completed = Signal(str, object)
    failed = Signal(str, str)
    cycle = Signal(bool, str)
    alert = Signal(int, str, str)
    log = Signal(str)

    def __init__(self, directory: Path | None, notifications_supported: bool) -> None:
        super().__init__()
        self.directory = directory
        self.notifications_supported = notifications_supported
        self.closing = False

    def run(self) -> None:
        try:
            asyncio.run(self.serve())
        except Exception as exc:
            self.failed.emit("startup", str(exc))

    async def serve(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        self.tasks: set[asyncio.Task[Any]] = set()
        self.cancellable: dict[str, asyncio.Task[Any]] = {}
        self.idle = asyncio.Event()
        self.idle.set()
        self.running = False
        self.db = Database(self.directory)
        self.monitor = TenderMonitorService(self.db)
        try:
            await self.db.initialize()
            self.scheduler = MonitorScheduler(self.check)
            try:
                async with self.db.read() as session:
                    self.scheduler.configure((await repo.load_settings(session)).schedule)
                self.ready.emit()
                await self.stop.wait()
                self.scheduler.pause()
                await asyncio.gather(*self.tasks, return_exceptions=True)
                await self.idle.wait()
            finally:
                self.scheduler.close()
        finally:
            await self.db.close()

    def shutdown(self) -> None:
        self.closing = True
        self.loop.call_soon_threadsafe(self.stop_worker)

    def stop_worker(self) -> None:
        for task in self.cancellable.values():
            task.cancel()
        self.stop.set()

    def cancel_market(self) -> None:
        self.cancel_request("market")

    def cancel_request(self, name: str) -> None:
        def cancel() -> None:
            if task := self.cancellable.get(name):
                task.cancel()

        self.loop.call_soon_threadsafe(cancel)

    def finish_request(self, name: str, task: asyncio.Task[Any]) -> None:
        if self.cancellable.get(name) is task:
            del self.cancellable[name]
        if task.cancelled() and not self.closing:
            self.completed.emit(name, (None, "Поиск отменён") if name == "market" else [])

    def submit(
        self, name: str, action: Callable[..., Coroutine[Any, Any, Any]], *args: Any
    ) -> None:
        if self.closing:
            return

        async def execute() -> None:
            try:
                result = await action(*args)
            except Exception as exc:
                self.failed.emit(name, str(exc) or type(exc).__name__)
            else:
                self.completed.emit(name, result)

        def start() -> None:
            if self.closing:
                return
            task = self.loop.create_task(execute())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            if name in ("market", "procurement-batch", "procurement-search"):
                self.cancellable[name] = task
                task.add_done_callback(lambda completed: self.finish_request(name, completed))

        self.loop.call_soon_threadsafe(start)

    async def procurement_matches(
        self, specs: tuple[tuple[int, PurchaseSpec], ...], cards: tuple[ProductCard, ...],
    ) -> tuple[tuple[int, Comparison], ...]:
        limit = asyncio.Semaphore(2)

        async def compare(index: int, spec: PurchaseSpec) -> tuple[int, Comparison]:
            async with limit:
                return index, await find_comparisons(self.db, spec, cards)

        return tuple(await asyncio.gather(*(compare(index, spec) for index, spec in specs)))

    async def check(self) -> None:
        if self.running or self.closing:
            return
        self.running = True
        self.idle.clear()
        self.cycle.emit(True, "Выполняется поиск и анализ закупок")
        message = "Цикл завершён"
        try:
            cards = await self.monitor.run_cycle()
            message = f"Новых закупок: {len(cards)} · ошибок: {len(self.monitor.errors)}"
            if self.notifications_supported:
                async with self.db.write() as session:
                    settings = await repo.load_settings(session)
                    if settings.notifications:
                        profiles = await repo.list_profiles(session, enabled_only=True)
                        for card in cards:
                            row = await session.scalar(
                                select(Tender).where(
                                    Tender.portal == card.portal,
                                    Tender.external_id == card.external_id,
                                )
                            )
                            if row is None or not card.active:
                                continue
                            for profile in profiles:
                                match = await session.get(TenderMatch, (row.id, profile.id))
                                if not match or match.notified_at:
                                    continue
                                keyword = any(
                                    norm(term) in card.searchable for term in profile.keywords
                                )
                                priority = any(
                                    b.priority
                                    and (
                                        (b.buyer_unp == card.buyer_unp)
                                        if b.buyer_unp
                                        else bool(
                                            b.buyer_name
                                            and norm(b.buyer_name) in norm(card.buyer_name)
                                        )
                                    )
                                    for b in profile.buyers
                                )
                                if keyword or priority:
                                    self.alert.emit(row.id, card.external_id, card.title)
                                    match.notified_at = utc_now()
                                    break
        except Exception as exc:
            message = f"Ошибка мониторинга · {exc}"
            logging.getLogger(__name__).exception("Цикл мониторинга завершился ошибкой")
        finally:
            self.running = False
            self.idle.set()
            self.cycle.emit(False, message)

    async def snapshot(self) -> tuple[Any, ...]:
        async with self.db.read() as session:
            profiles = await repo.list_profiles(session)
            settings = await repo.load_settings(session)
            query = select(Tender).where(
                or_(Tender.follow_up.is_not(None), *(getattr(Tender, k).is_not(None) for k in DEADLINES))
            )
            events = deadlines(list(await session.scalars(query)))
            logs = await repo.recent_logs(session, 200)
        return settings, profiles, events, logs, self.scheduler.next_run()

    async def portfolio(self) -> list[PortfolioEntry]:
        async with self.db.read() as session:
            return await repo.list_portfolio(session)

    async def save_tracking(
        self, key: int, expected: FollowUp | None, tracking: FollowUp | None
    ) -> int:
        async with self.db.write() as session:
            await repo.save_follow_up(session, key, expected, tracking)
        return key

    async def revision_history(self, key: int) -> tuple[Tender, list[TenderRevision]]:
        async with self.db.read() as session:
            row = await session.get_one(Tender, key)
            return row, await repo.history(session, key)

    async def feed(self, filters: repo.FeedFilters, page: int) -> list[Tender]:
        async with self.db.read() as session:
            return await repo.browse_feed(session, filters, utc_now(), page * PAGE_SIZE, PAGE_SIZE + 1)

    async def detail(self, key: int) -> tuple[Tender, Report | None]:
        async with self.db.read() as session:
            row = await repo.get_tender(session, key)
        return row, Report.model_validate(row.analysis) if row.analysis else None

    async def analyze(self, key: int) -> tuple[Tender, Report | None]:
        await AnalysisService(self.db).process(key, force=True)
        return await self.detail(key)

    async def workflow(self, key: int, value: Workflow) -> None:
        async with self.db.write() as session:
            await repo.set_workflow(session, key, value)

    async def save_bid(self, key: int, expected: BidPlan | None, plan: BidPlan) -> BidPlan:
        async with self.db.write() as session:
            await repo.save_bid_plan(session, key, expected, plan)
        return plan

    async def market(
        self, query: str, online: bool, match_documents: bool = False,
    ) -> tuple[list[MarketSource], str]:
        if online:
            sources, errors = await online_market(self.db, query)
            suffix = " · ".join(errors[:3])
            caption = "Порталы · до 12 карточек на площадку"
        else:
            sources = await local_market(self.db, query, match_documents=match_documents)
            suffix = ""
            way = "с текстом документов" if match_documents else "по карточкам и названиям файлов"
            caption = f"Локальный архив {way} · до 500 источников"
        message = f"{caption} · найдено {len(sources)}"
        return sources, f"{message} · {suffix}" if suffix else message

    async def open_market_file(self, reference: ArchiveReference) -> Path:
        return await archived_market_file(self.db, reference)

    async def profile(self, data: ProfileData, key: int | None) -> None:
        async with self.db.write() as session:
            await repo.save_profile(session, data, key)

    async def remove_profile(self, key: int) -> None:
        async with self.db.write() as session:
            await repo.delete_profile(session, key)

    async def settings(self, data: Settings, secret: str | None) -> None:
        if secret is not None:
            await asyncio.to_thread(save_key, data.ai_provider.value, secret)
        async with self.db.write() as session:
            await repo.save_settings(session, data)
        self.scheduler.configure(data.schedule)


class UiLog(logging.Handler):
    def __init__(self, emit: Callable[[str], None]) -> None:
        super().__init__(logging.INFO)
        self.emit_line = emit

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(("httpx", "httpcore", "pypdf", "alembic")):
            return
        self.emit_line(self.format(record))
