"""NSE F&O session helpers (IST).

Post 7 Dec 2026: F&O session runs to 15:45; expiring index contracts stop at 15:30
and settle on 15:00–15:30 constituent VWAP (verify against NSE circulars).
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 45)
# Cash / index spot continuous session ends ~15:30; non-expiring F&O to 15:45 (post–7 Dec 2026).
CASH_SESSION_CLOSE = time(15, 30)
EXPIRY_CHAIN_CUTOFF = time(15, 30)
SETTLEMENT_WINDOW_START = time(15, 0)

# NSE F&O trading holidays 2026 (circular NSE/FAOP/71777, 12 Dec 2025).
# Re-verify annually; do not invent Muhurat as a full session.
NSE_FO_HOLIDAYS_2026: frozenset[date] = frozenset(
    {
        date(2026, 1, 26),  # Republic Day
        date(2026, 3, 3),  # Holi
        date(2026, 3, 26),  # Shri Ram Navami
        date(2026, 3, 31),  # Shri Mahavir Jayanti
        date(2026, 4, 3),  # Good Friday
        date(2026, 4, 14),  # Dr. Baba Saheb Ambedkar Jayanti
        date(2026, 5, 1),  # Maharashtra Day
        date(2026, 5, 28),  # Bakri Id
        date(2026, 6, 26),  # Muharram
        date(2026, 9, 14),  # Ganesh Chaturthi
        date(2026, 10, 2),  # Mahatma Gandhi Jayanti
        date(2026, 10, 20),  # Dussehra
        date(2026, 11, 10),  # Diwali-Balipratipada
        date(2026, 11, 24),  # Prakash Gurpurb Sri Guru Nanak Dev
        date(2026, 12, 25),  # Christmas
    }
)

NSE_FO_HOLIDAYS_BY_YEAR: dict[int, frozenset[date]] = {
    2026: NSE_FO_HOLIDAYS_2026,
}


def now_ist() -> datetime:
    return datetime.now(IST)


def is_weekday(now: datetime | None = None) -> bool:
    now = now or now_ist()
    return now.weekday() < 5


def is_nse_fo_holiday(d: date | None = None) -> bool:
    """True on declared NSE F&O trading holidays (not weekend-only calendar gaps)."""
    d = d or now_ist().date()
    holidays = NSE_FO_HOLIDAYS_BY_YEAR.get(d.year)
    if holidays is None:
        # Unknown year: fail closed for automated recording (manual override via settings).
        return False
    return d in holidays


def holiday_name(d: date | None = None) -> str | None:
    d = d or now_ist().date()
    if not is_nse_fo_holiday(d):
        return None
    # Names are informational only; gate uses the date set.
    names = {
        date(2026, 1, 26): "Republic Day",
        date(2026, 3, 3): "Holi",
        date(2026, 3, 26): "Shri Ram Navami",
        date(2026, 3, 31): "Shri Mahavir Jayanti",
        date(2026, 4, 3): "Good Friday",
        date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
        date(2026, 5, 1): "Maharashtra Day",
        date(2026, 5, 28): "Bakri Id",
        date(2026, 6, 26): "Muharram",
        date(2026, 9, 14): "Ganesh Chaturthi",
        date(2026, 10, 2): "Mahatma Gandhi Jayanti",
        date(2026, 10, 20): "Dussehra",
        date(2026, 11, 10): "Diwali-Balipratipada",
        date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
        date(2026, 12, 25): "Christmas",
    }
    return names.get(d, "NSE F&O holiday")


def market_session_open(now: datetime | None = None) -> bool:
    """True during regular F&O hours Mon–Fri 09:15–15:45 IST, excluding holidays."""
    now = now or now_ist()
    if not is_weekday(now):
        return False
    if is_nse_fo_holiday(now.date()):
        return False
    t = now.time()
    return SESSION_OPEN <= t <= SESSION_CLOSE


def expiry_chain_tradable(expiry: date, now: datetime | None = None) -> bool:
    """Skip expiring index chain after 15:30 IST on its expiry day."""
    now = now or now_ist()
    if expiry != now.date():
        return True
    return now.time() <= EXPIRY_CHAIN_CUTOFF


def in_expiry_settlement_window(expiry: date, now: datetime | None = None) -> bool:
    """Flag 15:00–15:30 on expiry day as a separate regime for research samples."""
    now = now or now_ist()
    if expiry != now.date() or not is_weekday(now) or is_nse_fo_holiday(now.date()):
        return False
    t = now.time()
    return SETTLEMENT_WINDOW_START <= t <= EXPIRY_CHAIN_CUTOFF


def spot_may_be_stale(now: datetime | None = None) -> bool:
    """True in 15:30–15:45 IST weekdays when options may still trade but spot is not continuous.

    Prefer synthetic forward for ATM / moneyness / residual spot-effect in this window.
    """
    now = now or now_ist()
    if not is_weekday(now) or is_nse_fo_holiday(now.date()):
        return False
    t = now.time()
    return CASH_SESSION_CLOSE < t <= SESSION_CLOSE
