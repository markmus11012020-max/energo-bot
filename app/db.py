from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _configure_sqlite(dbapi_connection, _connection_record) -> None:  # noqa: ANN001
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def init_db(database_url: str) -> Engine:
    """Создаёт движок и таблицы. Вызывается при старте приложения и в тестах."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()

    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        Path(url.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False, "timeout": 15},
        pool_pre_ping=True,
        future=True,
    )
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _configure_sqlite)

    from . import models  # noqa: F401  (регистрация таблиц в metadata)

    Base.metadata.create_all(engine)
    if engine.dialect.name == "sqlite":
        _apply_sqlite_migrations(engine)
    _engine = engine
    _SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    return engine


# Миграции для уже существующей SQLite-базы: create_all не добавляет колонки в старые таблицы.
_COLUMN_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "owners": [
        ("phone", "VARCHAR(60) NOT NULL DEFAULT ''"),
        ("opening_balance", "NUMERIC(12, 2) NOT NULL DEFAULT 0"),
        ("opening_balance_note", "TEXT NOT NULL DEFAULT ''"),
        ("opening_balance_manual", "BOOLEAN NOT NULL DEFAULT 0"),
        ("source_key", "VARCHAR(80)"),
    ],
    "periods": [
        ("tariff", "NUMERIC(10, 4)"),
        ("mop", "NUMERIC(12, 2)"),
    ],
    "payments": [
        ("consumption", "NUMERIC(12, 2)"),
        ("charge", "NUMERIC(12, 2)"),
        ("balance_in", "NUMERIC(12, 2)"),
        ("due_total", "NUMERIC(12, 2)"),
        ("paid_total", "NUMERIC(12, 2)"),
        ("balance_out", "NUMERIC(12, 2)"),
        ("tolerance", "NUMERIC(12, 2)"),
        ("calc_result", "VARCHAR(30) NOT NULL DEFAULT ''"),
        ("review_reason", "TEXT NOT NULL DEFAULT ''"),
        ("manual_status", "VARCHAR(20)"),
        ("manual_amount", "NUMERIC(12, 2)"),
    ],
    "submissions": [
        ("kind", "VARCHAR(30) NOT NULL DEFAULT 'submission'"),
        ("is_current", "BOOLEAN NOT NULL DEFAULT 1"),
        ("is_correction", "BOOLEAN NOT NULL DEFAULT 0"),
        ("requires_review", "BOOLEAN NOT NULL DEFAULT 0"),
        ("amount_declared", "NUMERIC(12, 2)"),
        ("consumption_snapshot", "NUMERIC(12, 2)"),
        ("charge_snapshot", "NUMERIC(12, 2)"),
        ("due_snapshot", "NUMERIC(12, 2)"),
        ("paid_total_snapshot", "NUMERIC(12, 2)"),
        ("balance_in_snapshot", "NUMERIC(12, 2)"),
        ("balance_out_snapshot", "NUMERIC(12, 2)"),
        ("tariff_snapshot", "NUMERIC(10, 4)"),
        ("mop_snapshot", "NUMERIC(12, 2)"),
        ("auto_result", "VARCHAR(30) NOT NULL DEFAULT ''"),
        ("auto_reason", "TEXT NOT NULL DEFAULT ''"),
        ("receipt_received_at", "DATETIME"),
        ("meter_received_at", "DATETIME"),
    ],
    "dialog_states": [
        ("context", "TEXT NOT NULL DEFAULT ''"),
    ],
}


def _apply_sqlite_migrations(engine: Engine) -> None:
    with engine.begin() as conn:
        for table, columns in _COLUMN_MIGRATIONS.items():
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            if not existing:
                continue
            for name, ddl in columns:
                if name not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_owners_source_key ON owners (source_key)"
        )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_import_issues_status ON import_issues (status)"
        )


def dispose_db() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def new_session() -> Session:
    if _SessionLocal is None:
        raise RuntimeError("База данных не инициализирована: вызовите init_db()")
    return _SessionLocal()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    session = new_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency."""
    session = new_session()
    try:
        yield session
    finally:
        session.close()
