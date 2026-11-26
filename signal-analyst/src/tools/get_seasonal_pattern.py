"""Tool: get_seasonal_pattern.

Returns historical seasonal statistics for an instrument: for each calendar
ISO week within a window around the current week, computes the average %
return, standard deviation, and hit rate (% of years that closed positive)
over the past 8 years (data from 2018 onward).

Used by the personal advisor to answer "Am I early/late?" — e.g. for NG, the
advisor can cite that historically week 18 has been bullish in 6 of 8 years
because injection demand softens before peak summer cooling load.

Implementation:
- Pulls HOUR-resolution candles from `historical_candles` (the only resolution
  kept fresh by the .NET backend; DAY/WEEK rows in that table are stale per
  the aggregator-fix work done last week).
- Aggregates to ISO-weekly bars in-process: each week's open = first hourly
  open, close = last hourly close.
- Groups by ISO week-of-year, computes return % per year per week, then
  average / std / hit-rate across years.
- 8 data points per week is borderline-noisy — the tool returns sample_size
  so callers can weigh confidence.
"""

from __future__ import annotations

import logging
import statistics
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall

log = logging.getLogger(__name__)

SUPPORTED_INSTRUMENTS = {"NATURALGAS", "OIL_CRUDE", "US100"}


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def _aggregate_to_weekly(rows: list[dict[str, Any]]) -> dict[tuple[int, int], dict[str, Any]]:
    """Bucket HOUR rows into ISO-weekly bars keyed by (iso_year, iso_week)."""
    weeks: dict[tuple[int, int], dict[str, Any]] = {}
    for r in rows:
        ts: datetime = r["timestamp"]
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        iso = ts.isocalendar()
        key = (iso[0], iso[1])
        o = _to_float(r["open_price"])
        h = _to_float(r["high_price"])
        lo = _to_float(r["low_price"])
        cl = _to_float(r["close_price"])
        if o is None or cl is None:
            continue
        b = weeks.get(key)
        if b is None:
            weeks[key] = {
                "iso_year": iso[0],
                "iso_week": iso[1],
                "open": o,
                "high": h,
                "low": lo,
                "close": cl,
                "first_ts": ts,
                "last_ts": ts,
            }
            continue
        if ts < b["first_ts"]:
            b["first_ts"] = ts
            b["open"] = o
        if ts > b["last_ts"]:
            b["last_ts"] = ts
            b["close"] = cl
        if h is not None and (b["high"] is None or h > b["high"]):
            b["high"] = h
        if lo is not None and (b["low"] is None or lo < b["low"]):
            b["low"] = lo
    return weeks


def _seasonality_label(instrument: str, iso_week: int) -> str | None:
    """Human-readable seasonal context for the calendar week. Hand-curated, not
    derived from data. Helps the agent narrate what's typically happening."""
    if instrument in ("NATURALGAS", "NATURALG"):
        if 1 <= iso_week <= 8:
            return "Peak winter heating demand (Jan–Feb)"
        if 9 <= iso_week <= 17:
            return "Late winter / shoulder transition (Mar–late Apr) — heating demand fading"
        if 18 <= iso_week <= 22:
            return "Spring shoulder season (early May–early Jun) — minimal load, injection-heavy"
        if 23 <= iso_week <= 35:
            return "Summer cooling season (Jun–Aug) — power burn dominates"
        if 36 <= iso_week <= 43:
            return "Fall shoulder (Sep–late Oct) — pre-winter injection finalization"
        if 44 <= iso_week <= 52:
            return "Pre-winter / early winter (Nov–Dec) — heating demand ramping"
    elif instrument == "OIL_CRUDE":
        if 1 <= iso_week <= 8:
            return "Winter season — refinery turnarounds begin late, demand from heating oil"
        if 9 <= iso_week <= 17:
            return "Spring refinery turnaround season — supply tightens periodically"
        if 18 <= iso_week <= 35:
            return "Summer driving season (May–Aug) — peak gasoline demand"
        if 36 <= iso_week <= 43:
            return "Fall transition — refinery maintenance, demand softens"
        if 44 <= iso_week <= 52:
            return "Year-end / winter blend transition"
    elif instrument == "US100":
        if 1 <= iso_week <= 4:
            return "January effect window — historically bullish bias"
        if 14 <= iso_week <= 18:
            return "Q1 earnings season"
        if 27 <= iso_week <= 31:
            return "Q2 earnings season — typically lower volatility"
        if 40 <= iso_week <= 44:
            return "Q3 earnings + late Sept seasonal weakness"
        if 47 <= iso_week <= 52:
            return "Year-end rally / Santa rally window"
    return None


