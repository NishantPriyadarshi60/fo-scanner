"""Read-only Postgres reader for the dashboard.

Every query runs inside a SET TRANSACTION READ ONLY transaction that is
rolled back afterwards, so the dashboard cannot write even by mistake. It only
issues SELECTs, never calls ensure_schema, and gets connection settings from
the existing Settings loader (it never reads .env itself).
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import date
from typing import Any, Iterator, Sequence

from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import Engine

from fo_scanner.config import Settings, get_settings
from fo_scanner.insights.models import LegRow, SnapshotRow, Target, WallRow
from fo_scanner.market_calendar import now_ist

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


def order_targets_active_first(targets: Sequence[Target], *, today: date | None = None) -> list[Target]:
    """Order targets per underlying: active expiries (expiry >= today) ascending, then expired descending."""
    ref = today or now_ist().date()

    def _key(t: Target):
        if t.expiry >= ref:
            return (t.underlying, 0, t.expiry.toordinal())
        return (t.underlying, 1, -t.expiry.toordinal())

    return sorted(targets, key=_key)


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

    def targets(self, *, today: date | None = None) -> list[Target]:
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
        raw = [Target(r[0], r[1], r[2], int(r[3])) for r in rows]
        return order_targets_active_first(raw, today=today)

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
            SELECT snapshot_id, strike, option_type, last_price, bid, ask, oi, iv, gamma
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

    def latest_orderflow_state(
        self,
        underlying: str = "NIFTY",
        *,
        bars_limit: int = 20,
        events_limit: int = 30,
        signals_limit: int = 20,
    ) -> dict[str, Any]:
        """Read-only fetch of recent orderflow bars, events, 20-depth walls, and persisted signals.

        Returns an empty structure gracefully when orderflow tables have not been migrated yet.
        """
        s = self.schema
        prefix = f"{underlying.strip().upper()}%"
        out: dict[str, Any] = {
            "bars": [],
            "events": [],
            "latest_depth": None,
            "signals": [],
        }

        def _safe_select(sql_str: str, params: dict[str, Any]) -> list[Any]:
            try:
                with self._ro() as conn:
                    return list(conn.execute(text(sql_str), params).all())
            except Exception:
                return []

        bar_rows = _safe_select(
            f"""
            SELECT symbol, security_id, bar_ts, open, high, low, close, volume,
                   buy_vol, sell_vol, bar_delta, session_cvd, max_delta, min_delta,
                   oi_open, oi_close, oi_delta, tick_count, poc, vah, val,
                   buildup_regime, buildup_is_strong, buildup_dp, buildup_doi,
                   footprint, imbalances
            FROM {s}.orderflow_bars_1m
            WHERE symbol LIKE :p
            ORDER BY bar_ts DESC
            LIMIT :lim
            """,
            {"p": prefix, "lim": bars_limit},
        )
        for r in bar_rows:
            out["bars"].append(
                {
                    "symbol": r[0],
                    "security_id": r[1],
                    "bar_ts": r[2].isoformat() if hasattr(r[2], "isoformat") else r[2],
                    "open": _f(r[3]),
                    "high": _f(r[4]),
                    "low": _f(r[5]),
                    "close": _f(r[6]),
                    "volume": int(r[7] or 0),
                    "buy_vol": int(r[8] or 0),
                    "sell_vol": int(r[9] or 0),
                    "bar_delta": int(r[10] or 0),
                    "session_cvd": int(r[11] or 0),
                    "max_delta": int(r[12] or 0),
                    "min_delta": int(r[13] or 0),
                    "oi_open": None if r[14] is None else int(r[14]),
                    "oi_close": None if r[15] is None else int(r[15]),
                    "oi_delta": None if r[16] is None else int(r[16]),
                    "tick_count": int(r[17] or 0),
                    "poc": _f(r[18]),
                    "vah": _f(r[19]),
                    "val": _f(r[20]),
                    "buildup_regime": r[21],
                    "buildup_is_strong": bool(r[22]),
                    "buildup_dp": _f(r[23]),
                    "buildup_doi": None if r[24] is None else int(r[24]),
                    "footprint": r[25] if isinstance(r[25], dict) else {},
                    "imbalances": r[26] if isinstance(r[26], list) else [],
                }
            )

        ev_rows = _safe_select(
            f"""
            SELECT event_uid, symbol, security_id, event_ts, event_type, side, price, qty, strength, details
            FROM {s}.orderflow_events
            WHERE symbol LIKE :p
            ORDER BY event_ts DESC
            LIMIT :lim
            """,
            {"p": prefix, "lim": events_limit},
        )
        for r in ev_rows:
            out["events"].append(
                {
                    "event_uid": r[0],
                    "symbol": r[1],
                    "security_id": r[2],
                    "event_ts": r[3].isoformat() if hasattr(r[3], "isoformat") else r[3],
                    "event_type": r[4],
                    "side": r[5],
                    "price": _f(r[6]),
                    "qty": None if r[7] is None else int(r[7]),
                    "strength": _f(r[8]),
                    "details": r[9] if isinstance(r[9], dict) else {},
                }
            )

        depth_rows = _safe_select(
            f"""
            SELECT symbol, security_id, snap_ts, depth_levels, best_bid, best_ask, spread,
                   total_bid_qty, total_ask_qty, imbalance_ratio, walls
            FROM {s}.orderflow_depth_snapshots
            WHERE symbol LIKE :p
            ORDER BY snap_ts DESC
            LIMIT 1
            """,
            {"p": prefix},
        )
        if depth_rows:
            r = depth_rows[0]
            out["latest_depth"] = {
                "symbol": r[0],
                "security_id": r[1],
                "snap_ts": r[2].isoformat() if hasattr(r[2], "isoformat") else r[2],
                "depth_levels": int(r[3] or 20),
                "best_bid": _f(r[4]),
                "best_ask": _f(r[5]),
                "spread": _f(r[6]),
                "total_bid_qty": int(r[7] or 0),
                "total_ask_qty": int(r[8] or 0),
                "imbalance_ratio": _f(r[9]),
                "walls": r[10] if isinstance(r[10], list) else [],
            }

        sig_rows = _safe_select(
            f"""
            SELECT signal_uid, symbol, signal_ts, direction, setup_type, tier,
                   entry_ref, invalidation_level, target_level,
                   gex_regime, spot, zero_gamma_flip, net_gex_cr, reasons, context
            FROM {s}.orderflow_signals
            WHERE symbol LIKE :p
            ORDER BY signal_ts DESC
            LIMIT :lim
            """,
            {"p": prefix, "lim": signals_limit},
        )
        for r in sig_rows:
            out["signals"].append(
                {
                    "signal_uid": r[0],
                    "symbol": r[1],
                    "signal_ts": r[2].isoformat() if hasattr(r[2], "isoformat") else r[2],
                    "direction": r[3],
                    "setup_type": r[4],
                    "tier": r[5],
                    "entry_ref": _f(r[6]),
                    "invalidation_level": _f(r[7]),
                    "target_level": _f(r[8]),
                    "gex_regime": r[9],
                    "spot": _f(r[10]),
                    "zero_gamma_flip": _f(r[11]),
                    "net_gex_cr": _f(r[12]),
                    "reasons": r[13] if isinstance(r[13], list) else [],
                    "context": r[14] if isinstance(r[14], dict) else {},
                }
            )

        return out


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
        gamma=_f(r[8]) if len(r) > 8 else None,
    )
