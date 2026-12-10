"""Postgres helpers. One collector process; no Redis in v1."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from fo_scanner.config import Settings, get_settings

_engine: Engine | None = None
SQL_DIR = Path(__file__).resolve().parents[2] / "sql"


def get_engine(settings: Settings | None = None) -> Engine:
    global _engine
    if _engine is None:
        settings = settings or get_settings()
        _engine = create_engine(
            settings.sqlalchemy_url(),
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=0,
            connect_args={"connect_timeout": 10},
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


def migration_statements(sql_text: str, schema: str) -> list[str]:
    """Split a migration file into executable statements.

    Full-line `--` comments are removed *before* splitting on `;` so a semicolon
    inside a comment cannot create a bogus statement fragment. Leading comments
    must not drop a following CREATE SCHEMA.
    """
    ddl = sql_text.replace("{{SCHEMA}}", schema)
    without_line_comments = "\n".join(
        line for line in ddl.splitlines() if not line.strip().startswith("--")
    )
    out: list[str] = []
    for stmt in without_line_comments.split(";"):
        cleaned = stmt.strip()
        if cleaned:
            out.append(cleaned)
    return out


def _run_sql_file(conn, path: Path, schema: str) -> None:
    ddl = path.read_text(encoding="utf-8-sig")
    for stmt in migration_statements(ddl, schema):
        conn.execute(text(stmt))


def ensure_schema(settings: Settings | None = None) -> None:
    """Apply new sql/*.sql files once. Skips already-recorded migrations (avoids index lock storms)."""
    settings = settings or get_settings()
    schema = settings.db_schema
    migrations = sorted(SQL_DIR.glob("*.sql"))
    with connect(settings) as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS {schema}.schema_migrations (
                    filename   TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        applied = {
            row[0]
            for row in conn.execute(
                text(f"SELECT filename FROM {schema}.schema_migrations")
            )
        }
        # Bootstrap: if core tables already exist but history is empty, mark 001 applied.
        if "001_init.sql" not in applied:
            exists = conn.execute(
                text("SELECT to_regclass(:q)"),
                {"q": f"{schema}.chain_snapshots"},
            ).scalar()
            if exists:
                conn.execute(
                    text(
                        f"INSERT INTO {schema}.schema_migrations(filename) VALUES (:f)"
                    ),
                    {"f": "001_init.sql"},
                )
                applied.add("001_init.sql")
        for path in migrations:
            if path.name in applied:
                continue
            _run_sql_file(conn, path, schema)
            conn.execute(
                text(f"INSERT INTO {schema}.schema_migrations(filename) VALUES (:f)"),
                {"f": path.name},
            )


def ping(settings: Settings | None = None) -> str:
    with connect(settings) as conn:
        row = conn.execute(text("SELECT current_database(), current_user")).one()
        return f"db={row[0]} user={row[1]}"
