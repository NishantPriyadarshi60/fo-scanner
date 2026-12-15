"""Deterministic synthetic chain data for `--demo` (no Postgres needed).

Prices come from Black-76 on a random-walk forward with a simple IV smile; OI
evolves with a little flow so all buildup states appear. Snapshot metrics are
computed with the same analytics the recorder uses (synthetic F, chain facts,
max pain). One deliberate basis glitch is injected so the QC panel has
something to flag.
"""

from __future__ import annotations

import math
import random
from datetime import date, datetime, time, timedelta
from typing import Sequence

from fo_scanner.analytics.chain_facts import compute_chain_facts
from fo_scanner.analytics.max_pain import OptionOiRow, compute_max_pain
from fo_scanner.analytics.synthetic_forward import StrikeQuote, compute_synthetic_forward
from fo_scanner.insights.models import LegRow, SnapshotRow, Target, WallRow
from fo_scanner.market_calendar import IST, in_expiry_settlement_window, spot_may_be_stale
from fo_scanner.providers.dhan_adapter import ChainLeg

DEMO_DAY = date(2026, 12, 11)

# underlying -> (spot, strike step, strikes each side, base IV %, expiries)
DEMO_SERIES: dict[str, tuple[float, float, int, float, tuple[date, ...]]] = {
    "NIFTY": (25910.0, 50.0, 25, 11.5, (date(2026, 12, 15), date(2026, 12, 22))),
    "BANKNIFTY": (59240.0, 100.0, 25, 13.0, (date(2026, 12, 29), date(2027, 1, 26))),
}


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black76(f: float, k: float, t: float, vol: float, call: bool) -> float:
    if t <= 0 or vol <= 0:
        return max(0.0, f - k) if call else max(0.0, k - f)
    sd = vol * math.sqrt(t)
    d1 = (math.log(f / k) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if call:
        return f * _ncdf(d1) - k * _ncdf(d2)
    return k * _ncdf(-d2) - f * _ncdf(-d1)


def _tick(x: float) -> float:
    return max(0.05, round(round(x / 0.05) * 0.05, 2))


class DemoChainSource:
    mode = "demo"

    def __init__(
        self,
        day: date = DEMO_DAY,
        *,
        start: time = time(9, 15),
        minutes: int = 255,
        step_seconds: int = 60,
        seed: int = 7,
    ):
        self.day = day
        self.start = datetime.combine(day, start, tzinfo=IST)
        self.minutes = minutes
        self.step_seconds = step_seconds
        self.seed = seed
        self._cache: dict[tuple[str, date], tuple[list[SnapshotRow], dict[int, list[LegRow]], dict[int, list[WallRow]]]] = {}
        self._legs_by_id: dict[int, list[LegRow]] = {}
        self._walls_by_id: dict[int, list[WallRow]] = {}
        self._next_id = 1

    # ---- ChainSource ---------------------------------------------------
    def targets(self) -> list[Target]:
        out = []
        n = self.minutes * 60 // self.step_seconds + 1
        last = self.start + timedelta(seconds=(n - 1) * self.step_seconds)
        for u, (_, _, _, _, exps) in DEMO_SERIES.items():
            for e in exps:
                out.append(Target(u, e, last, n))
        return out

    def session_snapshots(self, underlying: str, expiry: date) -> list[SnapshotRow]:
        if underlying not in DEMO_SERIES or expiry not in DEMO_SERIES[underlying][4]:
            return []
        return list(self._build(underlying, expiry)[0])

    def legs(self, snapshot_id: int) -> list[LegRow]:
        return list(self._legs_by_id.get(snapshot_id, []))

    def atm_legs(self, snapshot_ids: Sequence[int]) -> dict[int, list[LegRow]]:
        out: dict[int, list[LegRow]] = {}
        for sid in snapshot_ids:
            legs = self._legs_by_id.get(sid, [])
            snap = self._snap_by_id.get(sid)
            if not legs or snap is None:
                out[sid] = []
                continue
            anchor = snap.atm_strike or snap.synthetic_f or snap.underlying_ltp
            k = min({l.strike for l in legs}, key=lambda s: abs(s - anchor))
            out[sid] = [l for l in legs if l.strike == k]
        return out

    def walls(self, snapshot_id: int) -> list[WallRow]:
        return list(self._walls_by_id.get(snapshot_id, []))

    # ---- generation ----------------------------------------------------
    @property
    def _snap_by_id(self) -> dict[int, SnapshotRow]:
        d: dict[int, SnapshotRow] = {}
        for snaps, _, _ in self._cache.values():
            for s in snaps:
                d[s.id] = s
        return d

    def _build(self, underlying: str, expiry: date):
        key = (underlying, expiry)
        if key in self._cache:
            return self._cache[key]
        spot0, step, n_side, base_iv, exps = DEMO_SERIES[underlying]
        rng = random.Random(f"{self.seed}-{underlying}-{expiry.isoformat()}")
        atm0 = round(spot0 / step) * step
        strikes = [atm0 + i * step for i in range(-n_side, n_side + 1)]
        far = exps.index(expiry) == 1
        expiry_at = datetime.combine(expiry, time(15, 30), tzinfo=IST)

        # Starting OI profile: CE walls above spot, PE walls below.
        ce_oi = {}
        pe_oi = {}
        for k in strikes:
            dist = (k - spot0) / step
            ce_oi[k] = max(1500.0, 90000.0 * math.exp(-((dist - 4) ** 2) / 30.0) + rng.uniform(0, 15000))
            pe_oi[k] = max(1500.0, 85000.0 * math.exp(-((dist + 4) ** 2) / 30.0) + rng.uniform(0, 15000))
            if k % (step * 10) == 0:  # round-number walls
                ce_oi[k] *= 1.6 if k > spot0 else 1.0
                pe_oi[k] *= 1.6 if k < spot0 else 1.0
            ce_oi[k] = float(int(ce_oi[k] / 75) * 75)
            pe_oi[k] = float(int(pe_oi[k] / 75) * 75)

        spot = spot0
        iv_level = base_iv + (0.6 if far else 0.0)
        n = self.minutes * 60 // self.step_seconds + 1
        snaps: list[SnapshotRow] = []
        glitch_at = n - 18  # deliberate recorder glitch for the QC panel
        for i in range(n):
            ts = self.start + timedelta(seconds=i * self.step_seconds)
            # A gentle trend in the second half so drift/buildup are visible.
            drift = 0.00004 if i > n // 2 else -0.00002
            ret = rng.gauss(drift, 0.00035)
            spot *= 1 + ret
            iv_level = max(6.0, iv_level + rng.gauss(-0.002, 0.03))
            t_years = max((expiry_at - ts).total_seconds(), 60.0) / (365.0 * 86400.0)
            fwd = spot * math.exp(0.065 * t_years) + rng.gauss(0, 0.8)

            legs: list[ChainLeg] = []
            quotes: list[StrikeQuote] = []
            for k in strikes:
                m = math.log(k / fwd) / max(math.sqrt(t_years), 1e-3)
                iv = max(4.0, iv_level + 18.0 * m * m - 3.0 * m)
                row: dict[str, tuple] = {}
                for call in (True, False):
                    theo = black76(fwd, k, t_years, iv / 100.0, call)
                    half = max(0.05, theo * 0.004)
                    bid, ask = _tick(theo - half), _tick(theo + half)
                    if ask < bid:
                        ask = bid
                    ltp = _tick(theo + rng.gauss(0, half))
                    # Flow: writers lean against the move; buyers chase near ATM.
                    book = ce_oi if call else pe_oi
                    near = math.exp(-(((k - spot) / step) ** 2) / 18.0)
                    flow = rng.gauss(0.0007, 0.004) * book[k]  # OI tends to build intraday
                    if call:
                        flow += (-ret) * 40.0 * book[k] * near
                    else:
                        flow += ret * 40.0 * book[k] * near
                    book[k] = max(75.0, float(int((book[k] + flow) / 75) * 75))
                    if far and rng.random() < 0.02:
                        bid, ask = ask + 0.5, bid  # occasional crossed quote
                    leg_iv = None if (k == strikes[0] or rng.random() < 0.01) else round(iv, 2)
                    row["CE" if call else "PE"] = (bid, ask)
                    legs.append(
                        ChainLeg(
                            strike=k,
                            option_type="CE" if call else "PE",
                            security_id=None,
                            last_price=ltp,
                            bid=bid,
                            ask=ask,
                            bid_qty=None,
                            ask_qty=None,
                            volume=None,
                            oi=int(book[k]),
                            previous_oi=None,
                            oi_change=None,
                            previous_close_price=None,
                            average_price=None,
                            iv=leg_iv,
                            delta=None,
                            gamma=None,
                            theta=None,
                            vega=None,
                        )
                    )
                quotes.append(StrikeQuote(k, *row["CE"], *row["PE"]))

            spot_ltp = round(spot, 2)
            fres = compute_synthetic_forward(quotes, spot=spot_ltp)
            synthetic_f = fres.synthetic_f
            if i == glitch_at:
                spot_ltp = round(spot_ltp - 3.5 * step, 2)  # stale/mis-tick spot
            basis = (synthetic_f - spot_ltp) if synthetic_f is not None else None
            facts = compute_chain_facts(legs, top_n=3)
            mp = compute_max_pain(
                [OptionOiRow(k, ce_oi[k], pe_oi[k]) for k in strikes], multiplier=1.0
            )
            sid = self._next_id
            self._next_id += 1
            snaps.append(
                SnapshotRow(
                    id=sid,
                    received_at=ts,
                    underlying_ltp=spot_ltp,
                    synthetic_f=synthetic_f,
                    atm_strike=fres.atm_strike,
                    basis=basis,
                    spot_stale=spot_may_be_stale(ts),
                    pcr_full=facts.pcr_full,
                    in_settlement_window=in_expiry_settlement_window(expiry, ts),
                    max_pain_strike=mp.max_pain_strike,
                    max_pain_tied=mp.max_pain_strike is None and len(mp.tied_strikes) > 1,
                )
            )
            self._legs_by_id[sid] = [
                LegRow(sid, l.strike, l.option_type, l.last_price, l.bid, l.ask, float(l.oi), l.iv)
                for l in legs
            ]
            self._walls_by_id[sid] = [
                WallRow(w.side, w.rank, w.strike, float(w.oi))
                for w in (*facts.top_call_walls, *facts.top_put_walls)
            ]
        self._cache[key] = (snaps, {}, {})
        return self._cache[key]
