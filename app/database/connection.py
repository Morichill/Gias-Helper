"""Каждая операция получает отдельную AsyncSession в пределах своего event loop."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, data_directory
from app.core.text import norm

from .models import AppSettings


def configure_sqlite(dbapi: Any, record: Any) -> None:
    dbapi.isolation_level = None
    dbapi.create_function("rb_normalize", 1, norm, deterministic=True)
    cursor = dbapi.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def begin_sqlite(connection: Connection) -> None:
    # Захватываем право записи до чтения текущей версии закупки.
    write = connection.get_execution_options().get("write", False)
    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")


def migrate(connection: Connection) -> None:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).with_name("migrations")).replace("%", "%%")
    )
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


class Database:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = data_directory(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "monitor.sqlite3"
        self.engine = create_async_engine(
            URL.create("sqlite+aiosqlite", database=str(self.path)), connect_args={"timeout": 15}
        )
        event.listen(self.engine.sync_engine, "connect", configure_sqlite)
        event.listen(self.engine.sync_engine, "begin", begin_sqlite)
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self._writers = async_sessionmaker(
            self.engine.execution_options(write=True), expire_on_commit=False
        )

    async def initialize(self) -> None:
        async with self.engine.execution_options(write=True).begin() as connection:
            await connection.run_sync(migrate)
        async with self.write() as session:
            if await session.get(AppSettings, 1) is None:
                defaults = Settings(archive_root=self.directory / "archives")
                session.add(AppSettings(payload=defaults.model_dump(mode="json")))

    @asynccontextmanager
    async def write(self) -> AsyncIterator[AsyncSession]:
        async with self._writers.begin() as session:
            yield session

    @asynccontextmanager
    async def read(self) -> AsyncIterator[AsyncSession]:
        async with self._sessions() as session:
            yield session

    async def close(self) -> None:
        await self.engine.dispose()
