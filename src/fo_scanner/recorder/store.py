"""Persist raw events and normalized chain snapshots."""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from fo_scanner.analytics.chain_facts import compute_chain_facts
from fo_scanner.analytics.max_pain import OptionOiRow, compute_max_pain
from fo_scanner.analytics.synthetic_forward import StrikeQuote, compute_synthetic_forward
from fo_scanner.config import Settings, get_settings
from fo_scanner.market_calendar import as_ist, in_expiry_settlement_window, spot_may_be_stale
from fo_scanner.providers.dhan_adapter import OptionChainSnapshot

log = logging.getLogger(__name__)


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

    def snapshot_already_stored(self, conn: Connection, snap: OptionChainSnapshot) -> bool:
        """True when this queued snapshot was already inserted.

        Match on fallback_id only. received_at can collide when two fetches
        land in the same Windows clock tick (~15 ms).
        """
        fallback_id = getattr(snap, "fallback_id", None)
        if not fallback_id:
            return False
        row = conn.execute(
            text(
                f"""
                SELECT id FROM {self.schema}.chain_snapshots
                WHERE fallback_id = :fallback_id
                LIMIT 1
                """
            ),
            {"fallback_id": fallback_id},
        ).first()
        return row is not None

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
        by_strike: dict[float, dict[str, object]] = {}
        for leg in snap.legs:
            slot = by_strike.setdefault(
                leg.strike, {"ce_bid": None, "ce_ask": None, "pe_bid": None, "pe_ask": None}
            )
            if leg.option_type == "CE":
                slot["ce_bid"], slot["ce_ask"] = leg.bid, leg.ask
            elif leg.option_type == "PE":
                slot["pe_bid"], slot["pe_ask"] = leg.bid, leg.ask
        fwd = compute_synthetic_forward(
            [
                StrikeQuote(
                    strike=k,
                    call_bid=v["ce_bid"],  # type: ignore[arg-type]
                    call_ask=v["ce_ask"],  # type: ignore[arg-type]
                    put_bid=v["pe_bid"],  # type: ignore[arg-type]
                    put_ask=v["pe_ask"],  # type: ignore[arg-type]
                )
                for k, v in by_strike.items()
            ],
            spot=snap.underlying_ltp,
        )
        facts = compute_chain_facts(snap.legs, top_n=3)
        observed_at = as_ist(snap.received_at)
        stale = spot_may_be_stale(observed_at)
        settlement = in_expiry_settlement_window(snap.expiry, observed_at)

        row = conn.execute(
            text(
                f"""
                INSERT INTO {self.schema}.chain_snapshots
                    (underlying, under_security_id, under_segment, expiry,
                     underlying_ltp, strike_count, price_obs_at, oi_obs_at,
                     greeks_obs_at, raw_event_id, payload, received_at,
                     synthetic_f, atm_strike, basis, spot_stale, pcr_full,
                     in_settlement_window, fallback_id)
                VALUES
                    (:underlying, :under_security_id, :under_segment, CAST(:expiry AS date),
                     :underlying_ltp, :strike_count, :price_obs_at, :oi_obs_at,
                     :greeks_obs_at, :raw_event_id, CAST(:payload AS jsonb), :received_at,
                     :synthetic_f, :atm_strike, :basis, :spot_stale, :pcr_full,
                     :in_settlement_window, :fallback_id)
                ON CONFLICT (fallback_id) WHERE fallback_id IS NOT NULL DO NOTHING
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
                        "call_oi_total": facts.call_oi_total,
                        "put_oi_total": facts.put_oi_total,
                        "synth_n_strikes": fwd.n_strikes_used,
                    }
                ),
                "received_at": snap.received_at,
                "synthetic_f": fwd.synthetic_f,
                "atm_strike": fwd.atm_strike,
                "basis": fwd.basis,
                "spot_stale": stale,
                "pcr_full": facts.pcr_full,
                "in_settlement_window": settlement,
                "fallback_id": getattr(snap, "fallback_id", None),
            },
        ).first()
        if row is None:
            existing = conn.execute(
                text(
                    f"""
                    SELECT id FROM {self.schema}.chain_snapshots
                    WHERE fallback_id = :fallback_id
                    LIMIT 1
                    """
                ),
                {"fallback_id": getattr(snap, "fallback_id", None)},
            ).first()
            if existing is None:
                raise RuntimeError("Snapshot insert conflicted but no existing fallback_id row was found")
            return int(existing[0])
        snapshot_id = int(row[0])

        walls = (*facts.top_call_walls, *facts.top_put_walls)
        if walls:
            conn.execute(
                text(
                    f"""
                    INSERT INTO {self.schema}.chain_walls
                        (snapshot_id, side, rank, strike, oi)
                    VALUES
                        (:snapshot_id, :side, :rank, :strike, :oi)
                    """
                ),
                [
                    {
                        "snapshot_id": snapshot_id,
                        "side": wall.side,
                        "rank": wall.rank,
                        "strike": wall.strike,
                        "oi": wall.oi,
                    }
                    for wall in walls
                ],
            )

        if snap.legs:
            conn.execute(
                text(
                    f"""
                    INSERT INTO {self.schema}.chain_legs
                        (snapshot_id, strike, option_type, security_id, last_price,
                         bid, ask, bid_qty, ask_qty, volume, oi, previous_oi, oi_change,
                         previous_close_price, average_price, iv,
                         delta, gamma, theta, vega)
                    VALUES
                        (:snapshot_id, :strike, :option_type, :security_id, :last_price,
                         :bid, :ask, :bid_qty, :ask_qty, :volume, :oi, :previous_oi,
                         :oi_change, :previous_close_price, :average_price, :iv,
                         :delta, :gamma, :theta, :vega)
                    """
                ),
                [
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
                        "previous_oi": leg.previous_oi,
                        "oi_change": leg.oi_change,
                        "previous_close_price": leg.previous_close_price,
                        "average_price": leg.average_price,
                        "iv": leg.iv,
                        "delta": leg.delta,
                        "gamma": leg.gamma,
                        "theta": leg.theta,
                        "vega": leg.vega,
                    }
                    for leg in snap.legs
                ],
            )

        self._store_max_pain(conn, snapshot_id, snap)
        log.info(
            "Metrics snapshot_id=%s F=%s atm=%s basis=%s pcr=%.4f walls_ce=%s walls_pe=%s stale=%s",
            snapshot_id,
            fwd.synthetic_f,
            fwd.atm_strike,
            fwd.basis,
            facts.pcr_full if facts.pcr_full is not None else float("nan"),
            [(w.strike, w.oi) for w in facts.top_call_walls],
            [(w.strike, w.oi) for w in facts.top_put_walls],
            stale,
        )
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
