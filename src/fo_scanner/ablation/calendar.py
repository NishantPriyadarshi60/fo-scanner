"""Expiry-day approximation + regime tags for Stage A history (rollingoption gives no expiry date)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fo_scanner.market_calendar import IST, holiday_calendar_known, is_nse_fo_holiday

# NSE moved NIFTY weekly expiry from Thursday to Tuesday effective 1 Sep 2025.
TUESDAY_EXPIRY_FROM = date(2025, 9, 1)
# Post–7 Dec 2026 settlement rules (docs/VALIDATED_VS_SPECULATIVE.md).
SETTLEMENT_RULES_FROM = date(2026, 12, 7)


def expiry_weekday(d: date) -> int:
    return 1 if d >= TUESDAY_EXPIRY_FROM else 3


def _trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    if holiday_calendar_known(d.year) and is_nse_fo_holiday(d):
        return False
    return True


def approx_weekly_expiry(d: date, overrides: set[date] | None = None) -> date:
    """Next weekly expiry on/after `d` by weekday rule (holiday → previous trading day).

    Approximate: exchange-declared shifts outside the known holiday list are missed.
    Pass `overrides` (known expiry dates) to take precedence.
    """
    if overrides:
        future = sorted(x for x in overrides if x >= d)
        if future:
            return future[0]
    wd = expiry_weekday(d)
    cand = d + timedelta(days=(wd - d.weekday()) % 7)
    exp = cand
    while not _trading_day(exp) and exp > d:
        exp -= timedelta(days=1)
    if exp < d or not _trading_day(exp):
        return approx_weekly_expiry(cand + timedelta(days=1), overrides)
    return exp


def days_to_expiry(ts: datetime, expiry: date) -> float:
    close = datetime.combine(expiry, time(15, 30), tzinfo=IST)
    return max((close - ts).total_seconds() / 86400.0, 0.0)


def in_settlement_window(ts: datetime, expiry: date) -> bool:
    return ts.date() == expiry and time(15, 0) <= ts.astimezone(IST).time() <= time(15, 30)


def regime_tags(d: date) -> dict[str, str]:
    return {
        "expiry_weekday": "tue_expiry" if d >= TUESDAY_EXPIRY_FROM else "thu_expiry",
        "settlement": "post_2026-12-07" if d >= SETTLEMENT_RULES_FROM else "pre_2026-12-07",
    }
