"""Tool: detect_support_resistance.

Cluster recent swing highs / lows into horizontal S/R bins of ATR-based width.
Return the nearest levels to current price with touch counts and age. The
discovery agent uses these to qualify setups — a candle reversal at a 3-touch
level is far stronger than one in mid-range.
"""

from __future__ import annotations

from typing import Any

from ._sdk import tool

from ..db import DbUnavailable
from .detect_candle_patterns import _fetch_ohlc
from .detect_swings_and_trendlines import _find_swings


def _atr14_from_bars(bars: list[dict[str, Any]], period: int = 14) -> float:
    """Wilder's ATR on OHLC bars."""
    if len(bars) < period + 1:
        return 0.0
    trs: list[float] = [0.0]
    for i in range(1, len(bars)):
        h = bars[i]["high"]; lo = bars[i]["low"]; pc = bars[i - 1]["close"]
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    atr = sum(trs[1: period + 1]) / period
    for i in range(period + 1, len(bars)):
        atr = (atr * (period - 1) + trs[i]) / period
    return atr


def _cluster_levels(
    swings: list[dict[str, Any]], bin_width: float, atr: float = 0.0,
) -> list[dict[str, Any]]:
    """Group swings whose prices fall within bin_width of each other into ZONES.
    A zone has a low/mid/high price band, a touch count, and a classification:

      DEMAND — touches are predominantly swing LOWs (price bounced UP from here)
      SUPPLY — touches are predominantly swing HIGHs (price rejected DOWN from here)
      FLIP   — mixed HIGH/LOW touches (former resistance flipped to support, etc.)

    Returns the strongest zones (≥ 2 touches) sorted by touch count then recency.
    """
    if not swings:
        return []

    # Sort by price
    sorted_swings = sorted(swings, key=lambda s: s["price"])
    levels: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = [sorted_swings[0]]

    for s in sorted_swings[1:]:
        if abs(s["price"] - current[0]["price"]) <= bin_width:
            current.append(s)
        else:
            levels.append(current)
            current = [s]
    levels.append(current)

    out: list[dict[str, Any]] = []
    for cluster in levels:
        if len(cluster) < 2:
            continue  # a "zone" needs ≥ 2 touches
        prices = [s["price"] for s in cluster]
        ages = [s["bar_index_from_latest"] for s in cluster]
        types = [s["type"] for s in cluster]
        n_highs = sum(1 for t in types if t == "HIGH")
        n_lows = sum(1 for t in types if t == "LOW")

        # Classify the zone
        if n_lows >= 2 * max(1, n_highs):
            zone_type = "DEMAND"
        elif n_highs >= 2 * max(1, n_lows):
            zone_type = "SUPPLY"
        else:
            zone_type = "FLIP"  # mixed — S/R swap

        zone_low = round(min(prices), 6)
        zone_high = round(max(prices), 6)
        zone_mid = round(sum(prices) / len(prices), 6)
        zone_width = zone_high - zone_low
        zone_width_atr = round(zone_width / atr, 3) if atr > 0 else None

        out.append({
            # Backward-compat fields (older callers used these names)
            "price":     zone_mid,
            "price_min": zone_low,
            "price_max": zone_high,
            # Newer zone-style fields
            "zone_low":       zone_low,
            "zone_mid":       zone_mid,
            "zone_high":      zone_high,
            "zone_width_atr": zone_width_atr,
            "zone_type":      zone_type,
            "touches":        len(cluster),
            "newest_touch_age_bars": min(ages),
            "oldest_touch_age_bars": max(ages),
            "types":          sorted(set(types)),
            "high_touch_count": n_highs,
            "low_touch_count":  n_lows,
        })
    # Sort by touches desc, then recency
    out.sort(key=lambda x: (-x["touches"], x["newest_touch_age_bars"]))
    return out


# ─── Tool ────────────────────────────────────────────────────────────────────

@tool(
    "detect_support_resistance",
    "Cluster recent swing highs / lows on an instrument into horizontal S/R ZONES "
    "(price bands, not single levels). Each zone has zone_low / zone_mid / zone_high, "
    "a touch count, an age, and a classification: DEMAND (mostly swing lows — buyers "
    "defended this band), SUPPLY (mostly swing highs — sellers rejected from here), "
    "or FLIP (mixed high/low touches — former resistance/support swap). Returns the "
    "strongest 5 zones plus the nearest 5 to current price. Use to anchor structural "
    "entries — a SWEEP_RECLAIM at a 4-touch DEMAND zone is far stronger than at a "
    "single-touch level. Resolutions: HOUR, HOUR_4, DAY.",
    {
        "instrument": str,
        "resolution": str,
    },
)
async def detect_support_resistance(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()

    try:
        bars = _fetch_ohlc(instrument, resolution, 80)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument, "resolution": resolution}
    except ValueError as e:
        return {"error": str(e), "instrument": instrument, "resolution": resolution}

    if len(bars) < 30:
        return {"error": "not enough bars for reliable S/R",
                "instrument": instrument, "bars_available": len(bars)}

    atr = _atr14_from_bars(bars, 14)
    bin_width = 0.5 * atr  # touches within half-ATR cluster into one zone

    highs, lows = _find_swings(bars, lookback=2)
    all_swings = highs + lows

    levels = _cluster_levels(all_swings, bin_width, atr=atr)
    current_price = bars[-1]["close"]

    # Annotate each level with distance from current price
    for lv in levels:
        dist = lv["price"] - current_price
        lv["distance_pts"] = round(dist, 6)
        lv["distance_atr"] = round(dist / atr, 3) if atr > 0 else 0
        lv["side"] = "ABOVE" if dist > 0 else "BELOW" if dist < 0 else "AT"

    # Closest 5 levels to current price
    by_abs_dist = sorted(levels, key=lambda lv: abs(lv["distance_pts"]))[:5]

    return {
        "instrument": instrument,
        "resolution": resolution,
        "current_price": round(current_price, 6),
        "atr14": round(atr, 6),
        "bin_width": round(bin_width, 6),
        "top_levels_by_strength": levels[:5],
        "nearest_levels_to_price": by_abs_dist,
        "total_levels_found": len(levels),
    }


__all__ = ["detect_support_resistance", "_atr14_from_bars", "_cluster_levels"]
