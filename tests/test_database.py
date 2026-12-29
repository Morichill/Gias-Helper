import asyncio
import unittest
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.bid import BidPlan
from app.core.config import MINSK, AIProvider, Schedule, Settings, api_key
from app.database import repository as repo
from app.database.connection import Database
from app.database.models import BuyerWatchlist, LotItem, TenderDocument, TenderMatch, TenderRevision
from app.database.schemas import BuyerData, DocumentData, LotData, ProfileData, TenderData
from app.database.types import DownloadState, LogLevel, Portal, Workflow

DEADLINE = datetime(2026, 8, 20, 1, 15, tzinfo=MINSK)
DOC = DocumentData(source_id="tz", url="https://example.org/tz", filename="ТЗ.pdf")
ITEM = LotData(lot_number="1", name="Насос", quantity=Decimal("3.000001"), unit="шт.")
CARD = TenderData(
    portal=Portal.GIAS,
    external_id="001",
    title="Насосы",
    url="https://example.org/001",
    buyer_name="Заказчик",
    buyer_unp="012345678",
    portal_status="Прием предложений",
    budget_byn=Decimal("1000.01"),
    submission_deadline=DEADLINE,
    documents=(DOC,),
    lots=(ITEM,),
)


class ValidationTests(unittest.TestCase):
    def test_schedule(self) -> None:
        self.assertEqual(Schedule(interval_minutes=15).interval_minutes, 15)
        with self.assertRaises(ValidationError):
            Schedule(interval_minutes=0)
        with self.assertRaises(ValidationError):
            Schedule(interval_minutes=None)
        with self.assertRaises(ValidationError):
            Schedule(daily_times=(time(9),))
        with self.assertRaises(ValidationError):
            Schedule(interval_minutes=None, daily_times=(time(9), time(9)))

    def test_profile(self) -> None:
        with self.assertRaises(ValidationError):
            BuyerData()
        with self.assertRaises(ValidationError):
            BuyerData(buyer_unp="0000012")
        with self.assertRaises(ValidationError):
            ProfileData(name="A", min_budget=Decimal("20"), max_budget=Decimal("10"))
        with self.assertRaises(ValidationError):
            ProfileData(name="A", buyers_only=True)
        with self.assertRaises(ValidationError):
            ProfileData(
                name="A", buyers=(BuyerData(buyer_name="Банк"), BuyerData(buyer_name="банк"))
            )

    def test_card(self) -> None:
        for bad in (
            {"budget_byn": "1.001"},
            {"budget_byn": -1},
            {"submission_deadline": "2026-03-01T10:00"},
            {"documents": (DOC, DOC)},
            {"lots": (ITEM, ITEM)},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                TenderData.model_validate({**CARD.model_dump(), **bad})
        with self.assertRaises(ValidationError):
            TenderData.model_validate(CARD.model_dump(exclude={"documents"}))


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Database(Path(temporary.name) / "База данных")
        self.addAsyncCleanup(self.db.close)
        await self.db.initialize()

    async def test_config_persistence(self) -> None:
        schedule = Schedule(enabled=True, interval_minutes=None, daily_times=(time(9), time(14)))
        settings = Settings(
            archive_root=self.db.directory, schedule=schedule, ai_provider=AIProvider.OPENAI
        )
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}):
            self.assertIsNotNone(api_key(settings.ai_provider))
            async with self.db.write() as session:
                await repo.save_settings(session, settings)
            await self.db.close()
            await self.db.initialize()
            async with self.db.read() as session:
                self.assertEqual(await session.scalar(text("PRAGMA journal_mode")), "wal")
                self.assertEqual(await session.scalar(text("PRAGMA foreign_keys")), 1)
                self.assertEqual(
                    await session.scalar(text("SELECT version_num FROM alembic_version")), "0004"
                )
                self.assertEqual(await repo.load_settings(session), settings)
                payload = await session.scalar(text("SELECT payload FROM app_settings"))
                self.assertNotIn("test-key", str(payload))

    async def test_money_quantity_dates(self) -> None:
        async with self.db.write() as session:
            key = (await repo.save_tender(session, CARD)).tender.id
        async with self.db.read() as session:
            self.assertEqual(await session.scalar(text("SELECT budget_byn FROM tenders")), 100001)
            row = await repo.get_tender(session, key)
            self.assertEqual(row.budget_byn, CARD.budget_byn)
            self.assertEqual(row.lots[0].quantity, ITEM.quantity)
            self.assertEqual(row.buyer_unp, "012345678")
            self.assertEqual(row.submission_deadline, DEADLINE.astimezone(UTC))
            self.assertIsNotNone(row.submission_deadline)
            assert row.submission_deadline
            self.assertEqual(row.submission_deadline.tzinfo, UTC)
            day = timedelta(days=1)
            self.assertFalse(await repo.deadlines(session, DEADLINE - day, DEADLINE))
            self.assertEqual(await repo.deadlines(session, DEADLINE, DEADLINE + day), [row])

    async def test_bid_plan_survives_portal_update_and_rejects_stale_saves(self) -> None:
        plan = BidPlan(
            revision=1, decision="prepare", lots=("1",), checked=("requirements",),
            price=Decimal("1000.01"), costs=Decimal("800.01"), notes="Запросить паспорт изделия",
        )
        self.assertEqual(plan.estimate, "Прибыль 200.00 BYN · Маржа 20.00%")
        async with self.db.write() as session:
            tender = (await repo.save_tender(session, CARD)).tender
            key = tender.id
            await repo.save_bid_plan(session, key, None, plan)
        async with self.db.write() as session:
            with self.assertRaisesRegex(ValueError, "в другом окне"):
                await repo.save_bid_plan(session, key, None, plan)
            await repo.save_tender(session, CARD.model_copy(update={"title": "Уточнённая закупка"}))
        async with self.db.write() as session:
            row = await repo.get_tender(session, key)
            self.assertEqual(BidPlan.model_validate(row.bid_plan), plan)
            with self.assertRaisesRegex(ValueError, "Закупка обновилась"):
                await repo.save_bid_plan(session, key, plan, plan)

    async def test_duplicate_and_changed_docs(self) -> None:
        async with self.db.write() as session:
            first = await repo.save_tender(session, CARD)
            self.assertTrue(first.created and first.changed and first.needs_processing)
            row = first.tender
            key, doc_id = row.id, row.documents[0].id
            await repo.set_workflow(session, key, Workflow.SUBMITTED)
            row.notes = "Подано"
            with self.assertRaises(ValueError):
                await repo.finish_processing(session, key, 1, archive=Path("data.zip"))
            await repo.record_download(
                session, doc_id, revision=1, path=Path("tz.pdf"), size=10, sha256="a" * 64
            )
            row.score = 85
            await repo.finish_processing(session, key, 1, archive=Path("data.zip"))
        async with self.db.write() as session:
            duplicate = await repo.save_tender(session, CARD)
            self.assertFalse(duplicate.created or duplicate.changed or duplicate.needs_processing)
            self.assertEqual(duplicate.tender.score, 85)
            self.assertEqual(len(await repo.history(session, key)), 1)
        updated = CARD.model_copy(update={"submission_deadline": DEADLINE + timedelta(days=1)})
        async with self.db.write() as session:
            result = await repo.save_tender(session, updated)
            self.assertTrue(result.changed and result.needs_processing)
            self.assertEqual(result.tender.documents[0].state, DownloadState.DOWNLOADED)
            self.assertEqual(result.tender.workflow, Workflow.SUBMITTED)
            self.assertEqual(result.tender.notes, "Подано")
            self.assertIsNone(result.tender.score)
        async with self.db.write() as session:
            new_doc = DOC.model_copy(update={"source_version": "v2"})
            changed = await repo.save_tender(
                session, updated.model_copy(update={"documents": (new_doc,)})
            )
            self.assertEqual(changed.tender.documents[0].state, DownloadState.PENDING)
            self.assertIsNone(changed.tender.documents[0].sha256)
            snapshots = await repo.history(session, key)
            self.assertEqual([x.revision for x in snapshots], [3, 2, 1])
            self.assertEqual(TenderData.model_validate(snapshots[-1].snapshot), CARD)
            with self.assertRaises(ValueError):
                await repo.record_download(
                    session, doc_id, revision=2, path=Path("old"), size=10, sha256="b" * 64
                )

    async def test_feed_then_details(self) -> None:
        async with self.db.write() as session:
            row = (await repo.save_tender(session, CARD)).tender
            row.documents[0].extracted_text = "Условия оплаты"
        async with self.db.read() as session:
            feed = await repo.list_tenders(session)
            details = await repo.get_tender(session, feed[0].id)
        self.assertEqual(details.lots[0].name, "Насос")
        self.assertEqual(details.documents[0].extracted_text, "Условия оплаты")
        async with self.db.write() as session:
            same = await repo.save_tender(session, CARD)
            details = await repo.get_tender(session, same.tender.id)
            self.assertEqual(details.documents[0].extracted_text, "Условия оплаты")

    async def test_normalization_and_removals(self) -> None:
        second = DOC.model_copy(update={"source_id": "other"})
        data = TenderData.model_validate(
            {**CARD.model_dump(), "documents": [DOC, second], "budget_byn": "12.0", "amount": None}
        )
        same = TenderData.model_validate(
            {**data.model_dump(), "documents": [second, DOC], "budget_byn": "12.00"}
        )
        async with self.db.write() as session:
            first = await repo.save_tender(session, data)
            self.assertFalse((await repo.save_tender(session, same)).changed)
            await repo.save_tender(session, data.model_copy(update={"documents": (), "lots": ()}))
            key = first.tender.id
        async with self.db.read() as session:
            record = await repo.get_tender(session, key)
            self.assertEqual((record.lots, record.documents), ([], []))
            self.assertEqual(len(await repo.history(session, key)), 2)

    async def test_outdated_card(self) -> None:
        async with self.db.write() as session:
            await repo.save_tender(session, CARD.model_copy(update={"source_updated_at": DEADLINE}))
            stale = CARD.model_copy(
                update={"title": "Старая", "source_updated_at": DEADLINE - timedelta(hours=1)}
            )
            result = await repo.save_tender(session, stale)
            self.assertFalse(result.changed)
            self.assertEqual(result.tender.title, CARD.title)

    async def test_profiles_and_cascades(self) -> None:
        buyer = BuyerData(buyer_unp="012345678")
        data = ProfileData(name="Минск", keywords=("насос",), buyers=(buyer,), buyers_only=True)
        async with self.db.write() as session:
            profile = await repo.save_profile(session, data)
            other = await repo.save_profile(session, ProfileData(name="Другой"))
            key = (await repo.save_tender(session, CARD, [profile.id, other.id])).tender.id
            await repo.save_tender(session, CARD, [profile.id])
            await repo.log_event(session, LogLevel.INFO, "test", "Найден", key)
        async with self.db.write() as session:
            await repo.save_profile(session, data.model_copy(update={"enabled": False}), profile.id)
            self.assertEqual(len(await repo.list_profiles(session, enabled_only=True)), 1)
            self.assertEqual(len(await repo.list_tenders(session, profile_id=profile.id)), 1)
            self.assertEqual(len(await repo.list_tenders(session)), 1)
            self.assertEqual(await session.scalar(select(func.count()).select_from(TenderMatch)), 2)
            await repo.delete_profile(session, profile.id)
            self.assertEqual(
                await session.scalar(select(func.count()).select_from(BuyerWatchlist)), 0
            )
            self.assertEqual(len(await repo.list_tenders(session)), 1)
            await repo.delete_tender(session, key)
        async with self.db.read() as session:
            for model in (LotItem, TenderDocument, TenderRevision, TenderMatch):
                self.assertEqual(await session.scalar(select(func.count()).select_from(model)), 0)
            self.assertIsNone((await repo.recent_logs(session))[0].tender_id)

    async def test_transaction_rollback(self) -> None:
        with self.assertRaises(IntegrityError):
            async with self.db.write() as session:
                await repo.save_tender(session, CARD, [999])
        async with self.db.read() as session:
            self.assertEqual(await repo.list_tenders(session), [])

    async def test_concurrent_writers(self) -> None:
        async def submit() -> bool:
            async with self.db.write() as session:
                return (await repo.save_tender(session, CARD)).created

        results = await asyncio.gather(*(submit() for _ in range(5)))
        self.assertEqual(sum(results), 1)
        async with self.db.write() as session:
            another = CARD.model_copy(update={"portal": Portal.GOSZAKUPKI})
            self.assertTrue((await repo.save_tender(session, another)).created)
            self.assertEqual(len(await repo.list_tenders(session)), 2)
            self.assertEqual(await session.scalar(text("PRAGMA integrity_check")), "ok")
