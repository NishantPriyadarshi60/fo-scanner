"""Read-only Postgres reader for the dashboard.

Every query runs inside a `SET TRANSACTION READ ONLY` transaction that is
rolled back afterwards, so the dashboard cannot write even by mistake. It only
issues SELECTs, never calls `ensure_schema`, and gets connection settings from
the existing `Settings` loader (it never reads `.env` itself).
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import date
from typing import Iterator, Sequence

from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import Engine

from fo_scanner.config import Settings, get_settings
from fo_scanner.insights.models import LegRow, SnapshotRow, Target, WallRow

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def safe_schema(name: str) -> str:
    if not _IDENT.match(name or ""):
        raise ValueError(f"Unsafe schema name {name!r}")
    return name


def _f(x) -> float | None:
    return None if x is None else float(x)


def _tied(raw) -> bool:
    if raw is None:
        return False
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    try:
        return len(raw) > 1
    except TypeError:
        return False


class PostgresChainSource:
    mode = "postgres"

    def __init__(self, settings: Settings | None = None, engine: Engine | None = None):
        self._settings = settings or get_settings()
        self.schema = safe_schema(self._settings.db_schema)
        self._engine = engine or create_engine(
            self._settings.sqlalchemy_url(),
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=0,
            connect_args={"connect_timeout": 10},
        )

    @contextmanager
    def _ro(self) -> Iterator:
        with self._engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            try:
                yield conn
            finally:
                conn.rollback()

    def targets(self) -> list[Target]:
        s = self.schema
        sql = text(
            f"""
            SELECT underlying, expiry, max(received_at) AS last_at, count(*) AS n
            FROM {s}.chain_snapshots
            WHERE received_at >= now() - interval '10 days'
            GROUP BY underlying, expiry
            ORDER BY underlying, expiry
            """
        )
        with self._ro() as conn:
            rows = conn.execute(sql).all()
        return [Target(r[0], r[1], r[2], int(r[3])) for r in rows]

    def session_snapshots(self, underlying: str, expiry: date) -> list[SnapshotRow]:
        s = self.schema
        sql = text(
            f"""
            WITH latest AS (
                SELECT received_at FROM {s}.chain_snapshots
                WHERE underlying = :u AND expiry = :e
                ORDER BY received_at DESC LIMIT 1
            )
            SELECT cs.id, cs.received_at, cs.underlying_ltp, cs.synthetic_f, cs.atm_strike,
                   cs.basis, cs.spot_stale, cs.pcr_full, cs.in_settlement_window,
                   mp.max_pain_strike, mp.tied_strikes
            FROM latest
            JOIN {s}.chain_snapshots cs
              ON cs.underlying = :u AND cs.expiry = :e
             AND cs.received_at <= latest.received_at
             AND cs.received_at >= (date_trunc('day', latest.received_at AT TIME ZONE 'Asia/Kolkata')
                                    AT TIME ZONE 'Asia/Kolkata')
            LEFT JOIN LATERAL (
                SELECT max_pain_strike, tied_strikes FROM {s}.max_pain_results m
                WHERE m.snapshot_id = cs.id ORDER BY m.id DESC LIMIT 1
            ) mp ON TRUE
            ORDER BY cs.received_at
            """
        )
        with self._ro() as conn:
            rows = conn.execute(sql, {"u": underlying, "e": expiry}).all()
        return [
            SnapshotRow(
                id=int(r[0]),
                received_at=r[1],
                underlying_ltp=_f(r[2]),
                synthetic_f=_f(r[3]),
                atm_strike=_f(r[4]),
                basis=_f(r[5]),
                spot_stale=r[6],
                pcr_full=_f(r[7]),
                in_settlement_window=r[8],
                max_pain_strike=_f(r[9]),
                max_pain_tied=r[9] is None and _tied(r[10]),
            )
            for r in rows
        ]

    def legs(self, snapshot_id: int) -> list[LegRow]:
        s = self.schema
        sql = text(
            f"""
            SELECT snapshot_id, strike, option_type, last_price, bid, ask, oi, iv
            FROM {s}.chain_legs WHERE snapshot_id = :sid
            """
        )
        with self._ro() as conn:
            rows = conn.execute(sql, {"sid": snapshot_id}).all()
        return [_leg(r) for r in rows]

    def atm_legs(self, snapshot_ids: Sequence[int]) -> dict[int, list[LegRow]]:
        if not snapshot_ids:
            return {}
        s = self.schema
        # Nearest listed strike to atm_strike / synthetic_f / spot, per snapshot.
        sql = text(
            f"""
            SELECT l.snapshot_id, l.strike, l.option_type, l.last_price, l.bid, l.ask, l.oi, l.iv
            FROM {s}.chain_snapshots cs
            JOIN LATERAL (
                SELECT x.strike FROM {s}.chain_legs x
                WHERE x.snapshot_id = cs.id
                ORDER BY abs(x.strike - COALESCE(cs.atm_strike, cs.synthetic_f, cs.underlying_ltp))
                LIMIT 1
            ) a ON TRUE
            JOIN {s}.chain_legs l ON l.snapshot_id = cs.id AND l.strike = a.strike
            WHERE cs.id IN :ids
            """
        ).bindparams(bindparam("ids", expanding=True))
        out: dict[int, list[LegRow]] = {int(i): [] for i in snapshot_ids}
        with self._ro() as conn:
            for r in conn.execute(sql, {"ids": [int(i) for i in snapshot_ids]}).all():
                out.setdefault(int(r[0]), []).append(_leg(r))
        return out

    def walls(self, snapshot_id: int) -> list[WallRow]:
        s = self.schema
        sql = text(
            f"""
            SELECT side, rank, strike, oi FROM {s}.chain_walls
            WHERE snapshot_id = :sid ORDER BY side, rank
            """
        )
        with self._ro() as conn:
            rows = conn.execute(sql, {"sid": snapshot_id}).all()
        return [WallRow(str(r[0]).strip(), int(r[1]), float(r[2]), _f(r[3])) for r in rows]


    def snapshot_points(self, underlying: str, start, end) -> list[dict]:
        """received_at / synthetic_f / underlying_ltp in [start, end] (any expiry) — for alignment probes."""
        s = self.schema
        sql = text(
            f"""
            SELECT received_at, synthetic_f, underlying_ltp, expiry
            FROM {s}.chain_snapshots
            WHERE underlying = :u AND received_at >= :a AND received_at <= :b
            ORDER BY received_at
            """
        )
        with self._ro() as conn:
            rows = conn.execute(sql, {"u": underlying, "a": start, "b": end}).all()
        return [
            {"received_at": r[0], "synthetic_f": _f(r[1]), "underlying_ltp": _f(r[2]), "expiry": r[3]}
            for r in rows
        ]


def _leg(r) -> LegRow:
    return LegRow(
        snapshot_id=int(r[0]),
        strike=float(r[1]),
        option_type=str(r[2]).strip(),
        last_price=_f(r[3]),
        bid=_f(r[4]),
        ask=_f(r[5]),
        oi=_f(r[6]),
        iv=_f(r[7]),
    )
