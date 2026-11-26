"""Tool: detect_recent_chop.

Direct candle-body chop detector. Complements the ADX-based chop block
in CLAUDE.md (which is lagging — ADX is a 14-bar smoothed indicator and
takes time to react when a trend dies). Reads the last N bars' bodies
and full ranges as % of ATR(20) and emits a single chop_verdict.

Failure mode this guards against: 2026-05-04 NATURALGAS DCA group #1174
(H1 MFE-ML). 1R was ~0.0014 (very low ATR), candles were tiny, the move
went almost nowhere — yet the analyst allowed the trade. Group barely
crawled to +62 MXN before the time-based early exit fired. ADX-based
chop guard didn't catch it because ADX was still in the "weak/forming"
band, not full chop.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ._sdk import tool
from ..db import DbUnavailable, fetchall

NATIVE_RESOLUTIONS = {"MINUTE_15", "HOUR"}


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def _atr(bars: list[dict[str, float]], period: int) -> float | None:
    """Wilder-style ATR-equivalent: simple mean of last `period` true-ranges.
    Bars must be oldest → newest. Needs at least period+1 bars."""
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = bars[i]["h"]
        lo = bars[i]["l"]
        prev_c = bars[i - 1]["c"]
        tr = max(h - lo, abs(h - prev_c), abs(lo - prev_c))
        trs.append(tr)
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


@tool(
    "detect_recent_chop",
    "Read the last N candles' bodies and full ranges as % of ATR(20) on the given "
    "resolution. Returns chop_verdict ∈ {CHOP, WEAK, NORMAL, TRENDING} that is more "
    "reactive than ADX. Call this for trend-continuation patterns (BOS_BREAKOUT, "
    "EMA9/21/50_BOUNCE, MOMENTUM_EXPANSION, RANGE_BREAKOUT, SESSION_IMPULSE) — if "
    "verdict == CHOP, BLOCK regardless of ADX. Resolution must be MINUTE_15 or HOUR.",
    {
        "instrument": str,
        "resolution": str,        # MINUTE_15 or HOUR (signal TF for H1/M15 strategies)
        "lookback_bars": int,     # default 5, min 3, max 10
    },
)
async def detect_recent_chop(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = (args.get("resolution") or "HOUR").upper()
    lookback = max(3, min(int(args.get("lookback_bars") or 5), 10))

    if resolution not in NATIVE_RESOLUTIONS:
        return {
            "error": f"invalid_resolution: {resolution!r}",
            "supported": sorted(NATIVE_RESOLUTIONS),
            "hint": "This tool reads native bars only (MINUTE_15 or HOUR). "
                    "For higher TFs use ADX from get_higher_tf_summary.",
        }

    # Need lookback + 21 bars to compute ATR(20).
    bars_needed = lookback + 21

    sql = """
        SELECT TOP (?) [timestamp], open_price, high_price, low_price, close_price
        FROM historical_candles
        WHERE epic = ? AND resolution = ?
        ORDER BY [timestamp] DESC
    """
    try:
        rows = fetchall(sql, (bars_needed, instrument, resolution))
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}

    rows = list(reversed(rows))  # oldest → newest

    bars = [{
        "ts": r["timestamp"].isoformat() if r["timestamp"] else None,
        "o": _to_float(r["open_price"]),
        "h": _to_float(r["high_price"]),
        "l": _to_float(r["low_price"]),
        "c": _to_float(r["close_price"]),
    } for r in rows]

    if len(bars) < lookback + 1:
        return {
            "instrument":   instrument,
            "resolution":   resolution,
            "error":        "insufficient_data",
            "bars_returned": len(bars),
            "bars_needed":  lookback + 21,
        }

    atr = _atr(bars, 20)
    if atr is None or atr <= 0:
        return {
            "instrument":    instrument,
            "resolution":    resolution,
            "error":         "atr_unavailable",
            "bars_returned": len(bars),
        }

    window = bars[-lookback:]
    bar_stats: list[dict[str, Any]] = []
    for b in window:
        body = abs(b["c"] - b["o"])
        rng = b["h"] - b["l"]
        bar_stats.append({
            "ts":             b["ts"],
            "open":           b["o"],
            "close":          b["c"],
            "body_pct_atr":   round(body / atr * 100, 1),
            "range_pct_atr":  round(rng / atr * 100, 1),
            "direction":      ("up" if b["c"] > b["o"]
                               else ("down" if b["c"] < b["o"] else "doji")),
        })

    avg_body_pct = sum(s["body_pct_atr"] for s in bar_stats) / len(bar_stats)
    avg_range_pct = sum(s["range_pct_atr"] for s in bar_stats) / len(bar_stats)
    net_change = window[-1]["c"] - window[0]["o"]
    net_change_pct = abs(net_change) / atr * 100
    bars_under_25 = sum(1 for s in bar_stats if s["body_pct_atr"] < 25)

    ups = sum(1 for s in bar_stats if s["direction"] == "up")
    downs = sum(1 for s in bar_stats if s["direction"] == "down")
    if ups >= len(bar_stats) - 1 and downs <= 1:
        agreement = "up"
    elif downs >= len(bar_stats) - 1 and ups <= 1:
        agreement = "down"
    else:
        agreement = "mixed"

    # net_change_pct is the trump card. If price actually moved >= 70% of ATR
    # over the window, real participation occurred even if bodies look small
    # (wick rejection trends register that way — small bodies, large ranges,
    # but the close ladder marches in one direction). Don't false-flag those.
    if net_change_pct >= 70:
        if avg_body_pct >= 50 and agreement != "mixed":
            verdict = "TRENDING"
        else:
            verdict = "NORMAL"
    else:
        # Movement is questionable — now evaluate participation via bodies.
        micro_bodies = avg_body_pct < 25 and bars_under_25 >= max(3, lookback - 1)
        nowhere_tape = avg_body_pct < 35 and net_change_pct < 35
        if micro_bodies or nowhere_tape:
            verdict = "CHOP"
        elif avg_body_pct < 45 or net_change_pct < 50:
            verdict = "WEAK"
        else:
            verdict = "NORMAL"

    summary_text = (
        f"Last {lookback} {resolution} bars: avg body {avg_body_pct:.1f}% of ATR, "
        f"avg range {avg_range_pct:.1f}%, net change {net_change_pct:.1f}% of ATR "
        f"({agreement}), {bars_under_25}/{lookback} bars with body <25% ATR. "
        f"Verdict: {verdict}."
    )

    return {
        "instrument":     instrument,
        "resolution":     resolution,
        "lookback_bars":  lookback,
        "atr_20":         round(atr, 6),
        "bars":           bar_stats,
        "summary": {
            "avg_body_pct_atr":             round(avg_body_pct, 1),
            "avg_range_pct_atr":            round(avg_range_pct, 1),
            "net_change_pct_atr":           round(net_change_pct, 1),
            "net_direction":                ("up" if net_change > 0
                                             else ("down" if net_change < 0 else "flat")),
            "bars_with_body_under_25pct_atr": bars_under_25,
            "direction_agreement":          agreement,
            "chop_verdict":                 verdict,
            "summary_text":                 summary_text,
        },
    }


__all__ = ["detect_recent_chop"]
