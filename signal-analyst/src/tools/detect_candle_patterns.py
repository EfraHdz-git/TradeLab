"""Tool: detect_candle_patterns.

Scan the last N candles at a given resolution for named reversal / continuation
patterns: hammer, shooting star, bullish/bearish engulfing, pin bar, doji,
inside bar. Returns structured hits so the discovery agent can reason about
where a pattern formed and how clean it was.

Uses the same aggregation helper as get_higher_tf_summary / get_indicator_series
so HOUR_4 / DAY / WEEK resolutions aggregate from HOUR candles on-the-fly.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall
from .get_higher_tf_summary import _aggregate_to_tf


AGG_TF_LABEL = {"HOUR_4": "4H", "DAY": "1D", "WEEK": "1W"}
AGG_HOURS_PER_BAR = {"HOUR_4": 4, "DAY": 24, "WEEK": 168}


def _f(x: Any) -> float:
    if x is None:
        return 0.0
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def _fetch_ohlc(instrument: str, resolution: str, n_bars: int) -> list[dict[str, Any]]:
    """Return last n_bars OHLC bars in chronological order. Native for HOUR/MINUTE_15,
    aggregated from HOUR for HOUR_4/DAY/WEEK."""
    if resolution in ("HOUR", "MINUTE_15"):
        sql = """
            SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume
            FROM historical_candles
            WHERE epic = ? AND resolution = ?
            ORDER BY timestamp DESC
        """
        rows = fetchall(sql, (n_bars, instrument, resolution))
        rows.reverse()
        return [
            {"timestamp": r["timestamp"], "open": _f(r["open_price"]),
             "high": _f(r["high_price"]), "low": _f(r["low_price"]),
             "close": _f(r["close_price"]), "volume": _f(r["volume"])}
            for r in rows
        ]

    if resolution in AGG_HOURS_PER_BAR:
        hpb = AGG_HOURS_PER_BAR[resolution]
        hour_rows = fetchall(
            "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
            "FROM historical_candles WHERE epic = ? AND resolution = 'HOUR' ORDER BY timestamp DESC",
            (n_bars * hpb + hpb, instrument),  # extra bar of slack
        )
        hour_rows.reverse()
        bars = _aggregate_to_tf(hour_rows, AGG_TF_LABEL[resolution])
        return bars[-n_bars:] if len(bars) > n_bars else bars

    raise ValueError(f"unsupported resolution: {resolution}")


# ─── Pattern detectors (pure functions, testable) ────────────────────────────

def _body(b: dict[str, Any]) -> float:
    return abs(b["close"] - b["open"])


def _range(b: dict[str, Any]) -> float:
    return b["high"] - b["low"]


def _upper_wick(b: dict[str, Any]) -> float:
    return b["high"] - max(b["open"], b["close"])


def _lower_wick(b: dict[str, Any]) -> float:
    return min(b["open"], b["close"]) - b["low"]


def _is_hammer(b: dict[str, Any]) -> bool:
    r = _range(b)
    if r <= 0:
        return False
    body = _body(b)
    lower = _lower_wick(b)
    upper = _upper_wick(b)
    if body == 0:
        return False
    # Lower wick ≥ 2× body, upper wick ≤ 25% of body
    return lower >= 2 * body and upper <= 0.25 * body and body < 0.5 * r


def _is_shooting_star(b: dict[str, Any]) -> bool:
    r = _range(b)
    if r <= 0:
        return False
    body = _body(b)
    upper = _upper_wick(b)
    lower = _lower_wick(b)
    if body == 0:
        return False
    return upper >= 2 * body and lower <= 0.25 * body and body < 0.5 * r


def _is_doji(b: dict[str, Any]) -> bool:
    r = _range(b)
    if r <= 0:
        return False
    return _body(b) <= 0.1 * r  # body is < 10% of range


def _is_bullish_engulfing(prev: dict[str, Any], cur: dict[str, Any]) -> bool:
    # Prior bar is bearish, current bar is bullish and engulfs prior body
    prior_bearish = prev["close"] < prev["open"]
    cur_bullish = cur["close"] > cur["open"]
    if not (prior_bearish and cur_bullish):
        return False
    engulfs = cur["open"] <= prev["close"] and cur["close"] >= prev["open"]
    body_bigger = _body(cur) >= 1.2 * _body(prev) if _body(prev) > 0 else True
    return engulfs and body_bigger


def _is_bearish_engulfing(prev: dict[str, Any], cur: dict[str, Any]) -> bool:
    prior_bullish = prev["close"] > prev["open"]
    cur_bearish = cur["close"] < cur["open"]
    if not (prior_bullish and cur_bearish):
        return False
    engulfs = cur["open"] >= prev["close"] and cur["close"] <= prev["open"]
    body_bigger = _body(cur) >= 1.2 * _body(prev) if _body(prev) > 0 else True
    return engulfs and body_bigger


def _is_inside_bar(prev: dict[str, Any], cur: dict[str, Any]) -> bool:
    return cur["high"] < prev["high"] and cur["low"] > prev["low"]


def _is_bullish_pin_bar(b: dict[str, Any]) -> bool:
    """Bullish pin: long lower rejection wick, small body in upper half."""
    r = _range(b)
    if r <= 0:
        return False
    lower = _lower_wick(b)
    body = _body(b)
    if body == 0:
        return False
    body_center = (b["open"] + b["close"]) / 2
    body_in_upper_half = body_center >= b["low"] + 0.5 * r
    return lower >= 2.5 * body and body_in_upper_half


def _is_bearish_pin_bar(b: dict[str, Any]) -> bool:
    r = _range(b)
    if r <= 0:
        return False
    upper = _upper_wick(b)
    body = _body(b)
    if body == 0:
        return False
    body_center = (b["open"] + b["close"]) / 2
    body_in_lower_half = body_center <= b["low"] + 0.5 * r
    return upper >= 2.5 * body and body_in_lower_half


def _scan_patterns(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return pattern hits for each bar (index i refers to bars[i])."""
    hits: list[dict[str, Any]] = []
    for i, b in enumerate(bars):
        patterns: list[str] = []
        if _is_hammer(b):
            patterns.append("HAMMER")
        if _is_shooting_star(b):
            patterns.append("SHOOTING_STAR")
        if _is_doji(b):
            patterns.append("DOJI")
        if _is_bullish_pin_bar(b):
            patterns.append("BULLISH_PIN_BAR")
        if _is_bearish_pin_bar(b):
            patterns.append("BEARISH_PIN_BAR")
        if i > 0:
            prev = bars[i - 1]
            if _is_bullish_engulfing(prev, b):
                patterns.append("BULLISH_ENGULFING")
            if _is_bearish_engulfing(prev, b):
                patterns.append("BEARISH_ENGULFING")
            if _is_inside_bar(prev, b):
                patterns.append("INSIDE_BAR")
        if patterns:
            hits.append({
                "bar_index_from_latest": len(bars) - 1 - i,
                "timestamp": b["timestamp"].isoformat() if hasattr(b["timestamp"], "isoformat") else str(b["timestamp"]),
                "open":  round(b["open"], 6),
                "high":  round(b["high"], 6),
                "low":   round(b["low"], 6),
                "close": round(b["close"], 6),
                "body_pct_of_range": round(_body(b) / _range(b), 3) if _range(b) > 0 else 0,
                "upper_wick_pct":    round(_upper_wick(b) / _range(b), 3) if _range(b) > 0 else 0,
                "lower_wick_pct":    round(_lower_wick(b) / _range(b), 3) if _range(b) > 0 else 0,
                "patterns": patterns,
            })
    return hits


