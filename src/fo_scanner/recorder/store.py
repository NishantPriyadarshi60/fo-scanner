"""Persist raw events and normalized chain snapshots."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from fo_scanner.analytics.max_pain import OptionOiRow, compute_max_pain
from fo_scanner.config import Settings, get_settings
from fo_scanner.providers.dhan_adapter import OptionChainSnapshot


class ChainStore:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.schema = self.settings.db_schema

    def insert_raw_event(
        self,
        conn: Connection,
        *,
        event_type: str,
        payload: dict[str, Any],
        underlying: str | None = None,
        expiry: str | None = None,
        request_key: str | None = None,
        http_status: int | None = None,
        error: str | None = None,
    ) -> int:
        row = conn.execute(
            text(
                f"""
                INSERT INTO {self.schema}.raw_events
                    (event_type, underlying, expiry, request_key, http_status, payload, error)
                VALUES
                    (:event_type, :underlying, CAST(:expiry AS date), :request_key,
                     :http_status, CAST(:payload AS jsonb), :error)
                RETURNING id
                """
            ),
            {
                "event_type": event_type,
                "underlying": underlying,
                "expiry": expiry,
                "request_key": request_key,
                "http_status": http_status,
                "payload": json.dumps(payload),
                "error": error,
            },
        ).one()
        return int(row[0])

    def insert_snapshot(self, conn: Connection, snap: OptionChainSnapshot) -> int:
        raw_id = self.insert_raw_event(
            conn,
            event_type="option_chain",
            payload=snap.raw,
            underlying=snap.underlying.key,
            expiry=snap.expiry.isoformat(),
            request_key=f"{snap.underlying.key}:{snap.expiry.isoformat()}",
            http_status=200,
        )
        row = conn.execute(
            text(
                f"""
                INSERT INTO {self.schema}.chain_snapshots
                    (underlying, under_security_id, under_segment, expiry,
                     underlying_ltp, strike_count, price_obs_at, oi_obs_at,
                     greeks_obs_at, raw_event_id, payload, received_at)
                VALUES
                    (:underlying, :under_security_id, :under_segment, CAST(:expiry AS date),
                     :underlying_ltp, :strike_count, :price_obs_at, :oi_obs_at,
                     :greeks_obs_at, :raw_event_id, CAST(:payload AS jsonb), :received_at)
                RETURNING id
                """
            ),
            {
                "underlying": snap.underlying.key,
                "under_security_id": snap.underlying.security_id,
                "under_segment": snap.underlying.exchange_segment,
                "expiry": snap.expiry.isoformat(),
                "underlying_ltp": snap.underlying_ltp,
                "strike_count": len({leg.strike for leg in snap.legs}),
                "price_obs_at": snap.price_obs_at,
                "oi_obs_at": snap.oi_obs_at,
                "greeks_obs_at": snap.greeks_obs_at,
                "raw_event_id": raw_id,
                # Full JSON lives once in raw_events — do not duplicate (~2x storage).
                "payload": json.dumps(
                    {
                        "raw_event_id": raw_id,
                        "underlying_ltp": snap.underlying_ltp,
                        "leg_count": len(snap.legs),
                    }
                ),
                "received_at": snap.received_at,
            },
        ).one()
        snapshot_id = int(row[0])

        for leg in snap.legs:
            conn.execute(
                text(
                    f"""
                    INSERT INTO {self.schema}.chain_legs
                        (snapshot_id, strike, option_type, security_id, last_price,
                         bid, ask, bid_qty, ask_qty, volume, oi, oi_change, iv,
                         delta, gamma, theta, vega)
                    VALUES
                        (:snapshot_id, :strike, :option_type, :security_id, :last_price,
                         :bid, :ask, :bid_qty, :ask_qty, :volume, :oi, :oi_change, :iv,
                         :delta, :gamma, :theta, :vega)
                    """
                ),
                {
                    "snapshot_id": snapshot_id,
                    "strike": leg.strike,
                    "option_type": leg.option_type,
                    "security_id": leg.security_id,
                    "last_price": leg.last_price,
                    "bid": leg.bid,
                    "ask": leg.ask,
                    "bid_qty": leg.bid_qty,
                    "ask_qty": leg.ask_qty,
                    "volume": leg.volume,
                    "oi": leg.oi,
                    "oi_change": leg.oi_change,
                    "iv": leg.iv,
                    "delta": leg.delta,
                    "gamma": leg.gamma,
                    "theta": leg.theta,
                    "vega": leg.vega,
                },
            )

        self._store_max_pain(conn, snapshot_id, snap)
        return snapshot_id

    def _store_max_pain(
        self, conn: Connection, snapshot_id: int, snap: OptionChainSnapshot
    ) -> None:
        by_strike: dict[float, dict[str, int | None]] = {}
        for leg in snap.legs:
            slot = by_strike.setdefault(leg.strike, {"CE": None, "PE": None})
            slot[leg.option_type] = leg.oi
        rows = [
            OptionOiRow(strike=k, call_oi=v["CE"], put_oi=v["PE"])
            for k, v in sorted(by_strike.items())
        ]
        result = compute_max_pain(rows, multiplier=snap.underlying.multiplier)
        conn.execute(
            text(
                f"""
                INSERT INTO {self.schema}.max_pain_results
                    (snapshot_id, underlying, expiry, multiplier, max_pain_strike,
                     min_payout, tied_strikes, coverage_strikes, missing_oi_legs, payout_curve)
                VALUES
                    (:snapshot_id, :underlying, CAST(:expiry AS date), :multiplier,
                     :max_pain_strike, :min_payout, CAST(:tied_strikes AS jsonb),
                     :coverage_strikes, :missing_oi_legs, CAST(:payout_curve AS jsonb))
                """
            ),
            {
                "snapshot_id": snapshot_id,
                "underlying": snap.underlying.key,
                "expiry": snap.expiry.isoformat(),
                "multiplier": snap.underlying.multiplier,
                "max_pain_strike": result.max_pain_strike,
                "min_payout": result.min_payout,
                "tied_strikes": json.dumps(list(result.tied_strikes)),
                "coverage_strikes": result.coverage_strikes,
                "missing_oi_legs": result.missing_oi_legs,
                "payout_curve": json.dumps(
                    [{"strike": s, "payout": p} for s, p in result.payout_curve]
                ),
            },
        )
