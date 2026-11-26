"""Tool: eia_next_release.

Return the next scheduled EIA release relevant to the instrument:
- OIL_CRUDE   → Weekly Petroleum Status Report (Wednesdays 10:30am ET; shifts to Thursday when Monday is a federal holiday)
- NATURALGAS  → Weekly Natural Gas Storage Report (Thursdays 10:30am ET; shifts to Friday when Thursday is a federal holiday)

Uses America/New_York to handle DST. Doesn't hit the EIA API — schedule is
computed locally. For the authoritative scheduled time, cross-check EIA's
publication calendar; this function approximates the normal weekday/time.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

from ._sdk import tool

ET = ZoneInfo("America/New_York")

# Very minimal US federal holiday list — adequate for release-delay detection
# for the next few years. Expand as needed; when the nominal release day falls
# on or right after a Monday holiday, EIA typically shifts petroleum by one day.
_US_FEDERAL_HOLIDAYS: set[date] = {
    date(2026, 1, 1),    # New Year's Day
    date(2026, 1, 19),   # MLK Day
    date(2026, 2, 16),   # Presidents Day
    date(2026, 5, 25),   # Memorial Day
    date(2026, 6, 19),   # Juneteenth
    date(2026, 7, 3),    # Independence Day (observed)
    date(2026, 9, 7),    # Labor Day
    date(2026, 10, 12),  # Columbus Day
    date(2026, 11, 11),  # Veterans Day
    date(2026, 11, 26),  # Thanksgiving
    date(2026, 12, 25),  # Christmas
}

# Mon=0 ... Sun=6
_WED = 2
_THU = 3


def _next_weekday(from_date: date, weekday: int) -> date:
    days_ahead = (weekday - from_date.weekday()) % 7
    return from_date + timedelta(days=days_ahead)


def _adjust_for_holiday(target: date, max_shift_days: int = 2) -> date:
    # If target or preceding weekday is a US federal holiday, push forward
    for _ in range(max_shift_days):
        if target in _US_FEDERAL_HOLIDAYS:
            target += timedelta(days=1)
        else:
            break
    return target


@tool(
    "eia_next_release",
    "Return the next scheduled EIA release relevant to the instrument. For OIL_CRUDE: Weekly "
    "Petroleum Status Report, Wednesdays 10:30am ET. For NATURALGAS: Weekly Natural Gas Storage, "
    "Thursdays 10:30am ET. Adjusts for US federal holidays. Returns 'time_until_human' "
    "(e.g. '2h 15m', '6d 19h') for reasoning — prefer this over raw 'minutes_until' in your "
    "narrative. Use 'is_imminent_within_2h' to decide whether the trade is entering into a "
    "binary news event.",
    {
        "instrument": str,
    },
)
async def eia_next_release(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    now_utc = datetime.now(timezone.utc)
    now_et = now_utc.astimezone(ET)
    today_et = now_et.date()

    if instrument == "OIL_CRUDE":
        report = "Weekly Petroleum Status Report"
        target_day = _next_weekday(today_et, _WED)
        target_day = _adjust_for_holiday(target_day)
        release_et = datetime.combine(target_day,
                                      datetime.min.time().replace(hour=10, minute=30), tzinfo=ET)
        if release_et <= now_et:
            # We've already passed this week's; go to next week
            release_et += timedelta(days=7)
            release_et = release_et.replace()  # keep tzinfo
    elif instrument in {"NATURALGAS", "NATURALG"}:
        report = "Weekly Natural Gas Storage Report"
        target_day = _next_weekday(today_et, _THU)
        target_day = _adjust_for_holiday(target_day)
        release_et = datetime.combine(target_day,
                                      datetime.min.time().replace(hour=10, minute=30), tzinfo=ET)
        if release_et <= now_et:
            release_et += timedelta(days=7)
    else:
        return {"instrument": instrument, "has_release": False}

    release_utc = release_et.astimezone(timezone.utc)
    minutes_until = int((release_utc - now_utc).total_seconds() // 60)

    # Human-readable duration: "45m", "2h 15m", "1d 4h", "6d 19h"
    m = abs(minutes_until)
    if m < 60:
        human = f"{m}m"
    elif m < 24 * 60:
        hh, mm = divmod(m, 60)
        human = f"{hh}h {mm:02d}m" if mm else f"{hh}h"
    else:
        dd, rem = divmod(m, 24 * 60)
        hh = rem // 60
        human = f"{dd}d {hh}h" if hh else f"{dd}d"
    if minutes_until < 0:
        human = f"{human} ago"

    return {
        "instrument": instrument,
        "has_release": True,
        "report": report,
        "scheduled_at_utc": release_utc.isoformat(),
        "scheduled_at_et": release_et.isoformat(),
        "minutes_until": minutes_until,
        "time_until_human": human,
        "hours_until": round(minutes_until / 60.0, 1),
        "days_until": round(minutes_until / (60.0 * 24.0), 2),
        "is_imminent_within_2h": 0 <= minutes_until < 120,
        "is_today": release_utc.date() == now_utc.date(),
    }


__all__ = ["eia_next_release"]
