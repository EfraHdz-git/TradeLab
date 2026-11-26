"""20-bar M15 extremes guard for entries.

Don't enter at the 20-bar M15 extreme on the wrong side: it's where false
breakouts and liquidity sweeps concentrate. Canonical example: 2026-06-02
breakdown trigger fired at $3.13, market reversed to $3.22 within hours.
This guard would have blocked it.

Rule:
  For a SELL trigger: must be > 0.5 × ATR(14) ABOVE the 20-bar M15 low
  For a BUY trigger:  must be > 0.5 × ATR(14) BELOW the 20-bar M15 high

When closer than that, the trigger is blocked; the next tick re-checks
(no permanent rejection — we just wait for a meaningful pullback/bounce).
"""

from __future__ import annotations

import logging
from typing import Any

from ...db import fetchall


log = logging.getLogger("experimental.extremes_guard")

LOOKBACK_BARS = 20
ATR_BUFFER = 0.5


def fetch_m15(instrument: str) -> tuple[list[dict[str, Any]], float] | None:
    """Pull last (LOOKBACK_BARS + 1) M15 bars from DB and compute Wilder's
    ATR(14). Returns (bars_chronological, atr) or None if we don't have
    enough data (in which case the guard fails open)."""
    try:
        n = LOOKBACK_BARS + 1
        rows = fetchall(
            "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price "
            "FROM historical_candles "
            "WHERE epic = ? AND resolution = 'MINUTE_15' "
            "ORDER BY timestamp DESC",
            (n, instrument),
        )
    except Exception as e:
        log.warning("M15 fetch failed: %s — guard will fail open", e)
        return None

    if not rows or len(rows) < 15:
        return None
    rows.reverse()  # chronological
    bars = [{
        "open":  float(r["open_price"]),
        "high":  float(r["high_price"]),
        "low":   float(r["low_price"]),
        "close": float(r["close_price"]),
    } for r in rows]

    # Wilder's ATR over last 14 True Ranges
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = bars[i]["high"]
        lo = bars[i]["low"]
        pc = bars[i - 1]["close"]
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    if len(trs) < 14:
        return None
    atr = sum(trs[-14:]) / 14.0
    if atr <= 0:
        return None
    return bars, atr


def is_at_extreme(side: str, latest_price: float, m15_bars: list[dict[str, Any]],
                  atr: float) -> tuple[bool, str]:
    """Return (block, debug_string). Block = True means refuse to enter."""
    if len(m15_bars) < LOOKBACK_BARS:
        return False, f"only {len(m15_bars)} bars (<{LOOKBACK_BARS}) — fail open"
    recent = m15_bars[-LOOKBACK_BARS:]
    threshold = ATR_BUFFER * atr
    side = side.upper()

    if side == "SELL":
        low_20 = min(b["low"] for b in recent)
        distance = latest_price - low_20
        blocked = distance <= threshold
        return blocked, (
            f"SELL at extreme: price {latest_price:.4f} only {distance:.4f} above "
            f"20-bar low {low_20:.4f} (need >{threshold:.4f} = {ATR_BUFFER}×ATR {atr:.4f})"
            if blocked else
            f"SELL clear: {distance:.4f} above 20-bar low {low_20:.4f}"
        )

    # BUY
    high_20 = max(b["high"] for b in recent)
    distance = high_20 - latest_price
    blocked = distance <= threshold
    return blocked, (
        f"BUY at extreme: price {latest_price:.4f} only {distance:.4f} below "
        f"20-bar high {high_20:.4f} (need >{threshold:.4f} = {ATR_BUFFER}×ATR {atr:.4f})"
        if blocked else
        f"BUY clear: {distance:.4f} below 20-bar high {high_20:.4f}"
    )
