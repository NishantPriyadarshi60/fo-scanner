"""Trader diary read from a local Excel workbook.

The workbook stays on this computer. Nothing in this module opens a database
connection or writes these rows anywhere except back to the caller as JSON.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from openpyxl import load_workbook

from fo_scanner.config import ROOT
from fo_scanner.market_calendar import NSE_FO_HOLIDAYS_BY_YEAR, now_ist

RELATIVE_PATH = "data/personal/trader_diary.xlsx"
VIEWS = ("weekly", "monthly", "yearly")
_Q = Decimal("0.01")


class DiaryError(ValueError):
    """The request could not be read from the local workbook."""


def excel_path() -> Path:
    return ROOT / RELATIVE_PATH


def personal_report(
    path: Path | None = None,
    *,
    view: str | None = None,
    anchor: str | None = None,
    today: date | None = None,
) -> dict:
    """Build one diary view from the Excel file. Missing file is an empty report."""
    chosen = (view or "monthly").strip().lower()
    if chosen not in VIEWS:
        raise DiaryError("view must be weekly, monthly, or yearly")
    today = today or now_ist().date()
    start_anchor = _parse_anchor(anchor) if anchor else today
    book = path or excel_path()
    base = {
        "source": "local_excel",
        "stored_in_database": False,
        "path": RELATIVE_PATH,
        "view": chosen,
        "trader_name": None,
        "has_data": False,
        "missing": not book.is_file(),
    }
    if not book.is_file():
        base["message"] = (
            f"No diary workbook at {RELATIVE_PATH}. "
            "Add that Excel file on this computer. It is not stored in the database."
        )
        base["anchor"] = start_anchor.isoformat()
        base["cursor"] = start_anchor.isoformat()
        return base
    trader_name, rows, _ticks, stats = _read_workbook(book)
    start, end = _bounds(chosen, start_anchor)
    in_period = [row for row in rows if start <= row["date"] <= end]
    detail_dates = set(stats) | {tick["date"] for tick in _ticks}
    summary = _summary(in_period)
    best_period = _best(in_period)
    best_ever = _best(rows)
    win, current = _streaks(in_period)
    traded = len(in_period)
    in_profit = sum(1 for row in in_period if row["net_pnl"] > 0)
    label = _period_label(chosen, start, end)
    return {
        **base,
        "missing": False,
        "has_data": bool(rows),
        "trader_name": trader_name or "Trader",
        "anchor": start.isoformat(),
        "cursor": start_anchor.isoformat(),
        "period_label": label,
        "highlights": {
            "net_pnl": summary["net_pnl"],
            "best_in_period": best_period,
            "best_all_time": best_ever,
        },
        "counts": {
            "trading_days": _session_days(start, end, today),
            "traded_on": traded,
            "in_profit_days": in_profit,
            "winning_streak": win,
            "current_streak": current,
        },
        "summary": summary,
        "entries": _entries(chosen, in_period),
        "calendar": _calendar(
            chosen, start, end, {row["date"]: row for row in in_period}, detail_dates
        ),
        "message": None,
    }


def day_recap(path: Path | None = None, *, day: str | None = None) -> dict:
    """One day's trade recap from the Excel file. No database writes."""
    if not day:
        raise DiaryError("date is required")
    chosen = _parse_anchor(day)
    book = path or excel_path()
    base = {
        "source": "local_excel",
        "stored_in_database": False,
        "path": RELATIVE_PATH,
        "date": chosen.isoformat(),
        "label": _day_label(chosen),
        "has_detail": False,
    }
    if not book.is_file():
        base["missing"] = True
        base["message"] = f"No diary workbook at {RELATIVE_PATH}."
        return base
    _trader, rows, ticks, stats = _read_workbook(book)
    traced = [tick for tick in ticks if tick["date"] == chosen]
    traced.sort(key=lambda item: item["clock"])
    stat = stats.get(chosen, {})
    day_row = next((row for row in rows if row["date"] == chosen), None)
    day_pnl = stat.get("day_pnl")
    if day_pnl is None and traced:
        day_pnl = traced[-1]["cumulative_pnl"]
    if day_pnl is None and day_row is not None:
        day_pnl = day_row["net_pnl"]
    points = traced or (_close_curve(day_pnl) if day_pnl is not None else [])
    best = _extreme(stat, "best", traced, max)
    least = _extreme(stat, "least", traced, min)
    levels = [point["cumulative_pnl"] for point in points]
    base.update(
        {
            "missing": False,
            "has_detail": bool(points or stat or day_row),
            "day_pnl": day_pnl,
            "win_rate_pct": stat.get("win_rate_pct"),
            "max_pnl": best["pnl"] if best else (max(levels) if levels else None),
            "min_pnl": least["pnl"] if least else (min(levels) if levels else None),
            "best": best,
            "least": least,
            "points": [
                {
                    "time": tick["clock"].isoformat(timespec="minutes"),
                    "label": _clock(tick["clock"]),
                    "cumulative_pnl": tick["cumulative_pnl"],
                }
                for tick in points
            ],
            "message": None if points else "No trades recorded for this date.",
        }
    )
    return base


