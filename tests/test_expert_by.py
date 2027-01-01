"""Регрессии по белорусским предложениям, сводным протоколам и жалобам."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from app.analyzer.models import Block, Source
from app.analyzer.readers import InputFile
from app.core.expert import ItemReview, Result, Review, compare
from app.core.expert_auto import classify, discover, scan_documents


def doc(name: str, text: str, ocr: bool = False) -> Source:
    return Source(name=name, parent="", blocks=[Block(location="стр. 1", text=text, ocr=ocr)])


BASE = Review(
    number="auc0009900123",
    portal="goszakupki",
    revision=1,
    buyer="Тест",
    title="Материалы",
    items=(ItemReview(lot="1", position=1, title="Материалы"),),
)
TASK = doc("ТЗ.docx", "Количество: 400 кг")
COMPLAINT = doc(
    "Приложение 4.pdf",
    "Просим обязать заказчика отменить процедуру. "
    "ООО «Май» и ООО «Парк» подали предложения. Заказчик в условиях запроса ценовых предложений указывал 500 кг.",
    True,
)
SCAN = doc(
    "Вложение.pdf",
    "Адрес, УНП, цена BYN\n"
    "1 | Предложение № | Общество с ограниченной 100000, Минск | 12345,21 | 400\n"
    "1 ответственностью кг.\n«Май»\nУНП123456789\n"
    "2 | Предложение № Общество с 210000, Витебск 14 003,52 |300\n"
    "2 дополнительной г. Витебск Kr\nответственностью «Сад»\nУНП987654321",
    True,
)


class BelarusExpertTests(unittest.TestCase):
    def test_multiple_products_and_repeated_titles_in_one_registry(self) -> None:
        table = doc(
            "Реестр.xlsx",
            "Номер закупки | Компания-участник | Предмет закупки | Предлагаемая цена\n"
            "9900123 | Завод | Продукт А | 480\n"
            "9900123 | Завод | Продукт Б | 620\n"
            "9900123 | Завод | Продукт Б | 150",
        )
        item = discover(BASE, [table]).items[0]
        self.assertEqual([o.product for o in item.offers], ["Продукт А", "Продукт Б", "Продукт Б"])
        self.assertEqual(
            [o.price for o in item.offers],
            ["Предлагаемая цена — " + p for p in ("480", "620", "150")],
        )

    def test_summary_registry_without_task_shows_offer_price_only(self) -> None:
        table = doc(
            "Реестр.xlsx",
            "Идентификационный номер закупки | Компания-участник | Предмет закупки | "
            "Первоначальная стоимость | Предлагаемая цена | Цена договора | Заказчик\n"
            "9900123 | Завод | Продукт А | 5900 | 4100 | 4000 | Покупатель\n"
            "7777777 | Фабрика | Продукт Б | 7800 | 7000 | 6950 | Заказчик",
        )
        item = discover(BASE, [table]).items[0]
        self.assertEqual(len(item.offers), 1)
        self.assertEqual(item.offers[0].price, "Предлагаемая цена — 4100")
        self.assertEqual(item.offers[0].product, "Продукт А")
        self.assertFalse(item.offers[0].facts)
        self.assertEqual(compare(item, item.offers[0])[0].result, Result.CHECK)

    def test_extract_from_protocol_with_multiple_purchase_numbers(self) -> None:
        rows = doc(
            "Сводная таблица.xlsx",
            "Номер закупки | Участник | Количество, кг | Цена предложения\n"
            "9888001 | Чужой | 5 | 1 BYN\n"
            "9900123 | Завод | 400 | 90 BYN\n"
            " | Без номера | 400 | 1 BYN",
        )
        result = discover(BASE, [TASK, rows])
        self.assertEqual(
            [(o.supplier, o.price) for o in result.items[0].offers], [("Завод", "90 BYN")]
        )

    def test_matrix_has_its_own_requirement_column(self) -> None:
        grid = doc(
            "Сводная ведомость.xlsx",
            "№ п/п | Параметр | Требование заказчика | Ед. изм. | ООО «Роса» | Участник № 2\n"
            "1 | Предлагаемое количество | 500 | кг | 390 | 400\n"
            "2 | Цена | | BYN | 520 | 560",
        )
        item = discover(BASE, [grid]).items[0]
        self.assertEqual([o.price for o in item.offers], ["520 BYN", "560 BYN"])
        self.assertEqual(item.requirements[0].value, "500 кг")
        self.assertTrue(item.requirements[0].indirect)
        finding = compare(item, item.offers[0])[0]
        self.assertEqual(finding.result, Result.CHECK)
        self.assertIn("110 кг", finding.reason)
        original = discover(BASE, [grid, TASK]).items[0]
        self.assertEqual(original.requirements[0].value, "400 кг")
        self.assertEqual(compare(original, original.offers[1])[0].result, Result.MATCH)

    def test_requirement_column_in_filled_form_is_not_a_primary_task(self) -> None:
        filled = doc(
            "Форма предложения.docx",
            "Наименование участника: Парк\n"
            "Параметр | Требования заказчика | Предложено | Ед. изм.\n"
            "Количество | 400 | 380 | кг",
        )
        item = discover(BASE, [filled]).items[0]
        finding = compare(item, item.offers[0])[0]
        self.assertEqual(finding.preliminary, Result.MISMATCH)
        self.assertEqual(finding.result, Result.CHECK)
        self.assertIn("20 кг", finding.reason)

    def test_png_is_processed_only_by_enabled_expert_ocr(self) -> None:
        from unittest.mock import patch

        from app.analyzer.readers import Reader

        with TemporaryDirectory() as work:
            path = Path(work) / "image.png"
            path.write_bytes(b"test")
            files = [InputFile(path.name, path)]
            with patch(
                "app.analyzer.readers.recognize_image", return_value=SCAN.blocks[0].text
            ) as read:
                self.assertFalse(Reader().load(files)[0].blocks)
                self.assertFalse(Reader(False, publications=True).load(files)[0].blocks)
                data = asyncio.run(scan_documents(BASE, files, True))
                read.assert_called_once()
            self.assertEqual(len(data.items[0].offers), 2)

    def test_scanned_table_and_complaint_are_independent(self) -> None:
        for inputs in ([COMPLAINT, SCAN], [SCAN, COMPLAINT]):
            result = discover(BASE, inputs)
            item = result.items[0]
            self.assertEqual([o.supplier for o in item.offers], ["ООО «Май»", "ОДО «Сад»"])
            self.assertEqual([o.price for o in item.offers], ["12345,21 BYN", "14 003,52 BYN"])
            self.assertEqual([o.facts[0].value for o in item.offers], ["400 кг", "300 кг"])
            self.assertTrue(all("Вложение.pdf" in o.price_source for o in item.offers))
            self.assertEqual(item.requirements[0].value, "500 кг")
            self.assertTrue(item.requirements[0].indirect)
            row = compare(item, item.offers[1])[0]
            self.assertEqual(row.result, Result.CHECK)
            self.assertEqual(row.preliminary, Result.MISMATCH)
            self.assertIn("200 кг", row.reason)
            self.assertIn("Жалоба", "\n".join(result.scan_log))

    def test_complaint_never_becomes_a_bid(self) -> None:
        for src in [
            COMPLAINT,
            doc("Жалоба на протокол.pdf", "Участник: Документ\nКоличество: 500 кг\nЦена: 100 BYN"),
            doc("Новая заявка.pdf", "ЖАЛОБА\nУчастник: Документ\nКоличество: 300 кг"),
        ]:
            result = discover(BASE, [TASK, src])
            self.assertFalse(result.items[0].offers)
            self.assertEqual(classify(src)[0], "Жалоба")
        self.assertFalse(discover(BASE, [COMPLAINT]).items[0].requirements)

    def test_primary_task_wins_in_both_orders(self) -> None:
        for sources in ([SCAN, COMPLAINT, TASK], [TASK, SCAN, COMPLAINT]):
            item = discover(BASE, sources).items[0]
            self.assertEqual(len(item.requirements), 1)
            self.assertFalse(item.requirements[0].indirect)
            self.assertEqual(item.requirements[0].value, "400 кг")
            finding = compare(item, item.offers[0])[0]
            self.assertEqual(finding.result, Result.CHECK)
            self.assertEqual(finding.preliminary, Result.MATCH)

    def test_scan_without_task_shows_rows_only(self) -> None:
        item = discover(BASE, [SCAN]).items[0]
        self.assertEqual(len(item.offers), 2)
        self.assertFalse(item.requirements[0].value)
        for o in item.offers:
            finding = compare(item, o)[0]
            self.assertEqual(finding.result, Result.CHECK)
            self.assertIsNone(finding.preliminary)

    def test_protocol_multiple_suppliers_and_prices(self) -> None:
        src = doc(
            "Протокол выбора.docx",
            "№ п/п | Номер предложения | Наименование участника | УНП | Количество, кг | Цена предложения, BYN | Цена договора\n"
            "1 | 25 | Завод | 100000010 | 385 | 150 | 0\n"
            "2 | 93 | Фабрика | 200000020 | 400 | 260 | 250",
        )
        item = discover(BASE, [TASK, src]).items[0]
        self.assertEqual([o.supplier for o in item.offers], ["Завод", "Фабрика"])
        self.assertEqual(
            [o.price for o in item.offers],
            ["Цена предложения, BYN — 150", "Цена предложения, BYN — 260"],
        )
        self.assertEqual([len(o.facts) for o in item.offers], [1, 1])
        self.assertEqual(
            [compare(item, o)[0].result for o in item.offers], [Result.MISMATCH, Result.MATCH]
        )

    def test_non_table_protocol_ignores_decision_and_contract(self) -> None:
        src = doc(
            "Протокол.docx",
            "Протокол рассмотрения предложений\nУчастник: Завод\nКоличество: 390 кг\nЦена: 1000 BYN\n"
            "Поставщик: Марс\nКоличество: 400 кг\nЦена: 1050 BYN\nЦена договора: 900 BYN",
        )
        item = discover(BASE, [src, TASK]).items[0]
        self.assertEqual(
            [(o.supplier, o.price) for o in item.offers],
            [("Завод", "1000 BYN"), ("Марс", "1050 BYN")],
        )

    def test_protocol_without_bid_rows_does_not_invent_offers(self) -> None:
        empty = doc(
            "Протокол.docx",
            "Председатель: ООО «Компания»\nРешение: утвердить победителя\nЦена договора: 600 BYN\nСекретарь: А",
        )
        self.assertFalse(discover(BASE, [empty, TASK]).items[0].offers)

    def test_variant_and_supplier_are_separate_dimensions(self) -> None:
        src = doc(
            "Сводная таблица.xlsx",
            "№ п/п | Участник | Наименование товара | Количество | Ед. изм. | Цена\n"
            "1 | Завод | А-5 | 400 | кг | 250\n2 | Завод | Б-8 | 500 | кг | 260",
        )
        item = discover(BASE, [TASK, src]).items[0]
        self.assertEqual(
            [(o.supplier, o.product, o.price) for o in item.offers],
            [("Завод", "А-5", "250"), ("Завод", "Б-8", "260")],
        )

    def test_suppliers_in_columns(self) -> None:
        grid = doc(
            "Сравнительная таблица.xlsx",
            "Параметр | Требование | Ед. изм. | ООО «Роса» | Участник № 2\n"
            "Количество | 400 | кг | 390 | 400\nЦена | | BYN | 520 | 560",
        )
        item = discover(BASE, [TASK, grid]).items[0]
        self.assertEqual([o.price for o in item.offers], ["520 BYN", "560 BYN"])
        self.assertEqual([o.facts[0].value for o in item.offers], ["390 кг", "400 кг"])

    def test_protocol_with_lot_column(self) -> None:
        review = BASE.model_copy(
            update={"items": BASE.items + (ItemReview(lot="2", position=1, title="Мука"),)}
        )
        inputs = [
            doc(
                "ТЗ.docx",
                "Лот | Параметр | Требование\n1 | Количество | 400 кг\n2 | Количество | 300 кг",
            ),
            doc(
                "Реестр предложений.xlsx",
                "Лот | Участник | Количество | Цена\n2 | Склад | 300 кг | 200\n1 | Мельница | 390 кг | 900",
            ),
        ]
        a, b = discover(review, inputs).items
        self.assertEqual([o.supplier for o in a.offers], ["Мельница"])
        self.assertEqual([o.supplier for o in b.offers], ["Склад"])

    def test_single_file_filled_supplier_form(self) -> None:
        src = doc(
            "Форма ценового предложения.docx",
            "Наименование участника процедуры закупки: Завод\nНаименование предлагаемого товара: Изделие\nПредлагаемое количество: 400 кг\nЦена предложения: 100 BYN",
        )
        item = discover(BASE, [TASK, src]).items[0]
        self.assertEqual([o.supplier for o in item.offers], ["Завод"])
        self.assertEqual(compare(item, item.offers[0])[0].result, Result.MATCH)

    def test_secondary_sections_are_bound_to_matching_purchase(self) -> None:
        overview = """<p><a href="https://goszakupki.by/request/view/9900123">Запрос</a></p>
        <p>Требование по расходу — не более 5 кг на тонну.</p>
        <p>Предложение ООО «Поставщик» по «Линия» — расход составляет 7 кг/тонна.</p>
        <p><a href="https://goszakupki.by/marketing/view/7654321">Другой запрос</a></p>
        <p>Требование по расходу — не более 1 кг на тонну.</p>
        <p>Предложение ООО «Второй» по «А» — расход 2 кг/тонна.</p>"""
        with TemporaryDirectory() as work:
            path = Path(work) / "docs.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr("Обзор.html", overview.encode())
            files = [InputFile(path.name, path)]
            result = asyncio.run(scan_documents(BASE, files, False))
            item = result.items[0]
            self.assertEqual([o.supplier for o in item.offers], ["Поставщик"])
            self.assertEqual([r.value for r in item.requirements], ["не более 5 кг"])
            self.assertTrue(item.requirements[0].indirect)
            self.assertIn("2 кг", compare(item, item.offers[0])[0].reason)
            self.assertEqual(compare(item, item.offers[0])[0].result, Result.CHECK)
            other = BASE.model_copy(update={"number": "1111111"})
            self.assertFalse(asyncio.run(scan_documents(other, files, False)).items[0].offers)
