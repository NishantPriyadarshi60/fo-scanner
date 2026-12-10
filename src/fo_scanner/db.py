"""Postgres helpers. One collector process; no Redis in v1."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from fo_scanner.config import Settings, get_settings

_engine: Engine | None = None


def get_engine(settings: Settings | None = None) -> Engine:
    global _engine
    if _engine is None:
        settings = settings or get_settings()
        _engine = create_engine(
            settings.sqlalchemy_url(),
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=0,
        )
    return _engine


def reset_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None


@contextmanager
def connect(settings: Settings | None = None) -> Iterator:
    engine = get_engine(settings)
    with engine.begin() as conn:
        yield conn


def ensure_schema(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    schema = settings.db_schema
    sql_path = (
        __import__("pathlib").Path(__file__).resolve().parents[2]
        / "sql"
        / "001_init.sql"
    )
    ddl = sql_path.read_text(encoding="utf-8").replace("{{SCHEMA}}", schema)
    statements = [s.strip() for s in ddl.split(";") if s.strip() and not s.strip().startswith("--")]
    with connect(settings) as conn:
        for stmt in statements:
            # Keep leading comment blocks out of empty chunks
            cleaned = "\n".join(
                line for line in stmt.splitlines() if not line.strip().startswith("--")
            ).strip()
            if cleaned:
                conn.execute(text(cleaned))


def ping(settings: Settings | None = None) -> str:
    with connect(settings) as conn:
        row = conn.execute(text("SELECT current_database(), current_user")).one()
        return f"db={row[0]} user={row[1]}"