def _close_curve(net: float) -> list[dict]:
    """Session line from a flat open to the day's real net P&L. No invented bends."""
    start_m = 9 * 60 + 15
    end_m = 15 * 60 + 30
    span = end_m - start_m
    points = []
    minute = start_m
    while minute <= end_m:
        clock = time(minute // 60, minute % 60)
        points.append({"clock": clock, "cumulative_pnl": round(net * (minute - start_m) / span, 2)})
        minute += 15
    return points


def _extreme(stat: dict, key: str, points: list[dict], pick) -> dict | None:
    pnl = stat.get(f"{key}_pnl")
    clock = stat.get(f"{key}_time")
    if pnl is not None and clock is not None:
        return {"time": clock.isoformat(timespec="minutes"), "label": _clock(clock), "pnl": pnl}
    if not points:
        return None
    tick = pick(points, key=lambda item: item["cumulative_pnl"])
    return {
        "time": tick["clock"].isoformat(timespec="minutes"),
        "label": _clock(tick["clock"]),
        "pnl": tick["cumulative_pnl"],
    }


def _parse_anchor(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError as exc:
        raise DiaryError("anchor must be YYYY-MM-DD") from exc


def _bounds(view: str, anchor: date) -> tuple[date, date]:
    if view == "weekly":
        start = anchor - timedelta(days=anchor.weekday())
        return start, start + timedelta(days=6)
    if view == "yearly":
        return date(anchor.year, 1, 1), date(anchor.year, 12, 31)
    last = monthrange(anchor.year, anchor.month)[1]
    return date(anchor.year, anchor.month, 1), date(anchor.year, anchor.month, last)


def _period_label(view: str, start: date, end: date) -> str:
    if view == "yearly":
        return str(start.year)
    if view == "weekly":
        return f"{_day_label(start)} – {_day_label(end)}"
    return start.strftime("%B %Y")


def _day_label(d: date) -> str:
    return f"{d.day} {d.strftime('%b %Y')}"


def _session_days(start: date, end: date, today: date) -> int:
    """Weekday sessions in the period, through today when the period is still open."""
    last = min(end, today)
    if last < start:
        return 0
    count = 0
    day = start
    while day <= last:
        holidays = NSE_FO_HOLIDAYS_BY_YEAR.get(day.year)
        if day.weekday() < 5 and (holidays is None or day not in holidays):
            count += 1
        day += timedelta(days=1)
    return count


def _best(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    row = max(rows, key=lambda item: (item["overall_pnl"], item["date"]))
    return {"date": row["date"].isoformat(), "label": _day_label(row["date"]), "overall_pnl": row["overall_pnl"]}


def _streaks(rows: list[dict]) -> tuple[int, int]:
    best = run = 0
    for row in rows:
        if row["net_pnl"] > 0:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best, run


def _summary(rows: list[dict]) -> dict:
    overall = sum((row["overall"] for row in rows), Decimal("0"))
    net = sum((row["net"] for row in rows), Decimal("0"))
    charges = sum((row["charges_dec"] for row in rows), Decimal("0"))
    brokerage_parts = [row["brokerage_dec"] for row in rows]
    if brokerage_parts and all(part is not None for part in brokerage_parts):
        brokerage = sum(brokerage_parts, Decimal("0"))
    else:
        brokerage = overall - net - charges
    return {
        "overall_pnl": _q(overall),
        "net_pnl": _q(net),
        "total_trades": int(sum(row["trade_count"] for row in rows)),
        "charges": _q(charges),
        "brokerage": _q(brokerage),
    }


def _calendar(
    view: str,
    start: date,
    end: date,
    by_day: dict[date, dict],
    detail_dates: set[date] | None = None,
) -> list[dict]:
    detail_dates = detail_dates or set()
    if view == "yearly":
        cells = []
        for month in range(1, 13):
            month_rows = [row for row in by_day.values() if row["date"].month == month]
            net = _q(sum((row["net"] for row in month_rows), Decimal("0"))) if month_rows else None
            cells.append(
                {
                    "label": date(start.year, month, 1).strftime("%b"),
                    "tone": _tone(net),
                    "net_pnl": net,
                }
            )
        return cells
    cells = []
    if view == "monthly":
        cells.extend({"blank": True} for _ in range(start.weekday()))
    day = start
    while day <= end:
        row = by_day.get(day)
        cells.append(
            {
                "blank": False,
                "date": day.isoformat(),
                "day": day.day,
                "tone": _tone(row["net_pnl"] if row else None),
                "weekend": day.weekday() >= 5,
                "detail": day in detail_dates,
            }
        )
        day += timedelta(days=1)
    return cells


def _tone(net: float | None) -> str:
    if net is None:
        return "none"
    if net > 0:
        return "pos"
    if net < 0:
        return "neg"
    return "flat"


def _entries(view: str, rows: list[dict]) -> list[dict]:
    if view != "yearly":
        return [_public_row(row) for row in rows]
    buckets: dict[tuple[int, int], list[dict]] = {}
    for row in rows:
        buckets.setdefault((row["date"].year, row["date"].month), []).append(row)
    out = []
    for (year, month), group in sorted(buckets):
        summary = _summary(group)
        out.append(
            {
                "date": date(year, month, 1).isoformat(),
                "label": date(year, month, 1).strftime("%B %Y"),
                "trade_count": summary["total_trades"],
                "overall_pnl": summary["overall_pnl"],
                "net_pnl": summary["net_pnl"],
                "charges": summary["charges"],
            }
        )
    return out


def _public_row(row: dict) -> dict:
    return {
        "date": row["date"].isoformat(),
        "label": _day_label(row["date"]),
        "trade_count": row["trade_count"],
        "overall_pnl": row["overall_pnl"],
        "net_pnl": row["net_pnl"],
        "charges": row["charges"],
    }


def _clock(value: time) -> str:
    hour = value.hour % 12 or 12
    suffix = "AM" if value.hour < 12 else "PM"
    return f"{hour}:{value.minute:02d} {suffix}"


def _read_workbook(path: Path) -> tuple[str | None, list[dict], list[dict], dict[date, dict]]:
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise DiaryError(
            "Could not open the diary workbook. Close it in Excel if it is open, then refresh."
        ) from exc
    try:
        trader = _trader_name(wb)
        if "days" not in wb.sheetnames:
            raise DiaryError("The workbook needs a sheet named days.")
        ws = wb["days"]
        rows_iter = ws.iter_rows(values_only=True)
        try:
            header = next(rows_iter)
        except StopIteration as exc:
            raise DiaryError("The days sheet is empty.") from exc
        cols = {_norm(name): idx for idx, name in enumerate(header) if name is not None}
        required = ("date", "trade_count", "overall_pnl", "net_pnl", "charges")
        missing = [name for name in required if name not in cols]
        if missing:
            raise DiaryError("days sheet is missing columns: " + ", ".join(missing))
        parsed: list[dict] = []
        for raw in rows_iter:
            if raw is None or all(cell is None or str(cell).strip() == "" for cell in raw):
                continue
            day = _as_date(raw[cols["date"]])
            if day is None:
                continue
            brokerage = _as_decimal(raw[cols["brokerage"]]) if "brokerage" in cols else None
            overall = _as_decimal(raw[cols["overall_pnl"]]) or Decimal("0")
            net = _as_decimal(raw[cols["net_pnl"]]) or Decimal("0")
            charges = _as_decimal(raw[cols["charges"]]) or Decimal("0")
            parsed.append(
                {
                    "date": day,
                    "trade_count": int(_as_decimal(raw[cols["trade_count"]]) or 0),
                    "overall": overall,
                    "net": net,
                    "charges_dec": charges,
                    "brokerage_dec": brokerage,
                    "overall_pnl": _q(overall),
                    "net_pnl": _q(net),
                    "charges": _q(charges),
                }
            )
        parsed.sort(key=lambda item: item["date"])
        return trader, parsed, _read_intraday(wb), _read_day_stats(wb)
    finally:
        wb.close()


def _sheet_rows(wb, name: str):
    if name not in wb.sheetnames:
        return [], {}
    ws = wb[name]
    iterator = ws.iter_rows(values_only=True)
    try:
        header = next(iterator)
    except StopIteration:
        return [], {}
    cols = {_norm(cell): idx for idx, cell in enumerate(header) if cell is not None}
    return list(iterator), cols


def _read_intraday(wb) -> list[dict]:
    raw_rows, cols = _sheet_rows(wb, "intraday")
    if "date" not in cols or "time" not in cols or "cumulative_pnl" not in cols:
        return []
    parsed = []
    for raw in raw_rows:
        if raw is None or all(cell is None or str(cell).strip() == "" for cell in raw):
            continue
        day = _as_date(raw[cols["date"]])
        clock = _as_time(raw[cols["time"]])
        pnl = _as_decimal(raw[cols["cumulative_pnl"]])
        if day is None or clock is None or pnl is None:
            continue
        parsed.append({"date": day, "clock": clock, "cumulative_pnl": _q(pnl)})
    return parsed


def _read_day_stats(wb) -> dict[date, dict]:
    raw_rows, cols = _sheet_rows(wb, "day_stats")
    if "date" not in cols:
        return {}
    stats: dict[date, dict] = {}
    for raw in raw_rows:
        if raw is None or all(cell is None or str(cell).strip() == "" for cell in raw):
            continue
        day = _as_date(raw[cols["date"]])
        if day is None:
            continue
        stats[day] = {
            "day_pnl": _money(raw, cols, "day_pnl"),
            "win_rate_pct": _money(raw, cols, "win_rate_pct"),
            "best_time": _as_time(raw[cols["best_time"]]) if "best_time" in cols else None,
            "best_pnl": _money(raw, cols, "best_pnl"),
            "least_time": _as_time(raw[cols["least_time"]]) if "least_time" in cols else None,
            "least_pnl": _money(raw, cols, "least_pnl"),
        }
    return stats


def _money(raw, cols: dict[str, int], name: str) -> float | None:
    if name not in cols:
        return None
    value = _as_decimal(raw[cols[name]])
    return None if value is None else _q(value)


def _trader_name(wb) -> str | None:
    if "profile" not in wb.sheetnames:
        return None
    ws = wb["profile"]
    for row in ws.iter_rows(values_only=True):
        if not row or row[0] is None:
            continue
        if _norm(row[0]) == "trader_name" and len(row) > 1 and row[1] not in (None, ""):
            return str(row[1]).strip()
    return None


def _norm(value: object) -> str:
    return str(value).strip().lower().replace(" ", "_")


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _as_time(value: object) -> time | None:
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, str) and value.strip():
        raw = value.strip().upper().replace(".", "")
        for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M%p"):
            try:
                return datetime.strptime(raw, fmt).time()
            except ValueError:
                continue
    return None


def _as_decimal(value: object) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return Decimal(str(value).replace(",", "").replace("₹", "").strip())
    except Exception:
        return None


def _q(value: Decimal) -> float:
    return float(value.quantize(_Q, rounding=ROUND_HALF_UP))
