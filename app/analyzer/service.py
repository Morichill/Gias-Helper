"""Фоновый анализ и сохранение результатов с проверкой версии карточки."""

import asyncio
import hashlib
import json
import re
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from app.core.config import MINSK, Settings
from app.database.connection import Database
from app.database.models import SearchProfile, Tender, TenderMatch
from app.database.repository import get_tender, load_settings, log_event
from app.database.types import LogLevel

from .advisor import analyze
from .llm import explain
from .models import Position, Report, Source
from .readers import InputFile, Reader, inputs
from .report import export

VERSION = "3.0"


def tender_documents(row: Tender) -> list[InputFile]:
    result = []
    for doc in row.documents:
        location = Path(doc.local_path or doc.filename)
        raw = location.as_posix()
        if "!/" in raw:
            path, member = raw.rsplit("!/", 1)
            result.append(InputFile(member, Path(path), member, doc.sha256 or ""))
        elif not location.is_file() and row.zip_path:
            result.append(
                InputFile(location.name, Path(row.zip_path), location.name, doc.sha256 or "")
            )
        else:
            result.append(InputFile(location.name, location, digest=doc.sha256 or ""))
    return result


def _local(
    row: Tender, profiles: list[SearchProfile], settings: Settings
) -> tuple[Report, list[Source]]:
    sources = Reader(settings.ocr_enabled).load(tender_documents(row))
    keywords = [k for p in profiles for k in p.keywords]
    lows = [p.min_budget for p in profiles if p.min_budget is not None]
    highs = [p.max_budget for p in profiles if p.max_budget is not None]
    catalog = [
        Position(
            lot=p.lot_number,
            name=p.name,
            quantity=p.quantity,
            unit=p.unit or "",
            okrb=p.okrb_code or "",
            source="Карточка портала",
            location=f"лот {p.lot_number}, позиция {p.position}",
        )
        for p in row.lots
    ]
    report = analyze(
        sources,
        title=row.title,
        number=row.external_id,
        url=row.url,
        budget=row.budget_byn,
        deadline=row.submission_deadline,
        competitors=row.bidder_count,
        keywords=keywords,
        low=min(lows, default=None),
        high=max(highs, default=None),
        catalog=catalog,
    )
    return report, sources


def _signature(row: Tender, profiles: list[SearchProfile], settings: Settings) -> str:
    data = [
        VERSION,
        row.fingerprint,
        [(d.id, d.sha256, d.local_path) for d in row.documents],
        [(p.id, p.keywords, p.min_budget, p.max_budget) for p in profiles],
        bool(row.submission_deadline and row.submission_deadline <= datetime.now(MINSK)),
        settings.ai_provider,
        settings.ai_model,
        settings.ocr_enabled,
    ]
    return hashlib.sha256(json.dumps(data, default=str, ensure_ascii=False).encode()).hexdigest()


class AnalysisService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def process(
        self, key: int, *, force: bool = False, profile_ids: set[int] | None = None
    ) -> Report:
        async with self.db.read() as session:
            row = await get_tender(session, key)
            if row.processed_revision != row.revision:
                raise ValueError("Архивация текущей версии ещё не завершена")
            settings = await load_settings(session)
            query = (
                select(SearchProfile)
                .join(TenderMatch)
                .where(TenderMatch.tender_id == key, SearchProfile.enabled.is_(True))
                .order_by(SearchProfile.id)
            )
            if profile_ids is not None:
                query = query.where(SearchProfile.id.in_(profile_ids))
            profiles = list(await session.scalars(query))
        signature = _signature(row, profiles, settings)
        if not force and row.analysis and row.analysis.get("signature") == signature:
            cached = Report.model_validate(row.analysis)
            if not any(c.issues for c in cached.coverage):
                return cached
        report, sources = await asyncio.to_thread(_local, row, profiles, settings)
        report.signature = signature
        await explain(report, settings)
        async with self.db.write() as session:
            current = await get_tender(session, key)
            if (
                current.revision != row.revision
                or _signature(current, profiles, settings) != signature
            ):
                raise RuntimeError("Закупка изменилась во время анализа. Результат отброшен.")
            current.score = report.score
            current.summary = report.summary
            current.recommendation = report.recommendation
            current.analysis = report.model_dump(mode="json")
            for doc in current.documents:
                name = Path(doc.local_path or doc.filename).name
                docs = [s for s in sources if s.parent == name]
                names = {s.name for s in docs}
                doc.extracted_text = "\n".join(
                    f"{s.name} · {b.location}\n{b.text}" for s in docs for b in s.blocks
                )
                doc.analysis = {
                    "version": VERSION,
                    "sha256": doc.sha256,
                    "issues": [msg for s in docs for msg in s.issues],
                    "evidence": [i for i, f in enumerate(report.findings, 1) if f.source in names],
                    "sources": sorted(names),
                }
            for lot in current.lots:
                lot.requirements = {
                    "version": VERSION,
                    "revision": current.revision,
                    "evidence": [
                        i
                        for i, f in enumerate(report.findings, 1)
                        if not f.lots or lot.lot_number in f.lots
                    ],
                    "positions": [
                        p.model_dump(mode="json")
                        for p in report.positions
                        if p.lot == lot.lot_number
                    ],
                }
            await log_event(
                session,
                LogLevel.WARNING if any(c.issues for c in report.coverage) else LogLevel.INFO,
                "analyzer",
                f"Версия {row.revision} · документов {len(sources)} · оценка {report.score}/100",
                key,
            )
        return report


def _archive(path: Path, keywords: list[str], settings: Settings) -> Report:
    caption = ""
    if path.is_dir() and (path / "PASSPORT_TENDERA.txt").is_file():
        with (path / "PASSPORT_TENDERA.txt").open("rb") as f:
            caption = f.read(65536).decode("utf-8-sig", "replace")
    elif path.suffix.casefold() == ".zip":
        with zipfile.ZipFile(path) as z:
            if "PASSPORT_TENDERA.txt" in z.namelist():
                with z.open("PASSPORT_TENDERA.txt") as stream:
                    caption = stream.read(65536).decode("utf-8-sig", "replace")

    def field(name: str) -> str:
        m = re.search(rf"(?m)^{name}:[ \t]*(.+)$", caption)
        return m[1].strip() if m else ""

    lines = caption.splitlines()
    link = lines[1] if len(lines) > 1 and lines[1].startswith("https://") else ""
    deadline = None
    if match := re.search(r"\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d", field("Подать до")):
        deadline = datetime.strptime(match[0], "%d.%m.%Y %H:%M:%S").replace(tzinfo=MINSK)
    budget = re.fullmatch(r"([\d ,\.]+) BYN", field("Бюджет"))
    sources = Reader(settings.ocr_enabled).load(inputs(path))
    return analyze(
        sources,
        title=lines[0] if lines else "",
        number=field("Номер закупки"),
        url=link,
        deadline=deadline,
        budget=Decimal(budget[1].replace(" ", "").replace(",", ".")) if budget else None,
        keywords=keywords,
    )


async def analyze_archive(
    path: Path, keywords: list[str], settings: Settings, output: Path
) -> Report:
    report = await asyncio.to_thread(_archive, path, keywords, settings)
    await explain(report, settings)
    await asyncio.to_thread(export, report, output)
    return report
