"""Приложение передаёт соединение. CLI Alembic открывает БД из RB_TENDER_HOME."""

from typing import Any, Literal

from alembic import context
from sqlalchemy import URL, Connection, create_engine, event

from app.core.config import data_directory
from app.database.connection import begin_sqlite, configure_sqlite
from app.database.models import Base
from app.database.types import FixedDecimal, UTCDateTime


def render_item(kind: str, obj: Any, autogen_context: Any) -> str | Literal[False]:
    # Ревизии должны сохранять физические типы независимо от будущей версии ORM.
    if kind == "type":
        if isinstance(obj, FixedDecimal):
            return "sa.Integer()"
        if isinstance(obj, UTCDateTime):
            return "sa.DateTime()"
    return False


def run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=True,
        render_item=render_item,
        transactional_ddl=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if supplied := context.config.attributes.get("connection"):
    run(supplied)
else:
    directory = data_directory()
    directory.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        URL.create("sqlite", database=str(directory / "monitor.sqlite3")),
        execution_options={"write": True},
    )
    event.listen(engine, "connect", configure_sqlite)
    event.listen(engine, "begin", begin_sqlite)
    with engine.begin() as conn:
        run(conn)
    engine.dispose()
