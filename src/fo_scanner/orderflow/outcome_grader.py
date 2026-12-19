"""Automatic outcome grading for persisted GEX + Orderflow trade indications.

Pure logic lives in grade_signal_against_bars and summarize_signal_outcomes;
grade_pending_signals is the Postgres runner used by scripts/grade_signals.py
and by the periodic grading inside scripts/run_orderflow.py.

Conventions
-----------
* Only same-day (IST) orderflow_bars_1m bars whose bar_ts is strictly after
  signal_ts are used. bar_ts is the minute start.
* Forward returns are direction-signed NIFTY points measured from entry_ref:
  + = favourable in the signal direction, - = adverse.
* Target / invalidation touches use bar high/low inside the 60-minute window.
  If both are touched within the same bar the result is conservatively LOSS.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping

from fo_scanner.market_calendar import IST, SESSION_CLOSE, as_ist

log = logging.getLogger(__name__)

WIN = "WIN"
LOSS = "LOSS"
FLAT = "FLAT"
PENDING = "PENDING"
EXPIRED_EOD = "EXPIRED_EOD"
FINAL_STATUSES = (WIN, LOSS, FLAT, EXPIRED_EOD)

WIN_LOSS_THRESHOLD_PTS = 10.0
HORIZON_MINUTES = 60


@dataclass(frozen=True)
class GradeResult:
    ret_15m: float | None
    ret_30m: float | None
    ret_60m: float | None
    outcome_status: str
    first_hit: str | None = None  # TARGET | INVALIDATION | BOTH_SAME_BAR | None
    first_hit_ts: datetime | None = None
    bars_used: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ret_15m": self.ret_15m,
            "ret_30m": self.ret_30m,
            "ret_60m": self.ret_60m,
            "outcome_status": self.outcome_status,
            "first_hit": self.first_hit,
            "first_hit_ts": self.first_hit_ts.isoformat() if self.first_hit_ts else None,
            "bars_used": self.bars_used,
        }


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def to_ist(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return as_ist(dt)


def _f(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 2)


def _session_end(day: date) -> datetime:
    return datetime.combine(day, SESSION_CLOSE, tzinfo=IST)


def grade_signal_against_bars(
    signal: Any,
    bars_1m: Iterable[Any],
    *,
    now: datetime | None = None,
) -> GradeResult:
    """Grade one signal against same-day 1-minute bars strictly after signal_ts."""
    sig_ts = to_ist(_get(signal, "signal_ts", None) or _get(signal, "ts", None))
    if sig_ts is None:
        raise ValueError("signal is missing signal_ts")
    direction = str(_get(signal, "direction", "") or "").strip().upper()
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT, got %r" % direction)
    sign = 1.0 if direction == "LONG" else -1.0
    entry = _f(_get(signal, "entry_ref"))
    target = _f(_get(signal, "target_level"))
    stop = _f(_get(signal, "invalidation_level"))
    now_ = as_ist(now) if now is not None else datetime.now(IST)

    day = sig_ts.date()
    horizon_end = sig_ts + timedelta(minutes=HORIZON_MINUTES)
    session_end = _session_end(day)
    session_over = now_ > session_end

    bars: list[tuple[datetime, float | None, float | None, float | None]] = []
    for b in bars_1m:
        ts = to_ist(_get(b, "bar_ts"))
        if ts is None or ts <= sig_ts or ts.date() != day:
            continue
        bars.append((ts, _f(_get(b, "high")), _f(_get(b, "low")), _f(_get(b, "close"))))
    bars.sort(key=lambda x: x[0])

    data_end: datetime | None = None
    if bars:
        data_end = bars[-1][0] + timedelta(minutes=1)
    if session_over:
        data_end = max(data_end, session_end) if data_end else session_end
    effective_now = now_ if not session_over else max(now_, session_end)

    def forward_return(minutes: int) -> float | None:
        mark = sig_ts + timedelta(minutes=minutes)
        if entry is None:
            return None
        candidates = [b for b in bars if b[0] < mark and b[3] is not None]
        if not candidates:
            return None
        complete = effective_now >= mark or any(b[0] >= mark for b in bars)
        if not complete and session_over and data_end is not None and data_end >= min(mark, session_end):
            complete = True
        if not complete:
            return None
        return _round(sign * (candidates[-1][3] - entry))

    ret_15 = forward_return(15)
    ret_30 = forward_return(30)
    ret_60 = forward_return(60)

    first_hit: str | None = None
    first_hit_ts: datetime | None = None
    used = 0
    for ts, hi, lo, _close in bars:
        if ts >= horizon_end:
            break
        used += 1
        if hi is None or lo is None:
            continue
        if direction == "LONG":
            t_hit = target is not None and hi >= target
            s_hit = stop is not None and lo <= stop
        else:
            t_hit = target is not None and lo <= target
            s_hit = stop is not None and hi >= stop
        if t_hit and s_hit:
            first_hit, first_hit_ts = "BOTH_SAME_BAR", ts
            break
        if t_hit:
            first_hit, first_hit_ts = "TARGET", ts
            break
        if s_hit:
            first_hit, first_hit_ts = "INVALIDATION", ts
            break

    elapsed_min = (min(now_, session_end) - sig_ts).total_seconds() / 60.0
    horizon_done = now_ >= horizon_end or any(b[0] + timedelta(minutes=1) >= horizon_end for b in bars)

    if first_hit == "TARGET":
        status = WIN
    elif first_hit in ("INVALIDATION", "BOTH_SAME_BAR"):
        status = LOSS
    elif ret_30 is not None and ret_30 >= WIN_LOSS_THRESHOLD_PTS:
        status = WIN
    elif ret_30 is not None and ret_30 <= -WIN_LOSS_THRESHOLD_PTS:
        status = LOSS
    elif session_over and elapsed_min < 30:
        status = EXPIRED_EOD
    elif horizon_done:
        status = FLAT
    elif session_over:
        status = FLAT if ret_30 is not None else EXPIRED_EOD
    else:
        status = PENDING

    return GradeResult(ret_15, ret_30, ret_60, status, first_hit, first_hit_ts, used)


def _empty_bucket() -> dict[str, Any]:
    return {"total": 0, "graded": 0, "wins": 0, "losses": 0, "flat": 0, "expired_eod": 0,
            "pending": 0, "_r30": []}


def _finish_bucket(b: dict[str, Any]) -> dict[str, Any]:
    decided = b["wins"] + b["losses"]
    r30 = b.pop("_r30")
    b["win_rate_pct"] = round(100.0 * b["wins"] / decided, 1) if decided else 0.0
    b["avg_ret_30m"] = round(sum(r30) / len(r30), 2) if r30 else 0.0
    return b


_KEY = {WIN: "wins", LOSS: "losses", FLAT: "flat", EXPIRED_EOD: "expired_eod"}


def summarize_signal_outcomes(signals: Iterable[Any]) -> dict[str, Any]:
    """Aggregate graded signals into a scorecard (zeros when there are no signals)."""
    rows = list(signals)
    counts = {WIN: 0, LOSS: 0, FLAT: 0, EXPIRED_EOD: 0, PENDING: 0}
    rets: dict[str, list[float]] = {"ret_15m": [], "ret_30m": [], "ret_60m": []}
    by_setup: dict[str, dict[str, Any]] = {}
    by_tier: dict[str, dict[str, Any]] = {}

    for s in rows:
        status = str(_get(s, "outcome_status") or PENDING).upper()
        if status not in counts:
            status = PENDING
        counts[status] += 1
        vals = {k: _f(_get(s, k)) for k in rets}
        if status != PENDING:
            for k, v in vals.items():
                if v is not None:
                    rets[k].append(v)
        for key, table in (
            (str(_get(s, "setup_type") or "UNKNOWN"), by_setup),
            (str(_get(s, "tier") or "UNKNOWN"), by_tier),
        ):
            b = table.setdefault(key, _empty_bucket())
            b["total"] += 1
            if status == PENDING:
                b["pending"] += 1
            else:
                b["graded"] += 1
                b[_KEY[status]] += 1
                if vals["ret_30m"] is not None:
                    b["_r30"].append(vals["ret_30m"])

    total = len(rows)
    decided = counts[WIN] + counts[LOSS]
    pos = sum(v for v in rets["ret_30m"] if v > 0)
    neg = sum(-v for v in rets["ret_30m"] if v < 0)
    profit_factor = round(pos / neg, 2) if neg > 0 else None

    def avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 2) if xs else 0.0

    return {
        "total_signals": total,
        "graded": total - counts[PENDING],
        "pending": counts[PENDING],
        "wins": counts[WIN],
        "losses": counts[LOSS],
        "flat": counts[FLAT],
        "expired_eod": counts[EXPIRED_EOD],
        "win_rate_pct": round(100.0 * counts[WIN] / decided, 1) if decided else 0.0,
        "avg_ret_15m": avg(rets["ret_15m"]),
        "avg_ret_30m": avg(rets["ret_30m"]),
        "avg_ret_60m": avg(rets["ret_60m"]),
        "profit_factor": profit_factor,
        "by_setup_type": {k: _finish_bucket(v) for k, v in sorted(by_setup.items())},
        "by_tier": {k: _finish_bucket(v) for k, v in sorted(by_tier.items())},
    }


def empty_scorecard() -> dict[str, Any]:
    return summarize_signal_outcomes([])


def _schema_of(settings: Any) -> str:
    return getattr(settings, "db_schema", None) or "test"


def grade_pending_signals(
    settings: Any = None,
    dry_run: bool = False,
    symbol_prefix: str = "NIFTY",
    *,
    day: date | None = None,
    now: datetime | None = None,
    regrade: bool = False,
) -> dict[str, Any]:
    """Grade ungraded / PENDING rows in orderflow_signals using same-day bars.

    Returns a summary dict. With dry_run=True nothing is written.
    """
    from sqlalchemy import text

    from fo_scanner.config import get_settings
    from fo_scanner.db import connect

    settings = settings or get_settings()
    schema = _schema_of(settings)
    now_ = now or datetime.now(IST)

    where = ["symbol LIKE :p"]
    params: dict[str, Any] = {"p": symbol_prefix.strip().upper() + "%"}
    if not regrade:
        where.append("(outcome_status IS NULL OR outcome_status = 'PENDING')")
    if day is not None:
        start = datetime.combine(day, time(0, 0), tzinfo=IST)
        where.append("signal_ts >= :d0 AND signal_ts < :d1")
        params["d0"] = start
        params["d1"] = start + timedelta(days=1)

    results: list[dict[str, Any]] = []
    with connect(settings) as conn:
        sig_rows = conn.execute(
            text(
                "SELECT signal_uid, symbol, signal_ts, direction, setup_type, tier, "
                "entry_ref, invalidation_level, target_level, outcome_status "
                "FROM " + schema + ".orderflow_signals WHERE " + " AND ".join(where) + " ORDER BY signal_ts"
            ),
            params,
        ).all()

        bars_cache: dict[tuple[str, date], list[dict[str, Any]]] = {}
        for r in sig_rows:
            sig_ts = to_ist(r[2])
            sig = {
                "signal_uid": r[0], "symbol": r[1], "signal_ts": sig_ts, "direction": r[3],
                "setup_type": r[4], "tier": r[5], "entry_ref": r[6],
                "invalidation_level": r[7], "target_level": r[8],
            }
            key = (r[1], sig_ts.date())
            if key not in bars_cache:
                d0 = datetime.combine(sig_ts.date(), time(0, 0), tzinfo=IST)
                bars_cache[key] = [
                    {"bar_ts": b[0], "high": b[1], "low": b[2], "close": b[3]}
                    for b in conn.execute(
                        text(
                            "SELECT bar_ts, high, low, close FROM " + schema + ".orderflow_bars_1m "
                            "WHERE symbol = :sym AND bar_ts >= :d0 AND bar_ts < :d1 ORDER BY bar_ts"
                        ),
                        {"sym": r[1], "d0": d0, "d1": d0 + timedelta(days=1)},
                    ).all()
                ]
            g = grade_signal_against_bars(sig, bars_cache[key], now=now_)
            results.append({
                "signal_uid": r[0], "symbol": r[1], "signal_ts": sig_ts.isoformat(),
                "direction": r[3], "setup_type": r[4], "tier": r[5], **g.to_dict(),
            })
            if not dry_run:
                conn.execute(
                    text(
                        "UPDATE " + schema + ".orderflow_signals SET ret_15m = :r15, ret_30m = :r30, "
                        "ret_60m = :r60, outcome_status = :st WHERE signal_uid = :uid"
                    ),
                    {"r15": g.ret_15m, "r30": g.ret_30m, "r60": g.ret_60m,
                     "st": g.outcome_status, "uid": r[0]},
                )
        if dry_run:
            conn.rollback()

    return {
        "dry_run": dry_run,
        "schema": schema,
        "examined": len(results),
        "updated": 0 if dry_run else len(results),
        "results": results,
        "scorecard": summarize_signal_outcomes(results),
    }


def load_signal_outcomes(
    settings: Any = None,
    *,
    symbol_prefix: str = "NIFTY",
    limit: int = 500,
    day: date | None = None,
) -> list[dict[str, Any]]:
    """Read recent signals with grading columns (read-only transaction)."""
    from sqlalchemy import text

    from fo_scanner.config import get_settings
    from fo_scanner.db import connect

    settings = settings or get_settings()
    schema = _schema_of(settings)
    params: dict[str, Any] = {"p": symbol_prefix.strip().upper() + "%", "lim": int(limit)}
    day_clause = ""
    if day is not None:
        start = datetime.combine(day, time(0, 0), tzinfo=IST)
        day_clause = "AND signal_ts >= :d0 AND signal_ts < :d1"
        params["d0"] = start
        params["d1"] = start + timedelta(days=1)
    with connect(settings) as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        try:
            rows = conn.execute(
                text(
                    "SELECT signal_uid, symbol, signal_ts, direction, setup_type, tier, "
                    "ret_15m, ret_30m, ret_60m, outcome_status FROM " + schema + ".orderflow_signals "
                    "WHERE symbol LIKE :p " + day_clause + " ORDER BY signal_ts DESC LIMIT :lim"
                ),
                params,
            ).all()
        finally:
            conn.rollback()
    return [
        {
            "signal_uid": r[0], "symbol": r[1],
            "signal_ts": to_ist(r[2]).isoformat() if r[2] is not None else None,
            "direction": r[3], "setup_type": r[4], "tier": r[5],
            "ret_15m": _f(r[6]), "ret_30m": _f(r[7]), "ret_60m": _f(r[8]),
            "outcome_status": r[9],
        }
        for r in rows
    ]
