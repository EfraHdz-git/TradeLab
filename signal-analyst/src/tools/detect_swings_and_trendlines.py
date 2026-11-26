"""Tool: detect_swings_and_trendlines.

Find recent swing highs / swing lows (local pivots with lookback L on each side)
and fit simple active trendlines between consecutive swings. Useful for the
discovery agent to reason about trendline touches, breaks, and retests.
"""

from __future__ import annotations

from typing import Any

from ._sdk import tool

from ..db import DbUnavailable
from .detect_candle_patterns import _fetch_ohlc


def _find_swings(bars: list[dict[str, Any]], lookback: int = 2) -> tuple[list[dict], list[dict]]:
    """A pivot high at index i is a bar whose high is the max of bars[i-L..i+L].
    Returns two lists of {bar_index_from_latest, timestamp, price, type=HIGH|LOW}.
    """
    highs: list[dict] = []
    lows: list[dict] = []
    n = len(bars)
    for i in range(lookback, n - lookback):
        center = bars[i]
        window = bars[i - lookback: i + lookback + 1]
        max_high = max(b["high"] for b in window)
        min_low = min(b["low"] for b in window)
        if center["high"] == max_high and center["high"] > max(b["high"] for b in window if b is not center):
            # strictly highest
            highs.append({
                "bar_index_from_latest": n - 1 - i,
                "timestamp": center["timestamp"].isoformat() if hasattr(center["timestamp"], "isoformat") else str(center["timestamp"]),
                "price": round(center["high"], 6),
                "type": "HIGH",
            })
        if center["low"] == min_low and center["low"] < min(b["low"] for b in window if b is not center):
            lows.append({
                "bar_index_from_latest": n - 1 - i,
                "timestamp": center["timestamp"].isoformat() if hasattr(center["timestamp"], "isoformat") else str(center["timestamp"]),
                "price": round(center["low"], 6),
                "type": "LOW",
            })
    return highs, lows


def _fit_trendline(p1: dict, p2: dict, current_price: float) -> dict[str, Any]:
    """Simple linear extrapolation. Returns slope, projected price now, and age."""
    # bar_index_from_latest: p1 is older (larger idx), p2 is newer (smaller idx)
    # "now" index = 0. So dx = p1.idx - 0 ... but we actually want slope per bar.
    dx = p1["bar_index_from_latest"] - p2["bar_index_from_latest"]
    if dx <= 0:
        return {}
    dy = p2["price"] - p1["price"]
    slope_per_bar = dy / dx
    # Project to index 0 (now). From p2, (p2.idx) bars forward.
    projected_now = p2["price"] + slope_per_bar * p2["bar_index_from_latest"]
    age_bars = p1["bar_index_from_latest"]

    # Trendline status
    if current_price > projected_now * 1.001:
        status = "ABOVE"
    elif current_price < projected_now * 0.999:
        status = "BELOW"
    else:
        status = "AT"

    return {
        "anchor_1": {"bar_idx_from_latest": p1["bar_index_from_latest"], "price": p1["price"]},
        "anchor_2": {"bar_idx_from_latest": p2["bar_index_from_latest"], "price": p2["price"]},
        "slope_per_bar": round(slope_per_bar, 6),
        "projected_price_now": round(projected_now, 6),
        "age_bars": age_bars,
        "price_relative_to_line": status,
    }


# ─── Tool ────────────────────────────────────────────────────────────────────

@tool(
    "detect_swings_and_trendlines",
    "Find recent swing highs and swing lows (pivots) on an instrument / resolution and fit active "
    "trendlines between the two most recent consecutive swings of each type. Returns swings with "
    "bar_index_from_latest + price, and trendlines with slope, projected-now price, age, and "
    "whether the current price is ABOVE / BELOW / AT the line. Resolutions: MINUTE_15, HOUR, "
    "HOUR_4, DAY, WEEK.",
    {
        "instrument": str,
        "resolution": str,
    },
)
async def detect_swings_and_trendlines(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()

    try:
        bars = _fetch_ohlc(instrument, resolution, 60)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument, "resolution": resolution}
    except ValueError as e:
        return {"error": str(e), "instrument": instrument, "resolution": resolution}

    if len(bars) < 10:
        return {"error": "not enough bars", "instrument": instrument, "bars_available": len(bars)}

    highs, lows = _find_swings(bars, lookback=2)
    current_price = bars[-1]["close"]

    # Fit trendlines: use two most recent swing highs (upper trendline = resistance)
    # and two most recent swing lows (lower trendline = support).
    result: dict[str, Any] = {
        "instrument": instrument,
        "resolution": resolution,
        "bars_scanned": len(bars),
        "current_price": round(current_price, 6),
        "swing_highs": highs[:8],   # oldest to newest trimmed
        "swing_lows":  lows[:8],
    }

    # Pick the two newest swings of each type (smallest bar_index_from_latest)
    highs_sorted = sorted(highs, key=lambda s: s["bar_index_from_latest"])
    lows_sorted = sorted(lows,  key=lambda s: s["bar_index_from_latest"])

    if len(highs_sorted) >= 2:
        # newest (anchor_2) = smallest idx, older (anchor_1) = second smallest but NOT same
        p2 = highs_sorted[0]
        p1 = highs_sorted[1]
        if p1["bar_index_from_latest"] > p2["bar_index_from_latest"]:
            result["upper_trendline"] = _fit_trendline(p1, p2, current_price)

    if len(lows_sorted) >= 2:
        p2 = lows_sorted[0]
        p1 = lows_sorted[1]
        if p1["bar_index_from_latest"] > p2["bar_index_from_latest"]:
            result["lower_trendline"] = _fit_trendline(p1, p2, current_price)

    return result


__all__ = ["detect_swings_and_trendlines", "_find_swings", "_fit_trendline"]
