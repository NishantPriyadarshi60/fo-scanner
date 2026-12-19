from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from fo_scanner.personal.diary import DiaryError, day_recap, personal_report


def _book(path: Path, rows: list[tuple]) -> None:
    wb = Workbook()
    profile = wb.active
    profile.title = "profile"
    profile.append(["trader_name", "Tester"])
    days = wb.create_sheet("days")
    days.append(["date", "trade_count", "overall_pnl", "net_pnl", "charges", "brokerage"])
    for row in rows:
        days.append(row)
    wb.save(path)


def test_monthly_report_reads_excel_and_skips_database(tmp_path: Path):
    path = tmp_path / "trader_diary.xlsx"
    _book(
        path,
        [
            (date(2026, 12, 1), 2, -100, -120, 10, None),
            (date(2026, 12, 2), 1, 50, 40, 5, None),
            (date(2026, 12, 3), 1, 80, 70, 5, None),
            (date(2026, 12, 4), 1, 30, 20, 5, None),
            (date(2026, 12, 7), 1, 10, 5, 2, None),
        ],
    )
    report = personal_report(path, view="monthly", anchor="2026-12-17", today=date(2026, 12, 17))
    assert report["stored_in_database"] is False
    assert report["source"] == "local_excel"
    assert report["trader_name"] == "Tester"
    assert report["cursor"] == "2026-12-17"
    assert report["anchor"] == "2026-12-01"
    assert report["counts"]["trading_days"] == 13
    assert report["counts"]["traded_on"] == 5
    assert report["counts"]["in_profit_days"] == 4
    assert report["counts"]["winning_streak"] == 4
    assert report["counts"]["current_streak"] == 4
    assert report["summary"]["net_pnl"] == 15
    assert report["summary"]["brokerage"] == 28  # overall 70 - net 15 - charges 27
    assert report["highlights"]["best_in_period"]["date"] == "2026-12-03"
    assert report["calendar"][0]["blank"] is True  # 1 Dec 2026 is Tuesday
    assert report["calendar"][1]["day"] == 1 and report["calendar"][1]["tone"] == "neg"


def test_missing_workbook_is_empty_not_an_error(tmp_path: Path):
    report = personal_report(tmp_path / "missing.xlsx", today=date(2026, 12, 17))
    assert report["missing"] is True
    assert report["has_data"] is False
    assert report["stored_in_database"] is False


def test_day_recap_reads_intraday_sheet(tmp_path: Path):
    from datetime import time

    path = tmp_path / "trader_diary.xlsx"
    wb = Workbook()
    days = wb.active
    days.title = "days"
    days.append(["date", "trade_count", "overall_pnl", "net_pnl", "charges"])
    stats = wb.create_sheet("day_stats")
    stats.append(["date", "day_pnl", "win_rate_pct", "best_time", "best_pnl", "least_time", "least_pnl"])
    stats.append([date(2026, 12, 17), -5467, 17.78, time(9, 34), 7119, time(9, 48), -12878])
    intra = wb.create_sheet("intraday")
    intra.append(["date", "time", "cumulative_pnl"])
    intra.append([date(2026, 12, 17), time(9, 34), 7119])
    intra.append([date(2026, 12, 17), time(9, 48), -12878])
    wb.save(path)
    recap = day_recap(path, day="2026-12-17")
    assert recap["stored_in_database"] is False
    assert recap["day_pnl"] == -5467
    assert recap["win_rate_pct"] == 17.78
    assert recap["best"]["label"] == "9:34 AM"
    assert recap["least"]["pnl"] == -12878
    assert [p["cumulative_pnl"] for p in recap["points"]] == [7119, -12878]
    report = personal_report(path, view="monthly", anchor="2026-12-17", today=date(2026, 12, 17))
    marked = [cell for cell in report["calendar"] if cell.get("date") == "2026-12-17"]
    assert marked and marked[0]["detail"] is True


def test_day_without_intraday_still_draws_the_session_line(tmp_path: Path):
    path = tmp_path / "trader_diary.xlsx"
    wb = Workbook()
    days = wb.active
    days.title = "days"
    days.append(["date", "trade_count", "overall_pnl", "net_pnl", "charges"])
    days.append([date(2026, 12, 16), 8, 5130, 4711.79, 258.21])
    wb.save(path)
    recap = day_recap(path, day="2026-12-16")
    assert recap["day_pnl"] == 4711.79
    assert recap["message"] is None
    assert recap["points"][0]["time"] == "09:15"
    assert recap["points"][0]["cumulative_pnl"] == 0
    assert recap["points"][-1]["time"] == "15:30"
    assert recap["points"][-1]["cumulative_pnl"] == 4711.79
    assert recap["best"] is None


def test_bad_view_is_rejected(tmp_path: Path):
    with pytest.raises(DiaryError):
        personal_report(tmp_path / "missing.xlsx", view="signals")
