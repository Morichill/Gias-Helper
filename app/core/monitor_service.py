"""Один цикл мониторинга. Сеть и упаковка всегда вне транзакций SQLite."""

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

from app.analyzer.report import export
from app.analyzer.service import AnalysisService
from app.archiver.manager import TenderArchiver
from app.database import repository as repo
from app.database.connection import Database
from app.database.models import SearchProfile
from app.database.types import LogLevel, Portal
from app.parsers.base import BaseTenderParser, ParsedTender, PortalError, active_status, norm
from app.parsers.gias_parser import GiasParser
from app.parsers.goszakupki_parser import GoszakupkiParser

from .config import ArchiveMode, Settings


def matches(profile: SearchProfile, card: ParsedTender) -> bool:
    contents = card.searchable
    if profile.keywords and not any(norm(k) in contents for k in profile.keywords):
        return False
    if any(norm(k) in contents for k in profile.stop_words):
        return False
    if profile.buyers_only or (profile.buyers and not profile.keywords):
        if not any(
            (
                buyer.buyer_unp == card.buyer_unp
                if buyer.buyer_unp
                else bool(buyer.buyer_name and norm(buyer.buyer_name) in norm(card.buyer_name))
            )
            for buyer in profile.buyers
        ):
            return False
    if profile.statuses and not any(
        (card.active if active_status(s) else norm(s) == norm(card.portal_status))
        for s in profile.statuses
    ):
        return False
    if profile.regions and not any(
        norm(r).split(" обл")[0] in norm(card.region or "") for r in profile.regions
    ):
        return False
    if profile.procedures and not any(
        norm(p) in norm(card.procedure or "") for p in profile.procedures
    ):
        return False
    amount = card.budget_byn
    if profile.min_budget is not None and (amount is None or amount < profile.min_budget):
        return False
    if profile.max_budget is not None and (amount is None or amount > profile.max_budget):
        return False
    return True


