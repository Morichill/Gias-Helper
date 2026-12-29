"""Интеграция портфеля, редакций и локального исследования."""

import asyncio
import csv
import hashlib
import io
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from icalendar import Calendar
from sqlalchemy import Connection, select

from app.core.bid import BidPlan, LotQuote
from app.core.calendar_events import FOLLOW_UP, deadlines, export_ics
from app.core.market import (
    MarketSource,
    MarketStudy,
    archived_market_file,
    local_market,
    market_csv,
    online_market,
)
from app.core.portfolio import FollowUp, PortfolioEntry, portfolio_csv
from app.core.revisions import compare_revisions
from app.database import repository as repo
from app.database.connection import Database
from app.database.models import Tender, TenderDocument
from app.database.schemas import TenderData
from app.database.types import DownloadState, Workflow, utc_now
from app.ui.market_draft import DraftStore, MarketDraft
from tests.test_database import CARD, DOC, ITEM


class WorkspaceDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.db = Database(self.path)
        await self.db.initialize()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        self.directory.cleanup()

    async def test_upgrade_preserves_existing_work_and_scheduler(self) -> None:
        async with self.db.write() as session:
            kept = await repo.save_tender(session, CARD)
            new = await repo.save_tender(session, CARD.model_copy(update={"external_id": "untracked"}))
            await repo.set_workflow(session, kept.tender.id, Workflow.IN_PROGRESS)
            await repo.save_bid_plan(session, kept.tender.id, None, BidPlan(revision=1, notes="Заявка"))

        def downgrade(connection: Connection) -> None:
            config = Config()
            path = Path(__file__).parents[1] / "app" / "database" / "migrations"
            config.set_main_option("script_location", str(path).replace("%", "%%"))
            config.attributes["connection"] = connection
            command.downgrade(config, "0004")

        async with self.db.engine.execution_options(write=True).begin() as connection:
            await connection.run_sync(downgrade)
        await self.db.initialize()
        async with self.db.read() as session:
            entries = await repo.list_portfolio(session)
            self.assertEqual([entry.tender.id for entry in entries], [kept.tender.id])
            self.assertEqual(entries[0].tracking.seen_revision, 1)
            self.assertEqual((entries[0].tender.bid_plan or {}).get("notes"), "Заявка")
            self.assertIsNone((await session.get_one(Tender, new.tender.id)).follow_up)
            self.assertIsNotNone(await repo.load_settings(session))

    async def test_two_writes_cannot_overwrite_and_portal_update_noted(self) -> None:
        async with self.db.write() as session:
            saved = await repo.save_tender(session, CARD)

        async def write(notes: str) -> None:
            async with self.db.write() as session:
                await repo.save_follow_up(session, saved.tender.id, None, FollowUp(seen_revision=1, notes=notes))

        results = await asyncio.gather(write("Первое окно"), write("Второе окно"), return_exceptions=True)
        self.assertEqual(sum(isinstance(item, ValueError) for item in results), 1)
        async with self.db.write() as session:
            await repo.save_tender(session, CARD.model_copy(update={"title": "Изменённая карточка"}))
        async with self.db.read() as session:
            entry, = await repo.list_portfolio(session)
            self.assertTrue(entry.changed)
            self.assertIn(entry.tracking.notes, ("Первое окно", "Второе окно"))
            history = await repo.history(session, saved.tender.id)
        latest, earlier = (TenderData.model_validate(item.snapshot) for item in history)
        self.assertEqual(compare_revisions(earlier, latest)[0].after, "Изменённая карточка")
        async with self.db.write() as session:
            await repo.save_follow_up(session, saved.tender.id, entry.tracking, None)
            self.assertEqual(await repo.list_portfolio(session), [])

    async def test_document_search_and_all_day_action(self) -> None:
        async with self.db.write() as session:
            item = await repo.save_tender(session, CARD)
            doc = await session.scalar(select(TenderDocument).where(TenderDocument.tender_id == item.tender.id))
            assert doc is not None
            doc.extracted_text = "Условия. Контрольный магнитный индикатор поставляется покупателю."
            await repo.save_follow_up(
                session, item.tender.id, None,
                FollowUp(seen_revision=1, action="Уточнить поставку", due=date(2027, 1, 15)),
            )
        self.assertEqual(await local_market(self.db, "магнитный индикатор"), [])
        target, = await local_market(self.db, "магнитный индикатор", match_documents=True)
        self.assertEqual(target.title, DOC.filename)
        self.assertIn("магнитный индикатор", target.excerpt)
        async with self.db.read() as session:
            row = await session.get_one(Tender, item.tender.id)
        events = deadlines([row])
        current = next(event for event in events if event.kind == FOLLOW_UP)
        self.assertEqual(current.caption, "Уточнить поставку")
        export = self.path / "action.ics"
        export_ics(events, export)
        records = Calendar.from_ical(export.read_bytes()).walk("VEVENT")
        self.assertIn(date(2027, 1, 15), [event.decoded("DTSTART") for event in records])
        self.assertEqual(len({str(event["UID"]) for event in records}), len(records))

    async def test_archive_file_is_resolved_by_record_and_checksum(self) -> None:
        path = self.path / "требования.txt"
        source = b"Public test document"
        path.write_bytes(source)
        async with self.db.write() as session:
            saved = await repo.save_tender(session, CARD)
            doc = await session.scalar(select(TenderDocument).where(TenderDocument.tender_id == saved.tender.id))
            assert doc is not None
            doc.state = DownloadState.DOWNLOADED
            doc.downloaded_at = utc_now()
            doc.local_path = str(path)
            doc.sha256 = hashlib.sha256(source).hexdigest()
            doc.size_bytes = len(source)
        attachments = [item for item in await local_market(self.db, CARD.external_id) if item.kind == "document"]
        locator = attachments[0].archive
        assert locator is not None
        self.assertEqual(await archived_market_file(self.db, locator), path.resolve())
        path.write_text("changed")
        with self.assertRaisesRegex(ValueError, "содержимое|Содержимое"):
            await archived_market_file(self.db, locator)
        unknown = locator.model_copy(update={"file_id": "not-in-the-archive"})
        with self.assertRaisesRegex(ValueError, "нет"):
            await archived_market_file(self.db, unknown)

    async def test_feed_filters_before_sorting_and_pagination(self) -> None:
        now = utc_now()
        async with self.db.write() as session:
            for number, days, amount in (("sub1", 1, None), ("sub2", 7, "10"), ("sub3", 9, "1000"),
                                         ("sub4", -1, "2000"), ("sub5", None, "20"), ("sub6", 2, "50")):
                work = await repo.save_tender(session, CARD.model_copy(update={
                    "external_id": number,
                    "title": "Счётчики медицинские",
                    "buyer_name": "Городская больница",
                    "submission_deadline": now + timedelta(days=days) if days is not None else None,
                    "budget_byn": Decimal(amount) if amount else None,
                    "amount": Decimal(amount) if amount else None,
                }))
                if number == "sub6":
                    await repo.save_follow_up(session, work.tender.id, None, FollowUp(seen_revision=1))
        async with self.db.read() as session:
            settings = repo.FeedFilters(search="больница СЧЕТЧИКИ", period="week", order="budget")
            first = await repo.browse_feed(session, settings, now, offset=0, limit=2)
            second = await repo.browse_feed(session, settings, now, offset=2, limit=2)
            self.assertEqual([row.external_id for row in first + second], ["sub6", "sub2", "sub1"])
            tracked = await repo.browse_feed(session, repo.FeedFilters(tracked=True), now, 0, 10)
            self.assertEqual([row.external_id for row in tracked], ["sub6"])
            unknown = await repo.browse_feed(session, repo.FeedFilters(period="unknown"), now, 0, 10)
            self.assertEqual([row.external_id for row in unknown], ["sub5"])

    async def test_buyer_history_keys_same_name_organizations_by_registry_number(self) -> None:
        async with self.db.write() as session:
            for number, name, unp in (
                ("A", "Больница № 2", "100000001"),
                ("B", "ГУ Больница № 2", "100000001"),
                ("C", "Больница № 2", "100000002"),
                ("D", "БОЛЬНИЦА  № 2", None),
                ("E", "Больница № 22", None),
            ):
                await repo.save_tender(session, CARD.model_copy(update={
                    "external_id": number, "buyer_name": name, "buyer_unp": unp,
                }))
        async with self.db.read() as session:
            precise = repo.FeedFilters(buyer=repo.BuyerScope("Больница № 2", "100000001"))
            rows = await repo.browse_feed(session, precise, utc_now(), 0, 100)
            self.assertEqual([row.external_id for row in rows], ["B", "A"])
            by_name = repo.FeedFilters(buyer=repo.BuyerScope("Больница № 2"))
            rows = await repo.browse_feed(session, by_name, utc_now(), 0, 100)
            self.assertEqual([row.external_id for row in rows], ["D"])

    async def test_portal_startup_failure_does_not_discard_results_from_second_portal(self) -> None:
        from app.parsers.base import ParsedTender

        class Offline:
            portal = CARD.portal

            async def __aenter__(self) -> None:
                raise OSError("browser unavailable")

            async def __aexit__(self, *exc: object) -> None:
                pass

        class Available:
            portal = CARD.portal
            errors: list[str] = []

            async def __aenter__(self) -> None:
                pass

            async def __aexit__(self, *exc: object) -> None:
                pass

            async def search_tenders(self, *args: object, **kwargs: object) -> list[ParsedTender]:
                data = CARD.model_dump()
                data["url"] = "https://gias.by/001"
                data["documents"][0]["url"] = "https://gias.by/tz"
                return [ParsedTender.model_validate(data)]

        with (
            patch("app.core.market.GiasParser", return_value=Offline()),
            patch("app.core.market.GoszakupkiParser", return_value=Available()),
        ):
            sources, errors = await online_market(self.db, CARD.external_id)
        self.assertTrue(sources)
        self.assertIn("browser unavailable", errors[0])


