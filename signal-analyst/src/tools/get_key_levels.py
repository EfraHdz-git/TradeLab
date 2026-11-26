"""Tool: get_key_levels.

Returns the extremes that matter for regime-awareness: all-time high/low,
52-week high/low, year-to-date high/low, and the current price's distance
from each. Useful when the analyst needs to know whether a trade is being
placed into unexplored territory (ATH breakout = no overhead resistance,
but also maximum exhaustion risk) vs. into a long-tested range.

The detect_support_resistance tool only scans the last ~80 bars at the
requested resolution — it cannot see annual/multi-year highs/lows. This
tool closes that gap.

Implementation note: all resolutions are queried at once via MAX/MIN
aggregates, so this is a single round trip regardless of history length.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchone


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def _near(current: float, target: float, tol_pct: float) -> bool:
    if target == 0:
        return False
    return abs(current - target) / abs(target) <= tol_pct / 100.0


@tool(
    "get_key_levels",
    "Return regime-defining price levels for an instrument: all-time high/low, 52-week high/low, "
    "YTD high/low, plus the current price and its % distance from each. Use this when context "
    "matters — e.g. if the signal is a BUY in territory that looks locally extended, call this "
    "to see whether price is at ATH (unexplored territory / exhaustion-risky) vs. re-testing a "
    "multi-year range. Also returns the date each extreme occurred, so you can tell if an ATH "
    "is fresh (today / this week) vs. from years ago.",
    {
        "instrument": str,
    },
)
async def get_key_levels(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    now = datetime.now(timezone.utc)

    sql = """
        SELECT
            (SELECT TOP 1 close_price FROM historical_candles
             WHERE epic = @epic AND resolution = 'HOUR'
             ORDER BY timestamp DESC) AS current_price,
            MAX(high_price) AS ath,
            MIN(low_price)  AS atl,
            MIN(timestamp)  AS history_start,
            MAX(timestamp)  AS history_end
        FROM historical_candles
        WHERE epic = @epic
    """

    # MS SQL Server parameter binding via pyodbc uses positional ?
    # Swap named @epic for positional ?
    sql = sql.replace("@epic", "?")

    try:
        r = fetchone(sql, (instrument, instrument))
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}

    if r is None or r.get("current_price") is None:
        return {"error": "no_data", "instrument": instrument}

    current = _to_float(r["current_price"])
    ath = _to_float(r["ath"])
    atl = _to_float(r["atl"])

    # Now fetch the dates the ATH and ATL actually occurred — separate round trips
    # because we need timestamps, not just the aggregates
    try:
        ath_row = fetchone(
            "SELECT TOP 1 timestamp FROM historical_candles "
            "WHERE epic = ? AND high_price = (SELECT MAX(high_price) FROM historical_candles WHERE epic = ?) "
            "ORDER BY timestamp DESC",
            (instrument, instrument),
        )
        atl_row = fetchone(
            "SELECT TOP 1 timestamp FROM historical_candles "
            "WHERE epic = ? AND low_price = (SELECT MIN(low_price) FROM historical_candles WHERE epic = ?) "
            "ORDER BY timestamp DESC",
            (instrument, instrument),
        )
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}

    ath_date = ath_row["timestamp"].isoformat() if ath_row and ath_row.get("timestamp") else None
    atl_date = atl_row["timestamp"].isoformat() if atl_row and atl_row.get("timestamp") else None

    # 52-week window
    year_ago = now - timedelta(days=365)
    try:
        r_52w = fetchone(
            "SELECT MAX(high_price) AS hi, MIN(low_price) AS lo FROM historical_candles "
            "WHERE epic = ? AND timestamp >= ?",
            (instrument, year_ago),
        )
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}
    w52_high = _to_float(r_52w["hi"]) if r_52w else None
    w52_low = _to_float(r_52w["lo"]) if r_52w else None

    # YTD window
    ytd_start = datetime(now.year, 1, 1, tzinfo=timezone.utc)
    try:
        r_ytd = fetchone(
            "SELECT MAX(high_price) AS hi, MIN(low_price) AS lo FROM historical_candles "
            "WHERE epic = ? AND timestamp >= ?",
            (instrument, ytd_start),
        )
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}
    ytd_high = _to_float(r_ytd["hi"]) if r_ytd else None
    ytd_low = _to_float(r_ytd["lo"]) if r_ytd else None

    # Days since ATH / ATL
    days_since_ath = None
    if ath_row and ath_row.get("timestamp"):
        ts = ath_row["timestamp"]
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        days_since_ath = round((now - ts).total_seconds() / 86400.0, 1)
    days_since_atl = None
    if atl_row and atl_row.get("timestamp"):
        ts = atl_row["timestamp"]
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        days_since_atl = round((now - ts).total_seconds() / 86400.0, 1)

    def _pct_from(target: float | None) -> float | None:
        if target is None or target == 0:
            return None
        return round((current - target) / target * 100.0, 3)

    # "At" = within 0.5% and made within 7 days
    at_ath = bool(
        ath is not None and _near(current, ath, 0.5)
        and days_since_ath is not None and days_since_ath <= 7
    )
    at_atl = bool(
        atl is not None and _near(current, atl, 0.5)
        and days_since_atl is not None and days_since_atl <= 7
    )

    return {
        "instrument": instrument,
        "current_price": current,
        "all_time_high": ath,
        "all_time_high_date": ath_date,
        "days_since_ath": days_since_ath,
        "pct_from_ath": _pct_from(ath),
        "at_ath": at_ath,
        "all_time_low": atl,
        "all_time_low_date": atl_date,
        "days_since_atl": days_since_atl,
        "pct_from_atl": _pct_from(atl),
        "at_atl": at_atl,
        "fifty_two_week_high": w52_high,
        "pct_from_52w_high": _pct_from(w52_high),
        "fifty_two_week_low": w52_low,
        "pct_from_52w_low": _pct_from(w52_low),
        "ytd_high": ytd_high,
        "pct_from_ytd_high": _pct_from(ytd_high),
        "ytd_low": ytd_low,
        "pct_from_ytd_low": _pct_from(ytd_low),
        "history_range": {
            "start": r["history_start"].isoformat() if r.get("history_start") else None,
            "end":   r["history_end"].isoformat()   if r.get("history_end")   else None,
        },
    }


__all__ = ["get_key_levels"]
