from pathlib import Path

from fo_scanner.db import SQL_DIR, migration_statements


def test_init_keeps_create_schema_after_leading_comments():
    sql = (SQL_DIR / "001_init.sql").read_text(encoding="utf-8")
    stmts = migration_statements(sql, "test")
    assert stmts, "001_init.sql produced no statements"
    assert stmts[0].upper().startswith("CREATE SCHEMA")
    assert "test" in stmts[0]


def test_comment_semicolon_does_not_split_statement():
    sql = """
-- note; this semicolon must not start a statement
CREATE SCHEMA IF NOT EXISTS {{SCHEMA}};
ALTER TABLE {{SCHEMA}}.chain_legs ADD COLUMN IF NOT EXISTS previous_oi BIGINT;
"""
    stmts = migration_statements(sql, "test")
    assert len(stmts) == 2
    assert stmts[0].startswith("CREATE SCHEMA")
    assert "previous_oi" in stmts[1]


def test_migration_files_are_numbered_and_present():
    names = sorted(p.name for p in Path(SQL_DIR).glob("*.sql"))
    assert names[0] == "001_init.sql"
    assert "004_settlement_window.sql" in names
    assert "005_fallback_id.sql" in names