class WorkspaceTests(unittest.TestCase):
    def test_revision_diff_detects_lot_amount_and_document_replacement(self) -> None:
        changed_lot = ITEM.model_copy(update={"quantity": Decimal("12")})
        changed_doc = DOC.model_copy(update={"url": "https://gias.by/attachment/new"})
        update = CARD.model_copy(update={"lots": (changed_lot,), "documents": (changed_doc,)})
        diff = compare_revisions(CARD, update)
        self.assertEqual({change.attribute for change in diff}, {"Количество", "Обновлён"})
        self.assertIn("адрес файла изменён", diff[1].after)
        self.assertEqual(compare_revisions(update, update), [])
        with self.assertRaises(ValueError):
            compare_revisions(CARD, update.model_copy(update={"external_id": "другая карточка"}))

    def test_csv_quotes_protect_formulas_and_preserve_values(self) -> None:
        source = MarketSource(
            kind="quote", title="=1+2", origin='Запись; "с кавычкой"', amount=Decimal("3.01"),
            quantity=Decimal("2"), unit="шт", included=False,
        )
        rows = list(csv.reader(io.StringIO(market_csv(MarketStudy(sources=(source,)))), delimiter=";"))
        row = dict(zip(rows[0], rows[1], strict=True))
        self.assertEqual(row["Название"], "'=1+2")
        self.assertEqual(row["Источник"], source.origin)
        self.assertEqual(row["BYN за единицу"], "1,5050")
        self.assertEqual(row["Участие в расчёте"], "Исключён вручную")
        tender = Tender(
            id=3, portal=CARD.portal, external_id="4991996", title=CARD.title, buyer_name=CARD.buyer_name,
            url=CARD.url, workflow=Workflow.NEW, revision=1,
        )
        plan = PortfolioEntry(tender, FollowUp(seen_revision=1, notes="@проверить"))
        self.assertIn("'@проверить", portfolio_csv([plan], utc_now()))

    def test_lot_totals_are_reported_only_after_all_selected_lots_have_values(self) -> None:
        complete = BidPlan(
            revision=1, lots=("1", "2"), by_lot=True, target_margin=Decimal("25"),
            quotes=(
                LotQuote(lot="1", price=Decimal("60"), costs=Decimal("30")),
                LotQuote(lot="2", price=Decimal("60"), costs=Decimal("60")),
            ),
        )
        self.assertEqual(complete.total("price"), Decimal("120"))
        self.assertEqual(complete.floor_price, Decimal("120"))
        incomplete = complete.model_copy(update={"quotes": complete.quotes[:1]})
        self.assertIsNone(incomplete.total("price"))
        self.assertIsNone(incomplete.floor_price)
        self.assertEqual(BidPlan.model_validate_json(complete.model_dump_json()), complete)

    def test_draft_reopening_and_conflict_do_not_overwrite_second_window(self) -> None:
        with TemporaryDirectory() as work:
            path = Path(work) / "market-draft.json"
            first = DraftStore(path)
            second = DraftStore(path)
            self.assertIsNone(first.read())
            self.assertIsNone(second.read())
            draft = MarketDraft(subject="Исследование", quantity="12,")
            first.write(draft)
            with self.assertRaisesRegex(OSError, "изменился"):
                second.write(MarketDraft(subject="Чужой черновик"))
            self.assertEqual(DraftStore(path).read(), draft)