# ─── Tool ────────────────────────────────────────────────────────────────────

@tool(
    "detect_candle_patterns",
    "Scan the last N bars of an instrument at a given resolution for reversal / continuation candle "
    "patterns: HAMMER, SHOOTING_STAR, DOJI, BULLISH_ENGULFING, BEARISH_ENGULFING, INSIDE_BAR, "
    "BULLISH_PIN_BAR, BEARISH_PIN_BAR. Returns bars that contain one or more patterns with wick/body "
    "percentages. Resolutions: MINUTE_15, HOUR (native); HOUR_4, DAY, WEEK (aggregated from HOUR).",
    {
        "instrument": str,
        "resolution": str,
        "lookback_bars": int,
    },
)
async def detect_candle_patterns(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    lookback = max(2, min(int(args["lookback_bars"]), 60))

    try:
        bars = _fetch_ohlc(instrument, resolution, lookback)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument,
                "resolution": resolution, "patterns": []}
    except ValueError as e:
        return {"error": str(e), "instrument": instrument, "resolution": resolution, "patterns": []}

    hits = _scan_patterns(bars)
    return {
        "instrument": instrument,
        "resolution": resolution,
        "bars_scanned": len(bars),
        "pattern_hits": hits,
        "count": len(hits),
    }


__all__ = [
    "detect_candle_patterns",
    # helpers for tests
    "_is_hammer", "_is_shooting_star", "_is_doji",
    "_is_bullish_engulfing", "_is_bearish_engulfing", "_is_inside_bar",
    "_is_bullish_pin_bar", "_is_bearish_pin_bar",
    "_scan_patterns", "_fetch_ohlc",
]
