"""Повторяемая проверка на сохранённой закупке № 4991996. Портал и API не вызываются."""

import argparse
import asyncio
from decimal import Decimal
from pathlib import Path
from unittest import TestCase

from app.analyzer.service import analyze_archive
from app.core.config import Settings


async def verify(path: Path, output: Path) -> None:
    check = TestCase()
    result = await analyze_archive(
        path, ["эндопротезы тазобедренного"], Settings(archive_root=output), output
    )
    check.assertEqual(result.number, "4991996")
    check.assertEqual(result.budget_byn, Decimal("30997733.64"))
    check.assertEqual(result.score, 60)
    check.assertEqual(len(result.coverage), 34)
    check.assertEqual(len({s.parent for s in result.coverage}), 8)
    check.assertTrue(all(c.chars and not c.issues for c in result.coverage))
    check.assertGreaterEqual(sum(c.ocr_pages for c in result.coverage), 20)
    main = [p for p in result.positions if not p.component]
    check.assertEqual([p.lot for p in main], list(map(str, range(1, 11))))
    check.assertTrue(all(p.quantity and p.okrb and p.unit for p in main))
    check.assertEqual(main[1].quantity, 11860)
    check.assertEqual(main[1].okrb, "32.50.22.350")
    check.assertTrue(
        any(f.kind == "bid" and f.value == "0%" and f.negated for f in result.findings)
    )
    check.assertTrue(any(f.kind == "performance" and f.negated for f in result.findings))
    check.assertTrue(any(f.kind == "preference" and f.value == "25%" for f in result.findings))
    check.assertTrue(any(f.days == 120 and f.scope == "Перепродажа" for f in result.findings))
    check.assertTrue(
        any(
            f.kind == "advance" and f.value == "100%" and f.scope == "Услуга организатора"
            for f in result.findings
        )
    )
    check.assertTrue(
        any(
            f.lots == ("1", "2", "3", "4", "5", "10") and "перестерилизац" in f.quote
            for f in result.findings
        )
    )
    print("Проверено", result.summary)
    print(
        "Документов", len(result.coverage), "страниц OCR", sum(s.ocr_pages for s in result.coverage)
    )
    print(output / "ANALYSIS.html")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    asyncio.run(verify(args.archive, args.output.resolve()))
