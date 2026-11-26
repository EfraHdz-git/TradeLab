"""Tool: get_market_session.

Instrument-aware session state. Helps the agent avoid entering on thin liquidity
(session end, Friday close, daily settlement breaks).

TradeLab's 11 CFD instruments collapse into two patterns on Capital.com:

  FX / metals / indices: 24/5 from Sun ≈22:00 UTC → Fri ≈21:00 UTC (DST) /
                                       Sun ≈23:00 UTC → Fri ≈22:00 UTC (non-DST)
  Energy (NG, OIL):      Same weekly schedule plus a 1-hour daily maintenance
                         break at 21:00-22:00 UTC Mon-Thu (DST) or
                         22:00-23:00 UTC Mon-Thu (non-DST).

NYMEX energy futures drive both: session runs Sun 18:00 ET → Fri 17:00 ET with a
60-minute break each day 17:00-18:00 ET. That's 22:00-21:00 UTC during DST
(UTC-4 ET) and 23:00-22:00 UTC during non-DST (UTC-5 ET).

**DST boundary alert:** Currently configured for DST (mid-March → early-November).
At the 2026-11-02 DST→EST flip, shift all boundary hours by +1.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any

from ._sdk import tool


ENERGY = {"NATURALGAS", "OIL_CRUDE"}

# ─── DST session constants (edit at each DST flip) ───────────────────────────
# DST (second Sunday March → first Sunday November): NYMEX close 21:00 UTC
# Non-DST: shift +1 → 22:00 UTC.
FRIDAY_CLOSE_HOUR = 21
SUNDAY_OPEN_HOUR = 22   # markets reopen Sunday evening at 22:00 UTC (DST)
ENERGY_BREAK_START_HOUR = 21  # daily maintenance break 21:00-22:00 UTC (DST)
ENERGY_BREAK_END_HOUR = 22

# ─── NYMEX holidays (MUST be updated each calendar year) ─────────────────────
# Full-close days: energy futures market closed all day (no trading at all).
# Times given are UTC dates (not ET). Update for 2027 in December.
NYMEX_FULL_CLOSE_DAYS: dict[date, str] = {
    date(2026, 1, 1):   "New Year's Day",
    date(2026, 4, 3):   "Good Friday",
    date(2026, 5, 25):  "Memorial Day",
    date(2026, 7, 3):   "Independence Day (observed, Jul 4 falls on Saturday)",
    date(2026, 9, 7):   "Labor Day",
    date(2026, 11, 26): "Thanksgiving",
    date(2026, 12, 25): "Christmas",
}

# Early-close days: NYMEX closes at 13:00 ET, which is 17:00 UTC during DST or
# 18:00 UTC during non-DST (standard time). Value is the UTC hour of early close.
# DST ends first Sun Nov → after 2026-11-02, UTC hour is 18.
NYMEX_EARLY_CLOSE_DAYS: dict[date, int] = {
    # 2026 remaining entries — both after DST ends, so 18 UTC
    date(2026, 11, 27): 18,  # Day after Thanksgiving
    date(2026, 12, 24): 18,  # Christmas Eve
}


# ─── Pure helpers ────────────────────────────────────────────────────────────

def _weekend_close(dt: datetime) -> bool:
    """True when markets are closed for the weekend.
    Closed window (DST): Fri 21:00 UTC → Sun 22:00 UTC.
    Saturday = fully closed for everyone.
    """
    wd = dt.weekday()  # Mon=0 … Sun=6
    if wd == 5:  # Saturday
        return True
    if wd == 4 and dt.time() >= time(FRIDAY_CLOSE_HOUR, 0):  # Friday 21:00+ UTC
        return True
    if wd == 6 and dt.time() < time(SUNDAY_OPEN_HOUR, 0):    # Sunday before 22:00 UTC
        return True
    return False


def _energy_daily_break(dt: datetime) -> bool:
    """NG/OIL daily maintenance break 21:00-22:00 UTC (DST) Mon-Thu."""
    wd = dt.weekday()
    if wd in (5, 6):  # weekend handled separately
        return False
    return time(ENERGY_BREAK_START_HOUR, 0) <= dt.time() < time(ENERGY_BREAK_END_HOUR, 0)


def _session_phase(dt: datetime) -> str:
    """Session phase based on UTC time. Liquidity peaks during London/NY overlap."""
    t = dt.time()
    if time(0, 0) <= t < time(7, 0):
        return "asian"
    if time(7, 0) <= t < time(12, 0):
        return "london"
    if time(12, 0) <= t < time(16, 0):
        return "london_ny_overlap"
    if time(16, 0) <= t < time(21, 0):
        return "ny"
    return "after_hours"


def _minutes_to_next_close(instrument: str, now: datetime) -> int:
    """Minutes from `now` until the next time this instrument's market closes.
    Returns 0 if currently closed."""
    if now.date() in NYMEX_FULL_CLOSE_DAYS:
        return 0
    if _weekend_close(now):
        return 0
    # Early-close days: next close is the early-close hour
    early_hour = NYMEX_EARLY_CLOSE_DAYS.get(now.date())
    if early_hour is not None:
        if now.hour >= early_hour:
            return 0
        close_dt = now.replace(hour=early_hour, minute=0, second=0, microsecond=0)
        return max(0, int((close_dt - now).total_seconds() / 60.0))
    wd = now.weekday()
    # Friday: close at FRIDAY_CLOSE_HOUR UTC
    if wd == 4:
        close_dt = now.replace(hour=FRIDAY_CLOSE_HOUR, minute=0, second=0, microsecond=0)
        delta = (close_dt - now).total_seconds() / 60.0
        return max(0, int(delta))
    # Mon-Thu: energy has a daily break at ENERGY_BREAK_START_HOUR
    if instrument in ENERGY:
        if _energy_daily_break(now):
            return 0
        close_dt = now.replace(hour=ENERGY_BREAK_START_HOUR, minute=0, second=0, microsecond=0)
        if now >= close_dt:
            return 0  # already past today's break start
        delta = (close_dt - now).total_seconds() / 60.0
        return max(0, int(delta))
    # Non-energy Mon-Thu: no daily close, return time until Friday FRIDAY_CLOSE_HOUR UTC
    days_until_friday = (4 - wd) % 7
    close_dt = (now.replace(hour=FRIDAY_CLOSE_HOUR, minute=0, second=0, microsecond=0)
                .replace(day=now.day + days_until_friday))
    delta = (close_dt - now).total_seconds() / 60.0
    return max(0, int(delta))


def _is_holiday_full_close(now: datetime) -> tuple[bool, str | None]:
    """Return (True, holiday_name) if today is an NYMEX full-close day."""
    name = NYMEX_FULL_CLOSE_DAYS.get(now.date())
    return (name is not None, name)


def _is_after_early_close(now: datetime) -> tuple[bool, int | None]:
    """Return (True, early_close_hour_utc) if today is an NYMEX early-close day
    AND we're at or past the early-close hour."""
    early_hour = NYMEX_EARLY_CLOSE_DAYS.get(now.date())
    if early_hour is not None and now.hour >= early_hour:
        return (True, early_hour)
    return (False, early_hour)


