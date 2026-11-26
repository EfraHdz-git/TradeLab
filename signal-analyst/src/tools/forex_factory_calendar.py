"""Tool: forex_factory_calendar.

Pulls this-week's events from Forex Factory's public XML feed. No API key
required. Filters by relevant currencies (USD, EUR, GBP, JPY, AUD, CAD, CNY),
impact level (Low/Medium/High), and a forward time window.

Feed timezone: Forex Factory's public feed publishes times in US Eastern
(America/New_York). We convert to UTC so `minutes_until` is accurate
regardless of the host's timezone.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

import httpx
from ._sdk import tool

log = logging.getLogger(__name__)

FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
FF_TZ = ZoneInfo("America/New_York")

# Map TradeLab instruments to the currencies whose events move them
INSTRUMENT_CURRENCIES: dict[str, list[str]] = {
    "NATURALGAS": ["USD"],
    "OIL_CRUDE":  ["USD"],
    "GOLD":       ["USD", "EUR"],
    "SILVER":     ["USD"],
    "COPPER":     ["USD", "CNY"],
    "US100":      ["USD"],
    "US500":      ["USD"],
    "EURUSD":     ["USD", "EUR"],
    "GBPUSD":     ["USD", "GBP"],
    "USDJPY":     ["USD", "JPY"],
    "AUDUSD":     ["USD", "AUD"],
}

IMPACT_RANK = {"Low": 0, "Medium": 1, "High": 2}

# Match "10:45pm", "1:00am", "3:30 pm", etc.
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*(am|pm|AM|PM)\s*$")


def _parse_event_datetime(date_str: str, time_str: str) -> datetime | None:
    """Parse FF date + time strings into a timezone-aware UTC datetime.

    date_str: "MM-DD-YYYY" (per the feed's CDATA content).
    time_str: "h:MM<am|pm>" — or the literal "All Day" / "Tentative" for day-long events.
    Returns None if time is not a clock time (e.g., 'All Day').
    """
    try:
        mm, dd, yyyy = date_str.split("-")
        m = _TIME_RE.match(time_str or "")
        if not m:
            return None
        hour = int(m.group(1))
        minute = int(m.group(2))
        ampm = m.group(3).lower()
        if ampm == "am":
            hour = 0 if hour == 12 else hour
        else:  # pm
            hour = hour if hour == 12 else hour + 12
        dt_local = datetime(int(yyyy), int(mm), int(dd), hour, minute, tzinfo=FF_TZ)
        return dt_local.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _parse_feed(xml_text: str, currencies: set[str], impact_threshold: int,
                window_hours: int, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Parse the raw XML, filter, and return structured events.

    `now` defaults to the current UTC time. Pass a fixed value in tests to make
    time-window filtering deterministic.
    """
    root = ET.fromstring(xml_text)
    now = now or datetime.now(timezone.utc)
    cutoff = now + timedelta(hours=window_hours)

    events: list[dict[str, Any]] = []
    for e in root.findall("event"):
        country = (e.findtext("country") or "").strip()
        if currencies and country not in currencies:
            continue
        impact = (e.findtext("impact") or "Low").capitalize()
        if IMPACT_RANK.get(impact, 0) < impact_threshold:
            continue
        starts_at = _parse_event_datetime(
            (e.findtext("date") or "").strip(),
            (e.findtext("time") or "").strip(),
        )
        # Include "all day" events if they fall on a date in the window
        if starts_at is None:
            continue
        if starts_at < now or starts_at > cutoff:
            continue

        events.append({
            "title":        (e.findtext("title") or "").strip(),
            "country":      country,
            "impact":       impact,
            "forecast":     (e.findtext("forecast") or "").strip() or None,
            "previous":     (e.findtext("previous") or "").strip() or None,
            "starts_at":    starts_at.isoformat(),
            "minutes_until": int((starts_at - now).total_seconds() // 60),
            "url":          (e.findtext("url") or "").strip() or None,
        })

    events.sort(key=lambda ev: ev["starts_at"])
    return events


@tool(
    "forex_factory_calendar",
    "Return upcoming economic calendar events for the given instrument, filtered to relevant "
    "currencies and impact levels. Use to detect binary news events (FOMC, CPI, NFP, ECB, NG "
    "storage, crude inventories) ahead of the trade. Instrument → currency mapping is automatic.",
    {
        "instrument": str,
        "window_hours": int,
        "min_impact": str,  # "Low" | "Medium" | "High"
    },
)
async def forex_factory_calendar(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    window_hours = int(args["window_hours"])
    min_impact = (args.get("min_impact") or "Medium").capitalize()
    currencies = set(INSTRUMENT_CURRENCIES.get(instrument, []))
    threshold = IMPACT_RANK.get(min_impact, 1)

    try:
        async with httpx.AsyncClient(timeout=10.0,
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; TradeLab-Analyst)"}) as c:
            r = await c.get(FF_URL)
            r.raise_for_status()
    except Exception as e:
        log.warning("forex_factory fetch failed: %s", e)
        return {"instrument": instrument, "error": f"fetch_failed: {e}", "events": []}

    try:
        events = _parse_feed(r.text, currencies, threshold, window_hours)
    except ET.ParseError as e:
        return {"instrument": instrument, "error": f"parse_failed: {e}", "events": []}

    return {
        "instrument": instrument,
        "currencies_filtered": sorted(currencies),
        "window_hours": window_hours,
        "min_impact": min_impact,
        "count": len(events),
        "events": events,
    }


__all__ = ["forex_factory_calendar"]
