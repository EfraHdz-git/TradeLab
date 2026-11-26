"""Tool: compute_risk_setup.

Given a direction + proposed entry price for an instrument at a resolution,
compute the ATR-based stop and the 1.5R target. Optionally snaps the target to
a nearby structural level if one exists within tolerance. This is what the
discovery agent uses to fill in stop_price / target_price in its output.

Default rules (playbook-driven):
  - Stop distance = 1.0 × ATR14 on the signal resolution (unless overridden)
  - Target = entry + (1.5 × risk) in trade direction — configurable via r_multiple
"""

from __future__ import annotations

from typing import Any

from ._sdk import tool

from ..db import DbUnavailable
from .detect_candle_patterns import _fetch_ohlc
from .detect_support_resistance import _atr14_from_bars, _cluster_levels
from .detect_swings_and_trendlines import _find_swings


@tool(
    "compute_risk_setup",
    "Given a proposed BUY or SELL entry on an instrument/resolution, compute the ATR-based stop "
    "distance and the R-multiple target. Also returns the nearest structural level in the trade "
    "direction (if within 3R) so the agent can decide whether to use that as target instead. "
    "Inputs: instrument, resolution, direction (BUY|SELL), entry_price (float), r_multiple "
    "(default 0.5 — matches PositionMonitor's TakeProfitR=0.5R for most instruments; pass 1.0 "
    "for NATURALGAS which exits at 1.0R), stop_atr_multiple (default 1.0).",
    {
        "instrument": str,
        "resolution": str,
        "direction": str,
        "entry_price": float,
        "r_multiple": float,
        "stop_atr_multiple": float,
    },
)
async def compute_risk_setup(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    direction = args["direction"].upper()
    entry = float(args["entry_price"])
    # Default 0.5R matches PositionMonitor's TakeProfitR for most instruments. NatGasAgent
    # trades NATURALGAS which uses 1.0R, so the discovery agent should pass r_multiple=1.0
    # explicitly when computing NG setups so the proposed target matches what gets enforced.
    r_multiple = float(args.get("r_multiple") or 0.5)
    stop_mult = float(args.get("stop_atr_multiple") or 1.0)

    if direction not in ("BUY", "SELL"):
        return {"error": f"direction must be BUY or SELL, got {direction!r}"}
    if entry <= 0:
        return {"error": "entry_price must be positive"}

    try:
        bars = _fetch_ohlc(instrument, resolution, 60)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}"}
    except ValueError as e:
        return {"error": str(e)}

    if len(bars) < 20:
        return {"error": "not enough bars for ATR computation", "bars_available": len(bars)}

    atr = _atr14_from_bars(bars, 14)
    if atr <= 0:
        return {"error": "ATR computed as 0 — bad data"}

    stop_distance = stop_mult * atr
    if direction == "BUY":
        stop = entry - stop_distance
        target = entry + r_multiple * stop_distance
    else:  # SELL
        stop = entry + stop_distance
        target = entry - r_multiple * stop_distance

    # Check if there's a structural level between entry and computed target
    # in the trade direction — if so, flag it (agent may prefer to target that).
    highs, lows = _find_swings(bars, lookback=2)
    levels = _cluster_levels(highs + lows, 0.5 * atr)

    in_direction_levels = []
    for lv in levels:
        if direction == "BUY" and entry < lv["price"] <= entry + 3 * stop_distance:
            in_direction_levels.append({
                **lv,
                "r_from_entry": round((lv["price"] - entry) / stop_distance, 2),
            })
        elif direction == "SELL" and entry - 3 * stop_distance <= lv["price"] < entry:
            in_direction_levels.append({
                **lv,
                "r_from_entry": round((entry - lv["price"]) / stop_distance, 2),
            })

    # Sort by distance from entry (closest first)
    in_direction_levels.sort(key=lambda lv: abs(lv["price"] - entry))

    return {
        "instrument": instrument,
        "resolution": resolution,
        "direction": direction,
        "entry_price": round(entry, 6),
        "atr14": round(atr, 6),
        "stop_price": round(stop, 6),
        "stop_distance_points": round(stop_distance, 6),
        "stop_distance_atr": round(stop_mult, 2),
        "target_price": round(target, 6),
        "target_r": r_multiple,
        "structural_levels_in_direction": in_direction_levels[:3],
        "note": (
            "Default target is ATR-based at the given r_multiple. If a structural level with "
            "2+ touches sits between entry and the computed target (within 1.5R), consider using "
            "that as the target instead — it's where price is more likely to actually stop."
        ),
    }


__all__ = ["compute_risk_setup"]
