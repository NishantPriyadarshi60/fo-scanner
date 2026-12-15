"""Synthetic expired-options history (rollingoption shape) for --demo runs and tests.

`signal` = 0 → null world (OI carries no information about future returns).
`signal` > 0 → near-ATM put-minus-call OI flow leads the next minutes' drift.
OI updates only every `oi_update_every` minutes (sticky, like minute OI often is).
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta
from typing import Sequence

from fo_scanner.ablation.calendar import approx_weekly_expiry, days_to_expiry
from fo_scanner.probes.common import session_minutes
from fo_scanner.providers.dhan_history import MinuteBar, RollingOptionBar, strike_label


def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(s, k, t, vol, call):
    if t <= 0 or vol <= 0:
        return max(0.0, s - k) if call else max(0.0, k - s)
    sd = vol * math.sqrt(t)
    d1 = (math.log(s / k) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    return s * _ncdf(d1) - k * _ncdf(d2) if call else k * _ncdf(-d2) - s * _ncdf(-d1)


def trading_days(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def demo_history(
    n_days: int = 30,
    *,
    start: date = date(2026, 10, 5),
    band: int = 5,
    step: float = 50.0,
    signal: float = 0.0,
    seed: int = 5,
    oi_update_every: int = 3,
    with_futures: bool = True,
    minutes_per_day: int | None = None,
) -> tuple[list[RollingOptionBar], list[MinuteBar], dict]:
    rng = random.Random(seed)
    spot = 25800.0
    fut_oi = 13_000_000.0
    oi: dict[tuple[float, str], float] = {}
    flow = 0.0
    obars: list[RollingOptionBar] = []
    fbars: list[MinuteBar] = []
    days = trading_days(start, n_days)
    for d in days:
        expiry = approx_weekly_expiry(d)
        mins = session_minutes(d)
        if minutes_per_day:
            mins = mins[:minutes_per_day]
        iv_base = 11.0 + rng.gauss(0, 0.6)
        for i, m in enumerate(mins):
            # latent positioning flow (AR(1)); OI books update on a sticky schedule
            flow = 0.9 * flow + rng.gauss(0, 1.0)
            drift = signal * flow * 0.6  # bps per minute
            spot *= math.exp((drift + rng.gauss(0, 4.0)) / 1e4)
            atm = round(spot / step) * step
            t = max(days_to_expiry(m, expiry), 0.02) / 365.0
            update = i % oi_update_every == 0
            for off in range(-band, band + 1):
                k = atm + off * step
                for side, call in (("CE", True), ("PE", False)):
                    key = (k, side)
                    if key not in oi:
                        oi[key] = 400_000.0 * math.exp(-abs(off) / 4) + rng.uniform(0, 1e5)
                    if update:
                        near = math.exp(-abs(off) / 3)
                        push = (flow if side == "PE" else -flow) * 6_000 * near
                        oi[key] = max(1_000.0, oi[key] + 1_500 + push + rng.gauss(0, 4_000))
                    mny = math.log(k / spot)
                    iv = iv_base + 40 * mny * mny - (8 * mny) + rng.gauss(0, 0.05)
                    px = bs_price(spot, k, t, iv / 100, call)
                    close = max(0.05, round(px + rng.gauss(0, 0.05 + px * 0.002), 2))
                    obars.append(RollingOptionBar(
                        ts=m, label=strike_label(off), option_type=side, strike=k, spot=round(spot, 2),
                        open=close, high=close, low=close, close=close,
                        volume=float(rng.randint(1_000, 200_000)), oi=float(int(oi[key] / 75) * 75), iv=round(iv, 2),
                    ))
            if with_futures:
                if update:
                    fut_oi += rng.gauss(0, 15_000)
                f = spot * (1 + 0.065 * t)
                fbars.append(MinuteBar(m, round(f, 2), round(f, 2), round(f, 2), round(f, 2),
                                       float(rng.randint(5_000, 80_000)), float(int(fut_oi / 75) * 75)))
    meta = {"source": "demo", "underlying": "NIFTY", "signal": signal, "seed": seed, "days": len(days),
            "band": band, "interval": 1, "expiry_flag": "WEEK", "expiry_code": 1}
    return obars, fbars, meta
