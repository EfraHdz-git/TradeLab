"""Offline tests for HTTP-tool parsers and schedule logic.

These tests do NOT hit the network. They exercise pure-function logic:
- Forex Factory XML parser (`_parse_feed` + `_parse_event_datetime`)
- EIA next-release weekday/holiday math
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

from src.tools.forex_factory_calendar import (
    _parse_event_datetime,
    _parse_feed,
)
from src.tools.eia_next_release import (
    _adjust_for_holiday,
    _next_weekday,
    _US_FEDERAL_HOLIDAYS,
    _WED, _THU,
)


ET = ZoneInfo("America/New_York")


# ─── Forex Factory ───────────────────────────────────────────────────────────

def test_ff_parse_time_pm() -> None:
    # 10:30am ET on 2026-04-23 -> 14:30 UTC on 2026-04-23 (during EDT)
    dt = _parse_event_datetime("04-23-2026", "10:30am")
    assert dt is not None
    assert dt.tzinfo is timezone.utc
    assert dt.hour == 14 and dt.minute == 30
    assert dt.date().isoformat() == "2026-04-23"


def test_ff_parse_time_midnight_and_noon() -> None:
    # Edge: 12:00am = 00:00 local, 12:00pm = 12:00 local
    midnight = _parse_event_datetime("04-23-2026", "12:00am")
    noon = _parse_event_datetime("04-23-2026", "12:00pm")
    assert midnight is not None and noon is not None
    # During EDT, midnight local = 04:00 UTC; noon local = 16:00 UTC
    assert midnight.hour == 4
    assert noon.hour == 16


def test_ff_parse_time_returns_none_for_all_day() -> None:
    assert _parse_event_datetime("04-23-2026", "All Day") is None
    assert _parse_event_datetime("04-23-2026", "Tentative") is None


def test_ff_parse_feed_filters_by_currency_impact_and_window() -> None:
    # Pin "now" to 08:00 ET / 12:00 UTC on 2026-04-23 so window math is deterministic.
    now_fixed = datetime(2026, 4, 23, 12, 0, 0, tzinfo=timezone.utc)

    xml = """<?xml version="1.0"?>
    <weeklyevents>
      <event>
        <title>CPI y/y</title>
        <country>USD</country>
        <date>04-23-2026</date>
        <time>8:30am</time>
        <impact>High</impact>
        <forecast>3.2%</forecast>
        <previous>3.0%</previous>
        <url>https://example.com/cpi</url>
      </event>
      <event>
        <title>Some EUR Low-Impact</title>
        <country>EUR</country>
        <date>04-23-2026</date>
        <time>10:00am</time>
        <impact>Low</impact>
        <forecast/>
        <previous/>
        <url/>
      </event>
      <event>
        <title>Unemployment Claims</title>
        <country>USD</country>
        <date>04-23-2026</date>
        <time>10:30am</time>
        <impact>Medium</impact>
        <forecast>211K</forecast>
        <previous>207K</previous>
        <url>https://example.com/ue</url>
      </event>
      <event>
        <title>Way in the future</title>
        <country>USD</country>
        <date>04-29-2026</date>
        <time>10:30am</time>
        <impact>High</impact>
        <forecast>-2.4M</forecast>
        <previous>-5.1M</previous>
        <url>https://example.com/far</url>
      </event>
    </weeklyevents>
    """

    events = _parse_feed(xml, currencies={"USD"}, impact_threshold=1,
                         window_hours=24, now=now_fixed)
    titles = [e["title"] for e in events]
    # CPI at 08:30 ET = 12:30 UTC — 30 min after now, within 24h window, USD, High impact — included
    assert "CPI y/y" in titles
    # Unemployment Claims at 10:30 ET = 14:30 UTC — 2.5h after now, within window, Medium — included
    assert "Unemployment Claims" in titles
    # 6 days out — excluded by window
    assert "Way in the future" not in titles
    # EUR currency — excluded by currency filter
    assert "Some EUR Low-Impact" not in titles


# ─── EIA schedule ────────────────────────────────────────────────────────────

def test_eia_next_weekday_wednesday() -> None:
    # 2026-04-22 is a Wednesday — next Wednesday from Monday 2026-04-20 is 2026-04-22
    assert _next_weekday(date(2026, 4, 20), _WED) == date(2026, 4, 22)
    # Next Thursday from a Friday (2026-04-24) should wrap to 2026-04-30
    assert _next_weekday(date(2026, 4, 24), _THU) == date(2026, 4, 30)


def test_eia_holiday_adjustment() -> None:
    # Christmas 2026 is Friday Dec 25 — a holiday
    assert date(2026, 12, 25) in _US_FEDERAL_HOLIDAYS
    # Adjusting a release that lands on Christmas should push it to the 26th
    assert _adjust_for_holiday(date(2026, 12, 25)) == date(2026, 12, 26)
    # A non-holiday date should be returned unchanged
    assert _adjust_for_holiday(date(2026, 12, 24)) == date(2026, 12, 24)
