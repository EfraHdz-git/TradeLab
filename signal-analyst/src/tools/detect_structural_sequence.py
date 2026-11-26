"""Tool: detect_structural_sequence.

Read the chart's *structural sequence* — the HH/HL/LH/LL pattern of recent
swing highs and swing lows — and classify the trend state. The Smart Money
Concepts / discretionary read: an uptrend is intact while each pullback prints
a higher low; it's questioned the moment a lower high or lower low prints.

For an UPTREND_INTACT state, the tool also computes the expected next
higher-low retest zone (last swing low ± 0.5×ATR) — that's where the
discretionary trader expects to "buy the dip" before the next leg up.

Companion to detect_swings_and_trendlines (which finds the swings) and
detect_volume_divergence (which checks for momentum exhaustion across the
same swings).
"""

from __future__ import annotations

from typing import Any

from ._sdk import tool

from ..db import DbUnavailable
from .detect_candle_patterns import _fetch_ohlc
from .detect_swings_and_trendlines import _find_swings


def _atr_simple(bars: list[dict[str, Any]], period: int = 14) -> float | None:
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, lo, prev_c = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - lo, abs(h - prev_c), abs(lo - prev_c)))
    return sum(trs[-period:]) / period if len(trs) >= period else None


def _classify_state(highs_newest_to_oldest: list[float],
                    lows_newest_to_oldest: list[float]) -> str:
    """Given the most recent N swing high prices and swing low prices
    (newest at index 0), classify the structural state.

    Uses up to the 3 newest swings of each type. Returns one of:
      UPTREND_INTACT       — last 3 highs strictly higher, last 3 lows strictly higher
      UPTREND_QUESTIONED   — at least one of: lower high or lower low recently
      DOWNTREND_INTACT     — last 3 highs strictly lower, last 3 lows strictly lower
      DOWNTREND_QUESTIONED — at least one of: higher high or higher low recently
      RANGE                — highs roughly flat AND lows roughly flat
      UNCLEAR              — not enough data or mixed without a clean read
    """
    if len(highs_newest_to_oldest) < 2 or len(lows_newest_to_oldest) < 2:
        return "UNCLEAR"

    h = highs_newest_to_oldest[:3]
    l = lows_newest_to_oldest[:3]

    # Strictly monotonic checks (newest > older for uptrend)
    highs_rising = all(h[i] > h[i + 1] for i in range(len(h) - 1))
    highs_falling = all(h[i] < h[i + 1] for i in range(len(h) - 1))
    lows_rising = all(l[i] > l[i + 1] for i in range(len(l) - 1))
    lows_falling = all(l[i] < l[i + 1] for i in range(len(l) - 1))

    # Strict pure-trend cases
    if highs_rising and lows_rising:
        return "UPTREND_INTACT"
    if highs_falling and lows_falling:
        return "DOWNTREND_INTACT"

    # Looser questioning cases
    if (highs_rising and not lows_falling) or (lows_rising and not highs_falling):
        return "UPTREND_QUESTIONED"
    if (highs_falling and not lows_rising) or (lows_falling and not highs_rising):
        return "DOWNTREND_QUESTIONED"

    # Range: highs and lows both fluctuate within tight bands
    if len(h) >= 2 and len(l) >= 2:
        h_range_pct = (max(h) - min(h)) / max(h) * 100
        l_range_pct = (max(l) - min(l)) / max(l) * 100
        if h_range_pct < 2 and l_range_pct < 2:
            return "RANGE"

    return "UNCLEAR"


