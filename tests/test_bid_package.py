"""Пакет заявки собирается из проверенных файлов и не пишет неполный ZIP."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from app.core.bid import BidPlan
from app.core.bid_package import add_files, capture_file, review_files, write_bid_zip


class PackageTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def document(self, name: str, data: bytes = b"bid-document") -> Path:
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def test_roundtrip_exports_only_selected_files(self) -> None:
        price = self.document("Заявка.txt", b"paper: 10")
        terms = self.document("folder/Доставка.pdf", b"carriage included")
        self.document("Internal costs.txt")
        selected = add_files((), (price, terms), 3)
        plan = BidPlan(revision=3, files=selected)
        self.assertEqual(BidPlan.model_validate_json(plan.model_dump_json()), plan)
        self.assertTrue(all(result.ready for result in review_files(selected, 3)))
        dest = self.root / "offer.zip"
        write_bid_zip(dest, selected, 3)
        with ZipFile(dest) as book:
            self.assertEqual(set(book.namelist()), {"Заявка.txt", "Доставка.pdf"})
            self.assertEqual(book.read("Доставка.pdf"), terms.read_bytes())
        self.assertEqual(list(self.root.glob(".bid-*.zip")), [])

    def test_same_size_edit_and_inaccessible_file_cannot_overwrite_existing_archive(self) -> None:
        sample = self.document("Предложение.txt", b"12345")
        old = capture_file(sample, 1)
        destination = self.document("existing.zip", b"KEEP")
        sample.write_bytes(b"54321")
        self.assertIn("содержимое", review_files((old,), 1)[0].issue)
        with self.assertRaisesRegex(ValueError, "содержимое"):
            write_bid_zip(destination, (old,), 1)
        self.assertEqual(destination.read_bytes(), b"KEEP")
        sample.unlink()
        with self.assertRaises(OSError):
            write_bid_zip(destination, (old,), 1)
        self.assertEqual(destination.read_bytes(), b"KEEP")
        self.assertEqual(list(self.root.glob(".bid-*.zip")), [])

    def test_stale_revision_requires_an_explicit_capture(self) -> None:
        item = self.document("Объём.xlsx")
        stale = capture_file(item, 1)
        archive = self.root / "offer.zip"
        self.assertFalse(review_files((stale,), 2)[0].ready)
        with self.assertRaisesRegex(ValueError, "редакцией"):
            write_bid_zip(archive, (stale,), 2)
        self.assertFalse(archive.exists())
        current = add_files((stale,), (item,), 2)
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0].revision, 2)
        write_bid_zip(archive, current, 2)
        self.assertTrue(archive.exists())

    def test_duplicate_names_and_cannot_replace_input_file(self) -> None:
        first = self.document("a/offer.zip")
        second = self.document("b/OFFER.zip")
        with self.assertRaisesRegex(ValueError, "одинаковыми"):
            add_files((), (first, second), 1)
        file = capture_file(first, 1)
        with self.assertRaisesRegex(ValueError, "другое имя"):
            write_bid_zip(first, (file,), 1)
        self.assertEqual(first.read_bytes(), b"bid-document")

    def test_no_files_in_legacy_plan_and_reject_path_components_in_archive(self) -> None:
        self.assertEqual(BidPlan.model_validate({"revision": 1}).files, ())
        file = capture_file(self.document("Цена.txt"), 1)
        with self.assertRaises(ValueError):
            type(file).model_validate({**file.model_dump(), "name": "../Цена.txt"})
