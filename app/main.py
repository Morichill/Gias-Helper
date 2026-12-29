"""Подготовка базы, мониторинг и анализ документации."""

import argparse
import asyncio
import logging
import zipfile
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import NoResultFound

from app.database.connection import Database
from app.database.repository import list_profiles, load_settings, save_profile
from app.database.schemas import BuyerData, ProfileData
from app.database.types import Portal


async def initialize(
    directory: Path | None, profile: ProfileData | None = None, run_cycle: bool = False
) -> int:
    db = Database(directory)
    try:
        await db.initialize()
        async with db.read() as session:
            version = await session.scalar(text("SELECT version_num FROM alembic_version"))
            settings = await load_settings(session)
            print(f"SQLite: {db.path}")
            print(f"Версия схемы: {version}")
            print(f"Архивы: {settings.archive_root}")
        if profile:
            async with db.write() as session:
                if any(p.name == profile.name for p in await list_profiles(session)):
                    raise SystemExit(
                        "Профиль уже существует. Для проверки используйте --run-cycle без --new-profile."
                    )
                await save_profile(session, profile)
                print(f"Создан профиль «{profile.name}»")
        if run_cycle:
            from app.core.monitor_service import TenderMonitorService

            service = TenderMonitorService(db)
            for card in await service.run_cycle():
                print(f"{card.portal.name} № {card.external_id} · {card.title} · {card.url}")
            return 1 if service.errors else 0
        return 0
    finally:
        await db.close()


async def analyze_command(args: argparse.Namespace) -> int:
    from app.analyzer.report import export
    from app.analyzer.service import AnalysisService, analyze_archive
    from app.core.config import AIProvider, Settings, data_directory

    if args.analyze:
        settings = Settings(
            archive_root=data_directory(args.data_dir) / "archives",
            ai_provider=AIProvider(args.ai_provider),
            ai_model=args.ai_model,
            ocr_enabled=not args.no_ocr,
        )
        path = args.analyze.resolve()
        output = args.output or path.parent / (path.stem + ".analysis")
        report = await analyze_archive(path, args.keyword, settings, output)
    else:
        db = Database(args.data_dir)
        try:
            await db.initialize()
            report = await AnalysisService(db).process(args.analyze_id, force=True)
            output = args.output or db.directory / "analysis" / str(args.analyze_id)
            await asyncio.to_thread(export, report, output)
        finally:
            await db.close()
    print(report.summary)
    print(f"Приоритет {report.score}/100 · {report.recommendation}")
    print(
        f"Документов {len(report.coverage)}, распознано страниц OCR {sum(s.ocr_pages for s in report.coverage)}"
    )
    for msg in report.warnings:
        print(msg)
    print((output / "ANALYSIS.html").resolve())
    return int(not report.coverage or any(s.issues for s in report.coverage))


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data-dir", type=Path, help="Каталог данных приложения")
    action = cli.add_mutually_exclusive_group()
    action.add_argument("--gui", action="store_true", help="Открыть графический интерфейс")
    action.add_argument("--run-cycle", action="store_true", help="Проверить все включённые профили")
    action.add_argument("--analyze", type=Path, help="Локальный файл, каталог или архив")
    action.add_argument(
        "--analyze-id", type=int, help="Повторно разобрать закупку по внутреннему ID SQLite"
    )
    cli.add_argument("--output", type=Path, help="Папка для отчёта HTML и JSON")
    cli.add_argument(
        "--no-ocr", action="store_true", help="Отключить распознавание сканов для --analyze"
    )
    cli.add_argument(
        "--ai-provider", choices=["off", "openai", "deepseek", "ollama"], default="off"
    )
    cli.add_argument("--ai-model", default="")
    cli.add_argument("--new-profile", help="Создать поисковый профиль")
    cli.add_argument(
        "--keyword", action="append", default=[], help="Ключевое слово, можно повторять"
    )
    cli.add_argument("--buyer-unp", action="append", default=[], help="УНП из белого списка")
    cli.add_argument(
        "--buyer-name", action="append", default=[], help="Наименование из белого списка"
    )
    cli.add_argument("--portal", choices=[p.value for p in Portal], action="append")
    args = cli.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s · %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.gui:
        from app.ui.window import launch

        raise SystemExit(launch(args.data_dir))
    if not args.analyze and (args.no_ocr or args.ai_model or args.ai_provider != "off"):
        cli.error("Для анализа из SQLite используйте настройки провайдера и OCR из БД")
    if args.analyze or args.analyze_id is not None:
        if args.new_profile or args.portal or args.buyer_unp or args.buyer_name:
            cli.error("Для создания профиля запустите отдельную команду")
        if args.keyword and not args.analyze:
            cli.error("Анализ по ID использует слова из активных профилей")
        if args.analyze and not args.analyze.exists():
            cli.error("Файл или папка не найдены")
        if args.ai_provider != "off" and not args.ai_model:
            cli.error("Укажите --ai-model")
        try:
            raise SystemExit(asyncio.run(analyze_command(args)))
        except NoResultFound:
            cli.error("Закупка с таким ID не найдена в выбранной базе")
        except (ValueError, zipfile.BadZipFile, OSError) as exc:
            cli.error(f"Ошибка чтения комплекта или записи отчёта. {exc}")
    if not args.new_profile and (args.keyword or args.portal or args.buyer_unp or args.buyer_name):
        cli.error("Для задания фильтров укажите --new-profile")
    profile = None
    if args.new_profile:
        buyers = tuple(
            [BuyerData(buyer_unp=u) for u in args.buyer_unp]
            + [BuyerData(buyer_name=n) for n in args.buyer_name]
        )
        if not (args.keyword or buyers):
            cli.error("Укажите хотя бы одно ключевое слово или покупателя")
        profile = ProfileData(
            name=args.new_profile,
            keywords=tuple(args.keyword),
            portals=tuple(Portal(p) for p in args.portal) if args.portal else tuple(Portal),
            buyers=buyers,
            buyers_only=bool(buyers),
        )
    raise SystemExit(asyncio.run(initialize(args.data_dir, profile, args.run_cycle)))


if __name__ == "__main__":
    main()