def _next_retest_zone(state: str,
                      highs_newest_to_oldest: list[dict[str, Any]],
                      lows_newest_to_oldest: list[dict[str, Any]],
                      atr: float | None) -> dict[str, Any] | None:
    """For uptrend states, expected next HL zone = newest swing low ± 0.5×ATR.
    For downtrend states, expected next LH zone = newest swing high ± 0.5×ATR.
    Returns None for unclear/range states."""
    if not atr or atr <= 0:
        return None

    if state in ("UPTREND_INTACT", "UPTREND_QUESTIONED") and lows_newest_to_oldest:
        anchor = lows_newest_to_oldest[0]
        return {
            "type": "higher_low_retest",
            "anchor_price": round(anchor["price"], 6),
            "anchor_bar_idx": anchor.get("bar_index_from_latest"),
            "zone_low":  round(anchor["price"] - 0.5 * atr, 6),
            "zone_high": round(anchor["price"] + 0.5 * atr, 6),
            "interpretation": (
                f"In an uptrend, expect price to retest near the last higher low "
                f"({anchor['price']:.4f}) with ±0.5 ATR tolerance before the next leg up. "
                f"Watch the zone [{anchor['price']-0.5*atr:.4f}, {anchor['price']+0.5*atr:.4f}] "
                f"for a bullish reaction (rejection candle, volume confirmation) to ride the "
                f"next HL→HH leg."
            ),
        }

    if state in ("DOWNTREND_INTACT", "DOWNTREND_QUESTIONED") and highs_newest_to_oldest:
        anchor = highs_newest_to_oldest[0]
        return {
            "type": "lower_high_retest",
            "anchor_price": round(anchor["price"], 6),
            "anchor_bar_idx": anchor.get("bar_index_from_latest"),
            "zone_low":  round(anchor["price"] - 0.5 * atr, 6),
            "zone_high": round(anchor["price"] + 0.5 * atr, 6),
            "interpretation": (
                f"In a downtrend, expect price to retest near the last lower high "
                f"({anchor['price']:.4f}) with ±0.5 ATR tolerance before the next leg down. "
                f"Watch [{anchor['price']-0.5*atr:.4f}, {anchor['price']+0.5*atr:.4f}] for a "
                f"bearish reaction to ride the next LH→LL leg."
            ),
        }
    return None


@tool(
    "detect_structural_sequence",
    "Classify the recent chart structure by reading swing-high and swing-low SEQUENCES "
    "(not individual levels). Returns the trend_state — UPTREND_INTACT, "
    "UPTREND_QUESTIONED, DOWNTREND_INTACT, DOWNTREND_QUESTIONED, RANGE, or UNCLEAR — "
    "based on whether the last 3 swing highs and 3 swing lows are monotonically "
    "rising / falling. For intact trends, also returns the next expected retest zone "
    "(last HL ± 0.5×ATR for uptrends, last LH ± 0.5×ATR for downtrends) — the zone "
    "where a structural-retest entry would be expected. Use to anchor structural / "
    "SMC-style entries on the dip-into-HL or pop-into-LH.",
    {
        "instrument": str,
        "resolution": str,        # MINUTE_15 / HOUR / HOUR_4 / DAY / WEEK
        "lookback_bars": int,     # default 80
    },
)
async def detect_structural_sequence(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    lookback = max(30, min(int(args.get("lookback_bars") or 80), 300))

    try:
        bars = _fetch_ohlc(instrument, resolution, lookback)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}
    except ValueError as e:
        return {"error": str(e), "instrument": instrument}

    if len(bars) < 20:
        return {"instrument": instrument, "resolution": resolution,
                "error": "insufficient_bars", "bars_returned": len(bars)}

    highs, lows = _find_swings(bars, lookback=2)
    atr = _atr_simple(bars, period=14)
    current_price = bars[-1]["close"]

    # Sort newest → oldest (smallest bar_idx first)
    highs_sorted = sorted(highs, key=lambda s: s["bar_index_from_latest"])
    lows_sorted  = sorted(lows,  key=lambda s: s["bar_index_from_latest"])

    h_prices = [s["price"] for s in highs_sorted]
    l_prices = [s["price"] for s in lows_sorted]
    state = _classify_state(h_prices, l_prices)
    retest = _next_retest_zone(state, highs_sorted, lows_sorted, atr)

    # Build the trader-friendly "sequence" string (e.g. "2.76 → 2.86 → 3.07" for highs)
    def _seq_str(items: list[dict[str, Any]], n: int = 3) -> str:
        seq = list(reversed(items[:n]))  # oldest first for readability
        return " → ".join(f"{x['price']:.4f}" for x in seq)

    return {
        "instrument":       instrument,
        "resolution":       resolution,
        "bars_scanned":     len(bars),
        "current_price":    round(current_price, 6),
        "atr_14":           round(atr, 6) if atr else None,
        "trend_state":      state,
        "highs_newest_first": highs_sorted[:4],
        "lows_newest_first":  lows_sorted[:4],
        "highs_sequence":   _seq_str(highs_sorted) if h_prices else None,
        "lows_sequence":    _seq_str(lows_sorted) if l_prices else None,
        "next_retest_zone": retest,
    }


__all__ = ["detect_structural_sequence"]