def _is_open(instrument: str, now: datetime) -> bool:
    # Full-close holidays trump everything
    if now.date() in NYMEX_FULL_CLOSE_DAYS:
        return False
    if _weekend_close(now):
        return False
    if instrument in ENERGY and _energy_daily_break(now):
        return False
    # Early-close days: market closed after the early-close hour
    after_early, _ = _is_after_early_close(now)
    if after_early:
        return False
    return True


# ─── Tool ────────────────────────────────────────────────────────────────────

@tool(
    "get_market_session",
    "Return session state for an instrument: is_open, session_phase (asian|london|london_ny_overlap|"
    "ny|after_hours), minutes_to_close (int), is_near_close (< 30 min), is_friday_afternoon "
    "(late Friday, pre-weekend thin liquidity). DST-aware (NYMEX session runs 22:00 UTC Sun → "
    "21:00 UTC Fri during DST, with daily break 21:00-22:00 UTC Mon-Thu).",
    {
        "instrument": str,
    },
)
async def get_market_session(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    now = datetime.now(timezone.utc)

    open_ = _is_open(instrument, now)
    phase = _session_phase(now) if open_ else "closed"
    mtc = _minutes_to_next_close(instrument, now) if open_ else 0
    is_near_close = open_ and mtc < 30
    is_friday_afternoon = (now.weekday() == 4 and now.time() >= time(18, 0))

    holiday_closed, holiday_name = _is_holiday_full_close(now)
    after_early, early_hour = _is_after_early_close(now)
    is_early_close_day = now.date() in NYMEX_EARLY_CLOSE_DAYS

    return {
        "instrument": instrument,
        "current_utc": now.isoformat(),
        "is_open": open_,
        "session_phase": phase,
        "minutes_to_close": mtc,
        "is_near_close": is_near_close,
        "is_friday_afternoon": is_friday_afternoon,
        "is_weekend": _weekend_close(now),
        "is_daily_break": (instrument in ENERGY) and _energy_daily_break(now),
        "is_holiday_full_close": holiday_closed,
        "holiday_name": holiday_name,
        "is_early_close_day": is_early_close_day,
        "early_close_hour_utc": early_hour,
        "is_after_early_close": after_early,
    }


__all__ = [
    "get_market_session",
    "NYMEX_FULL_CLOSE_DAYS", "NYMEX_EARLY_CLOSE_DAYS",
    "_weekend_close", "_energy_daily_break", "_session_phase",
    "_minutes_to_next_close", "_is_open",
    "_is_holiday_full_close", "_is_after_early_close",
]
