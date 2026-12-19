"""GoCharting calibration helpers: export our 1-minute orderflow bars and compare.

compare_with_gocharting_csv parses a GoCharting export flexibly (common column
names for timestamp / OHLC / volume / delta / CVD / POC), aligns on IST minute
timestamps and reports correlation, sign agreement and the largest divergences.
"""

from __future__ import annotations

import csv
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from fo_scanner.market_calendar import IST, as_ist

EXPORT_COLUMNS = [
    "bar_ts_ist", "open", "high", "low", "close", "volume", "buy_vol", "sell_vol",
    "bar_delta", "session_cvd", "poc", "vah", "val", "oi_close", "oi_delta",
]

_ALIASES: dict[str, tuple[str, ...]] = {
    "ts": ("bar_ts_ist", "timestamp", "datetime", "date_time", "time", "date", "bar_ts", "start",
           "start_time", "ts", "candle_time", "bartime"),
    "date": ("date", "trading_date", "day"),
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c", "ltp"),
    "volume": ("volume", "vol", "v", "total_volume"),
    "delta": ("bar_delta", "delta", "volume_delta", "vol_delta", "delta_volume", "cvd_delta",
              "net_delta", "orderflow_delta"),
    "cvd": ("session_cvd", "cvd", "cumulative_delta", "cum_delta", "cumulative_volume_delta",
            "cvd_close"),
    "poc": ("poc", "vpoc", "volume_poc", "point_of_control"),
    "buy": ("buy_vol", "buy_volume", "ask_volume", "buy"),
    "sell": ("sell_vol", "sell_volume", "bid_volume", "sell"),
}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _num(value: Any) -> float | None:
    if value is None:
        return None
    s = str(value).strip().replace(",", "")
    if s == "" or s.lower() in ("nan", "null", "none", "-"):
        return None
    mult = 1.0
    if s[-1:].upper() in ("K", "M"):
        mult = 1_000.0 if s[-1:].upper() == "K" else 1_000_000.0
        s = s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return None


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return ("%.2f" % value) if math.isfinite(value) else ""
    return str(value)


def _bar_ts_ist(bar: Any) -> datetime | None:
    v = _get(bar, "bar_ts", None) or _get(bar, "bar_ts_ist", None)
    if v is None:
        return None
    if isinstance(v, datetime):
        dt = v
    else:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return as_ist(dt)


