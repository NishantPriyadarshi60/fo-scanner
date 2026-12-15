"""The dashboard's Postgres reader must be read-only and SELECT-only."""

from datetime import date, datetime
from pathlib import Path

import pytest

from fo_scanner.insights import postgres_source
from fo_scanner.insights.postgres_source import PostgresChainSource, safe_schema
from fo_scanner.market_calendar import IST


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class FakeConn:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.log.append(sql)
        if sql.strip().upper().startswith("SET TRANSACTION"):
            return _Result([])
        return _Result(self.rows.pop(0) if self.rows else [])

    def rollback(self):
        self.log.append("ROLLBACK")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeEngine:
    def __init__(self, rows=None):
        self.log, self.rows = [], list(rows or [])

    def connect(self):
        return FakeConn(self.log, self.rows)

    def begin(self):  # pragma: no cover - must never be used
        raise AssertionError("dashboard must not open write transactions")


class S:
    db_schema = "test"


def _src(rows=None):
    eng = FakeEngine(rows)
    return PostgresChainSource(settings=S(), engine=eng), eng


def test_every_query_is_read_only_select_and_rolled_back():
    t = datetime(2026, 12, 11, 10, 0, tzinfo=IST)
    src, eng = _src(
        [
            [("NIFTY", date(2026, 12, 15), t, 5)],
            [(1, t, 25900.0, 25920.0, 25900.0, 20.0, False, 0.9, False, None, [25900.0, 25950.0])],
            [(1, 25900.0, "CE", 100.0, 99.0, 101.0, 1000, 12.0)],
            [(1, 25900.0, "PE", 100.0, 99.0, 101.0, 1000, 12.0)],
            [("CE", 1, 26000.0, 5000)],
        ]
    )
    assert src.targets()[0].underlying == "NIFTY"
    snaps = src.session_snapshots("NIFTY", date(2026, 12, 15))
    assert snaps[0].max_pain_tied is True and snaps[0].max_pain_strike is None
    assert src.legs(1)[0].option_type == "CE"
    assert src.atm_legs([1])[1][0].option_type == "PE"
    assert src.atm_legs([]) == {}
    assert src.walls(1)[0].strike == 26000.0

    queries = [q for q in eng.log if q not in ("ROLLBACK",)]
    sets = [q for q in queries if q.startswith("SET TRANSACTION READ ONLY")]
    selects = [q for q in queries if not q.startswith("SET TRANSACTION")]
    assert len(sets) == 5 and eng.log.count("ROLLBACK") == 5
    for q in selects:
        head = q.strip().split()[0].upper()
        assert head in {"SELECT", "WITH"}, q
        for verb in ("INSERT", "UPDATE", "DELETE", "ALTER", "CREATE", "DROP", "TRUNCATE"):
            assert f"{verb} " not in q.upper()
        assert "test." in q


@pytest.mark.parametrize("bad", ["", "test;drop", "a b", "1abc", "x" * 70])
def test_schema_name_validated(bad):
    with pytest.raises(ValueError):
        safe_schema(bad)


def test_module_never_reads_env_or_applies_migrations():
    import ast

    tree = ast.parse(Path(postgres_source.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported |= {f"{node.module}.{a.name}" for a in node.names}
        elif isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
    assert "fo_scanner.db.ensure_schema" not in imported
    assert not any("dotenv" in name for name in imported)
    calls = {
        n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
    }
    assert "ensure_schema" not in calls and "open" not in calls and "load_dotenv" not in calls
    # Connection settings only come from the existing Settings loader.
    assert "fo_scanner.config.get_settings" in imported