class TenderMonitorService:
    def __init__(
        self,
        db: Database,
        *,
        factories: dict[Portal, Callable[[Settings], BaseTenderParser]] | None = None,
    ) -> None:
        self.db = db
        self.analyzer = AnalysisService(db)
        self.factories = (
            factories
            if factories is not None
            else {Portal.GIAS: GiasParser, Portal.GOSZAKUPKI: GoszakupkiParser}
        )
        self._running = asyncio.Lock()
        self.errors: list[str] = []

    async def _log(
        self, message: str, level: LogLevel = LogLevel.INFO, key: int | None = None
    ) -> None:
        if level == LogLevel.ERROR:
            self.errors.append(message)
        logging.getLogger(__name__).log(getattr(logging, level.name), message)
        async with self.db.write() as session:
            await repo.log_event(session, level, "monitor", message, key)

    async def _analyze(
        self, key: int, profiles: set[int], folder: str | None, archive: str | None
    ) -> None:
        try:
            report = await self.analyzer.process(key, profile_ids=profiles)
            if folder:
                target = Path(folder)
            elif archive:
                target = Path(archive).with_suffix(".analysis")
            else:
                raise ValueError("Нет места для отчёта")
            await asyncio.to_thread(export, report, target)
            for item in report.coverage:
                if item.issues:
                    await self._log(
                        f"Анализ ТЗ · {item.name} · {item.issues[0]}", LogLevel.WARNING, key
                    )
        except Exception as exc:
            await self._log(
                f"Анализ ТЗ · {type(exc).__name__} · архив сохранён", LogLevel.ERROR, key
            )

    async def _process(
        self, card: ParsedTender, profiles: set[int], archiver: TenderArchiver
    ) -> bool:
        async with self.db.write() as session:
            saved = await repo.save_tender(session, card, profiles)
            row = saved.tender
            key, version = row.id, row.revision
            previous = tuple(row.documents)
            first = row.processed_revision is None
            if (
                row.source_updated_at
                and card.source_updated_at
                and row.source_updated_at > card.source_updated_at
            ):
                return False
        mode = archiver.settings.archive_mode
        has_folder = bool(row.folder_path and await asyncio.to_thread(Path(row.folder_path).is_dir))
        has_zip = bool(row.zip_path and await asyncio.to_thread(Path(row.zip_path).is_file))
        if (
            not saved.needs_processing
            and (has_folder or mode == ArchiveMode.ONLY_ZIP)
            and (has_zip or mode == ArchiveMode.ONLY_FOLDER)
        ):
            await self._analyze(key, profiles, row.folder_path, row.zip_path)
            return False
        result = await archiver.archive(card, previous)
        async with self.db.write() as session:
            current = await repo.get_tender(session, key)
            if current.revision != version or current.fingerprint != row.fingerprint:
                raise PortalError("Закупка изменилась в ходе архивации")
            by_source = {doc.source_id: doc for doc in current.documents}
            for item in result.files:
                await repo.record_download(
                    session,
                    by_source[item.source_id].id,
                    revision=version,
                    path=result.location(item),
                    size=item.size,
                    sha256=item.sha256,
                )
            await repo.finish_processing(
                session, key, version, folder=result.folder, archive=result.archive
            )
            await repo.log_event(
                session,
                LogLevel.INFO,
                "monitor",
                f"{card.portal.value} № {card.external_id}, версия {version}, файлов {len(result.files)}",
                key,
            )
        await self._analyze(key, profiles, current.folder_path, current.zip_path)
        return first

    async def _portal(
        self, parser: BaseTenderParser, profiles: list[SearchProfile], settings: Settings
    ) -> list[ParsedTender]:
        matches_by_id: dict[str, set[int]] = {}
        cards: dict[str, ParsedTender] = {}
        searches: dict[
            tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], bool], list[ParsedTender]
        ] = {}
        async with parser:
            for profile in profiles:
                if parser.portal.value not in profile.portals:
                    continue
                buyers = profile.buyers if profile.buyers_only or not profile.keywords else []
                unps = [b.buyer_unp for b in buyers if b.buyer_unp]
                names = [b.buyer_name for b in buyers if b.buyer_name and not b.buyer_unp]
                only_active = bool(
                    profile.statuses and all(active_status(s) for s in profile.statuses)
                )
                await self._log(f"{parser.portal.value} · поиск по профилю «{profile.name}»")
                query = (tuple(profile.keywords), tuple(unps), tuple(names), only_active)
                if query not in searches:
                    try:
                        searches[query] = await parser.search_tenders(
                            profile.keywords, unps, names, only_active
                        )
                    except Exception as exc:
                        detail = str(exc) if isinstance(exc, PortalError) else type(exc).__name__
                        await self._log(
                            f"{parser.portal.value} · {profile.name} · {detail}", LogLevel.ERROR
                        )
                        continue
                    for problem in parser.errors:
                        await self._log(problem, LogLevel.ERROR)
                results = searches[query]
                for card in results:
                    if matches(profile, card):
                        cards[card.external_id] = card
                        matches_by_id.setdefault(card.external_id, set()).add(profile.id)
            await parser.copy_cookies()
            archiver = TenderArchiver(settings, parser.http)
            new = []
            for key, card in cards.items():
                try:
                    if await self._process(card, matches_by_id[key], archiver):
                        new.append(card)
                except Exception as exc:
                    message = (
                        str(exc)
                        if isinstance(exc, (PortalError, RuntimeError))
                        else type(exc).__name__
                    )
                    await self._log(
                        f"{parser.portal.value} № {key} · обработка не завершена · {message[:250]}",
                        LogLevel.ERROR,
                    )
            return new

    async def run_cycle(self) -> list[ParsedTender]:
        if self._running.locked():
            raise RuntimeError("Цикл уже выполняется")
        async with self._running:
            self.errors.clear()
            await self.db.initialize()
            async with self.db.read() as session:
                profiles = await repo.list_profiles(session, enabled_only=True)
                settings = await repo.load_settings(session)
            new: list[ParsedTender] = []
            for portal, factory in self.factories.items():
                if not any(portal.value in p.portals for p in profiles):
                    continue
                try:
                    new.extend(await self._portal(factory(settings), profiles, settings))
                except Exception as exc:
                    await self._log(
                        f"{portal.value} · ошибка портала · {type(exc).__name__}", LogLevel.ERROR
                    )
            await self._log(
                f"Цикл завершён. Профилей {len(profiles)}, новых {len(new)}, ошибок {len(self.errors)}"
            )
            return new