def export_orderflow_bars_csv(bars: Iterable[Any], out_path: str | Path) -> Path:
    """Write 1-minute bars to CSV with the calibration columns (IST timestamps)."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for b in bars:
        ts = _bar_ts_ist(b)
        rows.append((ts, b))
    rows.sort(key=lambda x: (x[0] is None, x[0] or datetime.min.replace(tzinfo=IST)))
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(EXPORT_COLUMNS)
        for ts, b in rows:
            w.writerow([
                ts.strftime("%Y-%m-%d %H:%M:%S") if ts else "",
                *[_fmt(_get(b, c)) for c in EXPORT_COLUMNS[1:]],
            ])
    return out


def read_bars_csv(path: str | Path) -> list[dict[str, Any]]:
    """Read a CSV exported by export_orderflow_bars_csv back into bar dicts."""
    out: list[dict[str, Any]] = []
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            rec: dict[str, Any] = dict(row)
            ts = parse_timestamp(row.get("bar_ts_ist"))
            rec["bar_ts"] = ts
            for c in EXPORT_COLUMNS[1:]:
                rec[c] = _num(row.get(c))
            out.append(rec)
    return out


_TS_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
    "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
    "%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %I:%M %p", "%d-%m-%Y %I:%M:%S %p", "%d-%m-%Y %I:%M %p",
    "%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M %p",
)


def parse_timestamp(value: Any, *, date_hint: date | None = None) -> datetime | None:
    """Parse a timestamp into IST. Naive values are assumed to be IST."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_ist(value if value.tzinfo else value.replace(tzinfo=IST))
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10}(\.\d+)?", s) or re.fullmatch(r"\d{13}", s):
        epoch = float(s)
        if epoch > 1e11:
            epoch /= 1000.0
        return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(IST)
    iso = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return as_ist(dt)
    except ValueError:
        pass
    s2 = re.sub(r"\s+", " ", s.replace(",", " "))
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(s2, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    if date_hint is not None:
        for fmt in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"):
            try:
                t = datetime.strptime(s2, fmt).time()
                return datetime.combine(date_hint, t, tzinfo=IST)
            except ValueError:
                continue
    return None


def _minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def _pick_columns(headers: list[str]) -> dict[str, str | None]:
    normed = {_norm(h): h for h in headers}
    picked: dict[str, str | None] = {}
    for key, aliases in _ALIASES.items():
        found = None
        for a in aliases:
            if a in normed:
                found = normed[a]
                break
        if found is None:
            for a in aliases:
                for n, orig in normed.items():
                    if len(a) > 2 and (n.startswith(a + "_") or n.endswith("_" + a)):
                        found = orig
                        break
                if found:
                    break
        picked[key] = found
    # If timestamp column is date-only and a separate time column exists, keep both.
    if picked["ts"] is not None and _norm(picked["ts"]) == "date":
        for n, orig in normed.items():
            if n == "time":
                picked["ts"] = orig
                picked["date"] = normed["date"]
                break
    return picked


def read_gocharting_csv(path: str | Path, *, date_hint: date | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        headers = list(reader.fieldnames or [])
        cols = _pick_columns(headers)
        if cols["ts"] is None:
            raise ValueError("Could not find a timestamp column in %s (headers: %s)" % (path, headers))
        skipped = 0
        for raw in reader:
            d_hint = date_hint
            if cols["date"] and cols["date"] != cols["ts"] and raw.get(cols["date"]):
                d = parse_timestamp(str(raw.get(cols["date"])) + " 00:00")
                if d is not None:
                    d_hint = d.date()
            ts = parse_timestamp(raw.get(cols["ts"]), date_hint=d_hint)
            if ts is None:
                skipped += 1
                continue
            delta = _num(raw.get(cols["delta"])) if cols["delta"] else None
            if delta is None and cols["buy"] and cols["sell"]:
                b, sl = _num(raw.get(cols["buy"])), _num(raw.get(cols["sell"]))
                if b is not None and sl is not None:
                    delta = b - sl
            rows.append({
                "bar_ts": _minute(ts),
                "open": _num(raw.get(cols["open"])) if cols["open"] else None,
                "high": _num(raw.get(cols["high"])) if cols["high"] else None,
                "low": _num(raw.get(cols["low"])) if cols["low"] else None,
                "close": _num(raw.get(cols["close"])) if cols["close"] else None,
                "volume": _num(raw.get(cols["volume"])) if cols["volume"] else None,
                "delta": delta,
                "cvd": _num(raw.get(cols["cvd"])) if cols["cvd"] else None,
                "poc": _num(raw.get(cols["poc"])) if cols["poc"] else None,
            })
    rows.sort(key=lambda r: r["bar_ts"])
    # Derive CVD from delta when the export has no CVD column.
    if rows and all(r["cvd"] is None for r in rows) and any(r["delta"] is not None for r in rows):
        run = 0.0
        cur_day = None
        for r in rows:
            if r["bar_ts"].date() != cur_day:
                run = 0.0
                cur_day = r["bar_ts"].date()
            run += r["delta"] or 0.0
            r["cvd"] = run
        cols["cvd"] = "(derived from delta)"
    return rows, {"headers": headers, "columns": cols, "skipped_rows": skipped}


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return round(sxy / math.sqrt(sxx * syy), 4)


def _sign(x: float | None) -> int:
    if x is None or x == 0:
        return 0
    return 1 if x > 0 else -1


def compare_with_gocharting_csv(
    our_bars: Iterable[Any],
    gocharting_csv_path: str | Path,
    *,
    top_n: int = 5,
) -> dict[str, Any]:
    """Align our bars with a GoCharting export on IST minutes and compute calibration stats."""
    ours: dict[datetime, dict[str, Any]] = {}
    for b in our_bars:
        ts = _bar_ts_ist(b)
        if ts is None:
            continue
        ours[_minute(ts)] = {
            "bar_delta": _num(_get(b, "bar_delta")),
            "session_cvd": _num(_get(b, "session_cvd")),
            "close": _num(_get(b, "close")),
            "volume": _num(_get(b, "volume")),
            "poc": _num(_get(b, "poc")),
        }
    hint = next(iter(ours)).date() if ours else None
    gc_rows, meta = read_gocharting_csv(gocharting_csv_path, date_hint=hint)
    gc = {r["bar_ts"]: r for r in gc_rows}

    matched = sorted(set(ours) & set(gc))
    d_ours, d_gc, c_ours, c_gc = [], [], [], []
    sign_agree = 0
    sign_total = 0
    diffs: list[dict[str, Any]] = []
    close_diffs: list[float] = []
    for ts in matched:
        o, g = ours[ts], gc[ts]
        if o["bar_delta"] is not None and g["delta"] is not None:
            d_ours.append(o["bar_delta"])
            d_gc.append(g["delta"])
            sign_total += 1
            if _sign(o["bar_delta"]) == _sign(g["delta"]):
                sign_agree += 1
            diffs.append({
                "bar_ts_ist": ts.strftime("%Y-%m-%d %H:%M"),
                "our_delta": o["bar_delta"],
                "gocharting_delta": g["delta"],
                "abs_diff": abs(o["bar_delta"] - g["delta"]),
                "our_cvd": o["session_cvd"],
                "gocharting_cvd": g["cvd"],
            })
        if o["session_cvd"] is not None and g["cvd"] is not None:
            c_ours.append(o["session_cvd"])
            c_gc.append(g["cvd"])
        if o["close"] is not None and g["close"] is not None:
            close_diffs.append(abs(o["close"] - g["close"]))

    diffs.sort(key=lambda d: d["abs_diff"], reverse=True)
    return {
        "our_bars": len(ours),
        "gocharting_bars": len(gc),
        "matched_bars": len(matched),
        "delta_pairs": len(d_ours),
        "delta_pearson_r": pearson(d_ours, d_gc),
        "cvd_pairs": len(c_ours),
        "cvd_pearson_r": pearson(c_ours, c_gc),
        "delta_sign_agreement_pct": round(100.0 * sign_agree / sign_total, 1) if sign_total else None,
        "mean_abs_delta_error": round(sum(d["abs_diff"] for d in diffs) / len(diffs), 2) if diffs else None,
        "mean_abs_close_diff": round(sum(close_diffs) / len(close_diffs), 2) if close_diffs else None,
        "top_diverging_bars": diffs[:top_n],
        "gocharting_columns": meta["columns"],
        "gocharting_skipped_rows": meta["skipped_rows"],
        "unmatched_our_bars": len(set(ours) - set(gc)),
        "unmatched_gocharting_bars": len(set(gc) - set(ours)),
    }


def format_calibration_report(result: Mapping[str, Any]) -> str:
    lines = [
        "GoCharting calibration report",
        "  our bars: %s | gocharting bars: %s | matched: %s" % (
            result["our_bars"], result["gocharting_bars"], result["matched_bars"]),
        "  delta Pearson r: %s (%s pairs)" % (result["delta_pearson_r"], result["delta_pairs"]),
        "  CVD Pearson r:   %s (%s pairs)" % (result["cvd_pearson_r"], result["cvd_pairs"]),
        "  delta sign agreement: %s%%" % result["delta_sign_agreement_pct"],
        "  mean abs delta error: %s" % result["mean_abs_delta_error"],
        "  mean abs close diff:  %s" % result["mean_abs_close_diff"],
        "  detected GoCharting columns: %s" % {
            k: v for k, v in (result.get("gocharting_columns") or {}).items() if v
        },
        "  largest diverging bars:",
    ]
    for d in result["top_diverging_bars"]:
        lines.append(
            "    %s  ours=%s  gocharting=%s  |diff|=%s  cvd ours=%s gc=%s" % (
                d["bar_ts_ist"], d["our_delta"], d["gocharting_delta"], d["abs_diff"],
                d["our_cvd"], d["gocharting_cvd"])
        )
    if not result["top_diverging_bars"]:
        lines.append("    (none)")
    return "\n".join(lines)


def load_orderflow_bars_from_db(day: date, *, symbol_prefix: str = "NIFTY", settings: Any = None) -> list[dict[str, Any]]:
    """Read one IST day of orderflow_bars_1m (read-only transaction)."""
    from sqlalchemy import text

    from fo_scanner.config import get_settings
    from fo_scanner.db import connect

    settings = settings or get_settings()
    schema = getattr(settings, "db_schema", None) or "test"
    d0 = datetime.combine(day, time(0, 0), tzinfo=IST)
    with connect(settings) as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        try:
            rows = conn.execute(
                text(
                    "SELECT symbol, bar_ts, open, high, low, close, volume, buy_vol, sell_vol, bar_delta, "
                    "session_cvd, poc, vah, val, oi_close, oi_delta FROM " + schema + ".orderflow_bars_1m "
                    "WHERE symbol LIKE :p AND bar_ts >= :d0 AND bar_ts < :d1 ORDER BY bar_ts"
                ),
                {"p": symbol_prefix.upper() + "%", "d0": d0, "d1": d0 + timedelta(days=1)},
            ).all()
        finally:
            conn.rollback()
    keys = ["symbol", "bar_ts", "open", "high", "low", "close", "volume", "buy_vol", "sell_vol",
            "bar_delta", "session_cvd", "poc", "vah", "val", "oi_close", "oi_delta"]
    return [dict(zip(keys, r)) for r in rows]
