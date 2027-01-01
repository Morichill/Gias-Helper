"""Автоматическая локальная сверка. Никаких запросов к порталу и рабочей базе."""

import asyncio
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from docx import Document
from openpyxl import Workbook, load_workbook

from app.analyzer.models import Block, Source
from app.analyzer.readers import InputFile
from app.core.expert import Criterion, ItemReview, Result, Review, compare
from app.core.expert_auto import discover, scan_documents, signature
from app.core.expert_report import expert_xlsx


def source(name: str, text: str) -> Source:
    return Source(
        name=name,
        parent="",
        blocks=[
            Block(location=f"табл. 1, строка {i}", text=line)
            for i, line in enumerate(text.splitlines(), 1)
        ],
    )


BASE = Review(
    portal="gias",
    number="123",
    revision=1,
    buyer="Заказчик",
    title="Бумага",
    items=(ItemReview(lot="1", position=1, title="Печать"),),
)
TASK = source("Техническое задание.docx", "Параметр | Требование\nПлотность | не менее 80 г/м²")
BID = source("Предложение.pdf", "Участник: Север\nПлотность: 75 г/м²\nСтоимость: 240 BYN")


class AutoExpertTests(unittest.TestCase):
    def test_requirements_in_numbered_pdf_by_lot(self) -> None:
        empty = BASE.model_copy(update={"items": (ItemReview(lot="", position=1, title="Мебель"),)})
        pdf = Source(
            name="Приложение 1.pdf",
            parent="",
            blocks=[
                Block(
                    location="стр. 1",
                    text="Лот 1 Описание товара\n1. Состав\n1.1 Стол\n2. Показатели (характеристики) предмета закупки\n№ п/п Наименование Базовые параметры\n2.1. Высота\nот 70",
                ),
                Block(
                    location="стр. 2",
                    text="до 85 см\n2.2, Цвет белый\n3.Требования к документам\n3.1. Гарантия\nлот № 2\n2. Технические характеристики\n2 .1 0 *\nСтул с подлокотниками",
                ),
            ],
        )
        bid = source("Заявка_лот_1.docx", "Участник: Север\n2.2: Цвет белый")
        first, second = discover(empty, [pdf, bid]).items
        self.assertEqual(
            [x.value for x in first.requirements], ["Высота от 70 до 85 см", "Цвет белый"]
        )
        self.assertIn("стр. 1, стр. 2", first.requirements[0].source)
        self.assertEqual(compare(first, first.offers[0])[1].result, Result.MATCH)
        self.assertEqual(second.requirements[0].name, "Пункт 2.10")
        self.assertFalse(second.offers)

    def test_archive_word_excel_and_skip_template(self) -> None:
        word = Document()
        word.add_paragraph("Задание на закупку")
        word.add_paragraph("Бюджет: 1000 BYN")
        t = word.add_table(rows=2, cols=2)
        for cell, txt in zip(
            t._cells, ("Параметр", "Требование", "Мощность", "не менее 1 кВт"), strict=True
        ):
            cell.text = txt
        task = BytesIO()
        word.save(task)
        book = Workbook()
        sheet = book.active
        assert sheet
        sheet.append(("Участник", "Параметр", "Предложено", "Цена, BYN"))
        sheet.append(("Первый", "Мощность", "950 Вт", "200"))
        sheet.append(("Второй", "Мощность", "1200 Вт", "250"))
        bid = BytesIO()
        book.save(bid)
        with TemporaryDirectory() as work:
            path = Path(work) / "documents.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr("Приложение 1.docx", task.getvalue())
                archive.writestr("Предложения.xlsx", bid.getvalue())
                archive.writestr("Проект договора.docx", task.getvalue())
                archive.writestr("Протокол.xlsx", bid.getvalue())
                archive.writestr("Подпись.p7s", b"x")
            files = [InputFile(path.name, path, digest=sha256(path.read_bytes()).hexdigest())]
            result = asyncio.run(scan_documents(BASE, files, False))
            self.assertEqual(result.scan_signature, signature(files, False))
            self.assertNotEqual(result.scan_signature, signature(files, True))
            second = asyncio.run(scan_documents(BASE, files, False, result))
            self.assertEqual(result, second)
        item = result.items[0]
        self.assertEqual(len(item.requirements), 1)
        self.assertEqual([o.supplier for o in item.offers], ["Первый", "Второй"])
        self.assertEqual([o.price for o in item.offers], ["Цена, BYN — 200", "Цена, BYN — 250"])
        self.assertEqual(
            [compare(item, o)[0].result for o in item.offers], [Result.MISMATCH, Result.MATCH]
        )
        self.assertIn("Приложение 1.docx", item.requirements[0].source)
        self.assertIn("строка 2", item.offers[0].price_source)
        log = "\n".join(result.scan_log)
        self.assertIn("Не использован", log)
        self.assertIn(".p7s", log)
        workbook = load_workbook(BytesIO(expert_xlsx(result)))
        self.assertIn("Документы", workbook.sheetnames)
        self.assertEqual(workbook["Сверка"].max_row, 3)

    def test_unrelated_or_blank_files_are_not_offers(self) -> None:
        ignored = [
            source("Форма предложения.docx", "Участник: ___\nЦена: 1000 BYN\nПлотность: 80"),
            source("Проект договора.docx", "Участник: Ложный\nЦена: 100"),
            source("Тендерная документация.docx", "Бюджет: 350 BYN"),
            source(
                "Предложение.xlsx", "Параметр | Требование | Предложено\nПлотность | 80 г/м² | "
            ),
        ]
        row = discover(BASE, [TASK, *ignored]).items[0]
        self.assertFalse(row.offers)
        self.assertEqual(len(row.requirements), 1)

    def test_other_lot_or_unassigned_bid_not_applied(self) -> None:
        two = BASE.model_copy(
            update={"items": BASE.items + (ItemReview(lot="2", position=1, title="B"),)}
        )
        task = source(
            "ТЗ.docx",
            "Лот | Позиция | Параметр | Требование\n1 | 1 | Цвет | Белый\n2 | 1 | Цвет | Синий",
        )
        bid = source("КП_лот_2.pdf", "Поставщик: Юг\nЦвет: Синий")
        result = discover(two, [BID, bid, task])
        self.assertFalse(result.items[0].offers)
        self.assertEqual([o.supplier for o in result.items[1].offers], ["Юг"])
        self.assertIn("Не определена позиция", "\n".join(result.scan_log))
        self.assertEqual(result.items[1].requirements[0].value, "Синий")

    def test_positions_from_task_when_missing_from_portal(self) -> None:
        empty = BASE.model_copy(update={"items": (ItemReview(lot="", position=1, title="Лампы"),)})
        task = source(
            "Задание.xlsx",
            "№ п/п | Наименование | Описание | Количество\n1 | Лампа А | Мощность: 10 Вт | 12\n2 | Лампа Б | Мощность: 12 Вт | 20",
        )
        bid = source(
            "Заявка.xlsx",
            "№ п/п | Участник | Наименование | Описание | Количество | Цена за единицу, BYN | Сумма, BYN\n2 | АБ | Лампа | Мощность: 12 Вт | 20 | 2 | 40",
        )
        first, second = discover(empty, [bid, task]).items
        self.assertEqual(first.title, "Лампа А")
        self.assertFalse(first.offers)
        self.assertEqual(second.title, "Лампа Б")
        self.assertEqual(second.offers[0].price, "Сумма, BYN — 40")
        self.assertEqual(
            [row.result for row in compare(second, second.offers[0])], [Result.MATCH] * 2
        )

    def test_missing_task_cannot_be_substituted_by_budget_or_quantity(self) -> None:
        item = BASE.items[0].model_copy(
            update={"requirements": (Criterion(name="Количество", value="20"),)}
        )
        result = discover(BASE.model_copy(update={"items": (item,)}), [BID])
        self.assertFalse(result.items[0].offers)
        self.assertIn("Задание не найдено", result.scan_log[0])

    def test_manual_changes_survive_rescan(self) -> None:
        result = discover(BASE, [TASK, BID])
        edited = result.items[0].model_copy(
            update={
                "requirements": (Criterion(name="Цвет", value="Белый"),),
                "edited_requirements": True,
                "offers": (),
                "edited_offers": True,
            }
        )
        updated = discover(BASE, [TASK, BID], result.model_copy(update={"items": (edited,)}))
        self.assertEqual(updated.items, (edited,))
        self.assertIn("вручную", "\n".join(updated.scan_log))

    def test_price_and_product_can_be_in_separate_files(self) -> None:
        bid = source("Предложение.docx", "Участник: Север\nТовар: Модель А\nПлотность: 90 г/м²")
        price = source("Ценовое предложение.pdf", "Участник: Север\nЦена: 100 BYN")
        item = discover(BASE, [TASK, bid, price]).items[0]
        self.assertEqual(len(item.offers), 1)
        self.assertEqual(item.offers[0].price, "100 BYN")
        self.assertIn("Ценовое предложение", item.offers[0].price_source)
        self.assertEqual(compare(item, item.offers[0])[0].result, Result.MATCH)

    def test_strict_boundary_and_invalid_amount_in_multiline_pdf(self) -> None:
        task = source("ТЗ.docx", "Параметр | Требование\nБелизна | > 165")
        offer = source(
            "Предложение.pdf",
            "ООО «Север»\nЦена за единицу, BYN Сумма, BYN\n1\nБумага В\nБелизна: 165; Количество листов в пачке:\n500.\nпачка 10 5,00 55,00",
        )
        result = discover(BASE, [offer, task])
        item = result.items[0]
        self.assertEqual(item.offers[0].supplier, "ООО «Север»")
        self.assertFalse(item.offers[0].price)
        finding = compare(item, item.offers[0])[0]
        self.assertEqual(finding.result, Result.MISMATCH)
        self.assertIn("Равенство", finding.reason)
        self.assertIn("проверьте цену", "\n".join(result.scan_log))

    def test_differing_units_or_repeated_threshold_require_a_check(self) -> None:
        row = source(
            "Задание.docx",
            "№ п/п | Наименование | Описание\n1 | Бумага 80 г/м2 | Плотность: 80 г/см2; Толщина: >110 мкм",
        )
        offer = source("Заявка.pdf", "Участник: Б\nПлотность: 80 г/см2\nТолщина: >110 мкм")
        item = discover(BASE, [row, offer]).items[0]
        density, thickness = compare(item, item.offers[0])
        self.assertEqual(density.result, Result.CHECK)
        self.assertIn("г/см²", density.reason)
        self.assertEqual(thickness.result, Result.CHECK)
        self.assertIn("граница", thickness.reason)

    def test_conflicting_specs_are_not_silently_overwritten(self) -> None:
        other = source("ТЗ 2.pdf", "Плотность: 75 г/м²")
        row = discover(BASE, [TASK, BID, other]).items[0]
        finding = compare(row, row.offers[0])[0]
        self.assertIn("разные значения", finding.reason)
        self.assertEqual(finding.result, Result.CHECK)
