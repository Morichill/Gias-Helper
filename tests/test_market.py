import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.market import KINDS, MarketSource, MarketStudy, document_label, local_market
from app.database.connection import Database
from app.database.repository import save_tender
from tests.test_database import CARD, DOC, ITEM


class MarketTests(unittest.IsolatedAsyncioTestCase):
    async def test_archive_search_includes_attachments_and_excludes_ambiguous_unit_price(
        self,
    ) -> None:
        with TemporaryDirectory() as work:
            db = Database(Path(work))
            self.addAsyncCleanup(db.close)
            await db.initialize()
            lot = ITEM.model_copy(
                update={
                    "amount": Decimal("12"),
                    "quantity": Decimal("2"),
                    "okrb_code": "28.13",
                }
            )
            document = DOC.model_copy(update={"filename": "Проект договора.pdf"})
            async with db.write() as session:
                await save_tender(
                    session, CARD.model_copy(update={"lots": (lot,), "documents": (document,)})
                )
                await save_tender(
                    session,
                    CARD.model_copy(
                        update={
                            "external_id": "002",
                            "lots": (lot, lot.model_copy(update={"position": 2})),
                        }
                    ),
                )
            matches = await local_market(db, "28.13")
            self.assertEqual(
                [x.unit_price for x in matches if x.kind == "budget"].count(Decimal(6)), 1
            )
            self.assertEqual([x.unit_price for x in matches if x.kind == "budget"].count(None), 1)
            docs = await local_market(db, "договор")
            self.assertEqual([document_label(x.title) for x in docs], ["Проект договора"])
            await db.close()

    def test_estimates_keep_source_type_and_unit_separate(self) -> None:
        source = MarketSource(
            kind="quote",
            title="Насос",
            origin="КП №1",
            amount=Decimal("10"),
            quantity=Decimal("2"),
            unit="шт.",
        )
        study = MarketStudy(
            sources=(
                source,
                source.model_copy(
                    update={"origin": "КП №2", "amount": Decimal("40"), "unit": "шт"}
                ),
                source.model_copy(update={"kind": "contract"}),
                source.model_copy(update={"currency": "USD"}),
                source.model_copy(update={"unit": "комплект"}),
            )
        )
        self.assertIn(
            (KINDS["quote"], "шт", 2, Decimal(5), Decimal("12.5"), Decimal(20)), study.estimates()
        )
        self.assertEqual(len(study.estimates()), 3)
        self.assertEqual(MarketStudy.model_validate_json(study.model_dump_json()), study)
