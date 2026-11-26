"""Tool: get_volume_profile.

Computes a price-binned volume profile over a lookback window. Returns:
  - Point of Control (POC): price bin with the highest total volume
  - Value Area High / Value Area Low: range covering 70% of total volume around POC
  - Top N bins by volume (default 5) for context

This is what the TradingView analysts call out as the "yellow horizontal line"
on charts — the price level where the market has spent the most volume,
typically a strong magnet/support/resistance.

Usage examples:
  - "Is price approaching/away from POC?" → reveals fair-value gravity
  - "VAH/VAL as S/R zones" → top/bottom of the value area often act as flip levels
  - "Is current price inside or outside the value area?" → bias signal
"""

from __future__ import annotations

from typing import Any

from ._sdk import tool
from ..db import DbUnavailable, fetchall
from .get_higher_tf_summary import _aggregate_to_tf


AGG_HOURS_PER_BAR = {"HOUR_4": 4, "DAY": 24, "WEEK": 168}
AGG_TF_LABEL = {"HOUR_4": "4H", "DAY": "1D", "WEEK": "1W"}

DEFAULT_BINS = 50
DEFAULT_VALUE_AREA_PCT = 0.70  # 70% of total volume = value area


def _fetch_bars(instrument: str, resolution: str, lookback_bars: int) -> list[dict[str, Any]]:
    if resolution in ("HOUR", "MINUTE_15"):
        return list(reversed(fetchall(
            "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
            "FROM historical_candles WHERE epic = ? AND resolution = ? ORDER BY timestamp DESC",
            (lookback_bars, instrument, resolution),
        )))
    if resolution in AGG_HOURS_PER_BAR:
        hours_per_bar = AGG_HOURS_PER_BAR[resolution]
        hour_rows = list(reversed(fetchall(
            "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
            "FROM historical_candles WHERE epic = ? AND resolution = 'HOUR' ORDER BY timestamp DESC",
            (lookback_bars * hours_per_bar, instrument),
        )))
        return _aggregate_to_tf(hour_rows, AGG_TF_LABEL[resolution])
    raise ValueError(f"unsupported resolution: {resolution}")


def _compute_profile(bars: list[dict[str, Any]], n_bins: int) -> dict[str, Any]:
    """Bin volume by price range. Each bar's volume is split evenly across the
    bins its high-low range spans (simple approximation — better than just
    using the close price)."""
    if not bars or n_bins <= 0:
        return {"poc": None, "vah": None, "val": None, "bins": [], "total_volume": 0}

    highs = [float(b["high_price"]) for b in bars]
    lows = [float(b["low_price"]) for b in bars]
    price_min = min(lows)
    price_max = max(highs)
    if price_max <= price_min:
        return {"poc": price_min, "vah": price_min, "val": price_min, "bins": [], "total_volume": 0}

    bin_width = (price_max - price_min) / n_bins
    bin_volumes = [0.0] * n_bins
    total_volume = 0.0
    for b in bars:
        v = float(b.get("volume") or 0)
        if v <= 0:
            continue
        h = float(b["high_price"])
        lo = float(b["low_price"])
        # Distribute this bar's volume across the bins its range covers
        lo_idx = max(0, int((lo - price_min) / bin_width))
        hi_idx = min(n_bins - 1, int((h - price_min) / bin_width))
        span = hi_idx - lo_idx + 1
        share = v / span
        for i in range(lo_idx, hi_idx + 1):
            bin_volumes[i] += share
        total_volume += v

    # POC = bin with max volume
    poc_idx = max(range(n_bins), key=lambda i: bin_volumes[i])
    poc_price = price_min + (poc_idx + 0.5) * bin_width

    # Value area: expand outward from POC until we capture 70% of total volume
    target = total_volume * DEFAULT_VALUE_AREA_PCT
    captured = bin_volumes[poc_idx]
    low_idx = poc_idx
    high_idx = poc_idx
    while captured < target and (low_idx > 0 or high_idx < n_bins - 1):
        next_low = bin_volumes[low_idx - 1] if low_idx > 0 else -1
        next_high = bin_volumes[high_idx + 1] if high_idx < n_bins - 1 else -1
        if next_high >= next_low:
            high_idx += 1
            captured += next_high
        else:
            low_idx -= 1
            captured += next_low

    val = price_min + low_idx * bin_width             # value area low
    vah = price_min + (high_idx + 1) * bin_width      # value area high

    # Top bins for context
    ranked = sorted(
        ((i, bin_volumes[i]) for i in range(n_bins)),
        key=lambda x: x[1], reverse=True,
    )[:8]
    top_bins = [{
        "price_low":  round(price_min + idx * bin_width, 6),
        "price_high": round(price_min + (idx + 1) * bin_width, 6),
        "volume":     round(vol, 2),
        "share_pct":  round((vol / total_volume) * 100, 2) if total_volume > 0 else 0,
    } for idx, vol in ranked if vol > 0]

    return {
        "poc": round(poc_price, 6),
        "vah": round(vah, 6),
        "val": round(val, 6),
        "value_area_pct": int(DEFAULT_VALUE_AREA_PCT * 100),
        "price_range": {"low": round(price_min, 6), "high": round(price_max, 6)},
        "bin_width": round(bin_width, 6),
        "total_volume": round(total_volume, 2),
        "top_bins": top_bins,
    }


@tool(
    "get_volume_profile",
    "Compute a price-binned volume profile over the last N bars. Returns the Point of Control "
    "(POC — highest-volume price bin), Value Area High/Low (range covering 70% of total volume), "
    "and top bins by volume. Use to spot fair-value gravity, identify VAH/VAL as flip levels, or "
    "check whether current price is inside vs outside the value area (bias signal). Resolutions: "
    "MINUTE_15, HOUR (native); HOUR_4, DAY, WEEK (aggregated from HOUR). Recommended: HOUR_4 with "
    "lookback_bars=60 (~10 days) for a swing-level view; HOUR with 168 (~1 week) for short-term.",
    {
        "instrument": str,
        "resolution": str,
        "lookback_bars": int,
        "n_bins": int,
    },
)
async def get_volume_profile(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    lookback = max(20, min(int(args.get("lookback_bars", 60)), 500))
    n_bins = max(10, min(int(args.get("n_bins", DEFAULT_BINS)), 100))

    try:
        bars = _fetch_bars(instrument, resolution, lookback)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}"}
    except Exception as e:
        return {"error": f"fetch failed: {e}"}

    if not bars:
        return {"error": f"no bars for {instrument} {resolution}"}

    profile = _compute_profile(bars, n_bins=n_bins)
    return {
        "instrument": instrument,
        "resolution": resolution,
        "lookback_bars": len(bars),
        **profile,
    }