@tool(
    "get_seasonal_pattern",
    "Return historical seasonal statistics for the calendar week range around now: per-week "
    "average % return, std deviation, hit rate (% of past years closed positive), and sample size. "
    "Uses 8 years of data (2018-present). Useful for 'am I early/late?' questions on multi-week to "
    "multi-month positioning. Available for NATURALGAS, OIL_CRUDE, US100. Default window: current "
    "ISO week ±2.",
    {
        "instrument": str,
        "weeks_window": int,
    },
)
async def get_seasonal_pattern(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    if instrument not in SUPPORTED_INSTRUMENTS:
        return {
            "instrument": instrument,
            "status": "not_supported",
            "supported_instruments": sorted(SUPPORTED_INSTRUMENTS),
        }

    weeks_window = max(0, min(int(args.get("weeks_window") or 2), 12))

    now = datetime.now(timezone.utc)
    current_iso = now.isocalendar()
    current_year, current_week = current_iso[0], current_iso[1]

    # Build the target list of ISO weeks (current_week ± weeks_window, wrapping 1..52)
    target_weeks: list[int] = []
    for delta in range(-weeks_window, weeks_window + 1):
        w = ((current_week - 1 + delta) % 52) + 1
        if w not in target_weeks:
            target_weeks.append(w)

    # Pull all HOUR rows for this instrument since 2018-01-01
    sql = """
        SELECT timestamp, open_price, high_price, low_price, close_price
        FROM historical_candles
        WHERE epic = ? AND resolution = 'HOUR' AND timestamp >= '2018-01-01'
        ORDER BY timestamp ASC
    """
    try:
        rows = fetchall(sql, (instrument,))
    except DbUnavailable as e:
        return {
            "instrument": instrument,
            "status": "unavailable",
            "status_detail": f"db_unavailable: {e}",
        }

    if not rows:
        return {
            "instrument": instrument,
            "status": "no_data",
            "note": "no HOUR-resolution data found for this instrument since 2018-01-01",
        }

    weekly_bars = _aggregate_to_weekly(rows)

    # Build per-(iso_week) list of (year, return_pct)
    by_week: dict[int, list[tuple[int, float]]] = {}
    for (yr, wk), bar in weekly_bars.items():
        if bar["open"] is None or bar["open"] == 0 or bar["close"] is None:
            continue
        ret_pct = (bar["close"] - bar["open"]) / bar["open"] * 100.0
        by_week.setdefault(wk, []).append((yr, ret_pct))

    # Compute stats per target week, excluding the in-progress current week
    # (avoids contaminating averages with a partial bar).
    results: list[dict[str, Any]] = []
    for wk in target_weeks:
        # Filter: keep only completed years (year != current_year for current_week
        # to avoid mixing partial data with historical complete weeks).
        observations = by_week.get(wk, [])
        if wk == current_week:
            observations = [(y, r) for y, r in observations if y < current_year]
        rets = [r for _y, r in observations]
        if not rets:
            results.append({
                "iso_week": wk,
                "is_current_week": (wk == current_week),
                "sample_size": 0,
                "avg_return_pct": None,
                "std_return_pct": None,
                "hit_rate": None,
            })
            continue
        avg = sum(rets) / len(rets)
        std = statistics.pstdev(rets) if len(rets) >= 2 else None
        hit_rate = sum(1 for r in rets if r > 0) / len(rets)
        results.append({
            "iso_week": wk,
            "is_current_week": (wk == current_week),
            "sample_size": len(rets),
            "avg_return_pct": round(avg, 3),
            "std_return_pct": round(std, 3) if std is not None else None,
            "hit_rate": round(hit_rate, 3),
            "year_returns": [(y, round(r, 2)) for y, r in sorted(observations, key=lambda x: -x[0])][:8],
        })

    # Find the strongest signals in the window for narrative summarization
    strong_bullish_weeks = [r for r in results if r["sample_size"] >= 5 and r["hit_rate"] is not None and r["hit_rate"] >= 0.7]
    strong_bearish_weeks = [r for r in results if r["sample_size"] >= 5 and r["hit_rate"] is not None and r["hit_rate"] <= 0.3]

    notes: list[str] = []
    if strong_bullish_weeks:
        notes.append(
            "Bullish-skewed weeks in window: "
            + ", ".join(
                f"week {r['iso_week']} ({r['hit_rate']*100:.0f}% positive, avg {r['avg_return_pct']:+.2f}%)"
                for r in strong_bullish_weeks
            )
        )
    if strong_bearish_weeks:
        notes.append(
            "Bearish-skewed weeks in window: "
            + ", ".join(
                f"week {r['iso_week']} ({r['hit_rate']*100:.0f}% positive, avg {r['avg_return_pct']:+.2f}%)"
                for r in strong_bearish_weeks
            )
        )
    if not strong_bullish_weeks and not strong_bearish_weeks:
        notes.append("No strongly-skewed weeks in the window (no week has hit rate ≥ 70% or ≤ 30%).")

    return {
        "instrument": instrument,
        "current_iso_week": current_week,
        "current_iso_year": current_year,
        "weeks_window": weeks_window,
        "data_years": "2018–present",
        "seasonal_context": _seasonality_label(instrument, current_week),
        "weeks": results,
        "summary_notes": notes,
    }


__all__ = ["get_seasonal_pattern"]
