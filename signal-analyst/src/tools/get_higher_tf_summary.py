"""Tool: get_higher_tf_summary.

Multi-timeframe trend read. Aggregates HOUR candles from historical_candles
on-the-fly into 4H / 1D / 1W bars, computes EMA9/21/50 + ADX14 per TF, and
returns a compact alignment summary.

Zero new storage: we reuse the HOUR table which TradeLab-Backend already keeps
fresh for its hourly strategies. No separate ETL job, no stale data risk.
"""

from __future__ import annotations

from datetime import datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall


# For each TF: how many HOUR candles collapse into one bar, and how many HOUR
# candles we need to fetch to end up with ~100 TF bars (enough for EMA50 + ADX
# with plenty of room for smoothing to stabilize).
TF_CONFIG: dict[str, dict[str, int]] = {
    "4H": {"hours_per_bar": 4,   "hours_to_fetch": 400},
    "1D": {"hours_per_bar": 24,  "hours_to_fetch": 2400},
    "1W": {"hours_per_bar": 168, "hours_to_fetch": 16800},
}


# ─── Helpers (kept pure + testable) ──────────────────────────────────────────

def _f(x: Any) -> float:
    if x is None:
        return 0.0
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def _fourh_bucket_start(ts: datetime) -> datetime:
    """Return the start timestamp of the 4H bar this timestamp belongs to, using
    NYMEX-session alignment (bars open at 22, 02, 06, 10, 14, 18 UTC during DST).
    This matches TradingView / Capital.com's NG 4H chart. When DST ends (first
    Sunday of November) the alignment shifts by 1 hour; update the anchors then.
    """
    h = ts.hour
    if h < 2:
        # Hours 00, 01 belong to the 22:00 bucket of the previous UTC day
        start_date = (ts - timedelta(days=1)).date()
        start_hour = 22
    else:
        start_date = ts.date()
        start_hour = ((h - 2) // 4) * 4 + 2
    return datetime(
        start_date.year, start_date.month, start_date.day,
        start_hour, 0, 0, tzinfo=ts.tzinfo,
    )


def _aggregate_to_tf(hour_rows: list[dict[str, Any]], tf_label: str) -> list[dict[str, Any]]:
    """Bucket HOUR rows into TF bars. Each TF bar has open/high/low/close/volume.

    Bucketing:
      4H → session-aligned boundaries (opens at 22/02/06/10/14/18 UTC during DST)
           matches TradingView / Capital.com NATURALGAS charts.
      1D → UTC calendar date (may diverge from session-aligned daily bars by a
           few hours; good enough for stack/ADX context)
      1W → ISO week (Mon-based)
    """
    bars: dict[Any, dict[str, Any]] = {}

    for c in hour_rows:
        ts = c["timestamp"]
        if tf_label == "1D":
            key: Any = ts.date().isoformat()
        elif tf_label == "1W":
            iso = ts.isocalendar()
            key = f"{iso[0]}-W{iso[1]:02d}"
        else:  # 4H
            bucket_start = _fourh_bucket_start(ts)
            key = bucket_start.isoformat()

        o = _f(c["open_price"])
        h = _f(c["high_price"])
        lo = _f(c["low_price"])
        cl = _f(c["close_price"])
        v = _f(c.get("volume") or 0)

        b = bars.get(key)
        if b is None:
            # `timestamp` = bucket start (the bar's open time) — keeps parity with
            # native HOUR rows, which downstream consumers (detect_candle_patterns,
            # detect_swings, detect_support_resistance) assume is always present.
            if tf_label == "4H":
                bar_ts = _fourh_bucket_start(ts)
            elif tf_label == "1D":
                bar_ts = datetime(ts.year, ts.month, ts.day, tzinfo=ts.tzinfo)
            else:  # 1W — anchor to ISO Monday
                iso_year, iso_week, _ = ts.isocalendar()
                # Monday of the ISO week
                jan4 = datetime(iso_year, 1, 4, tzinfo=ts.tzinfo)
                iso_week_1_monday = jan4 - timedelta(days=jan4.isoweekday() - 1)
                bar_ts = iso_week_1_monday + timedelta(weeks=iso_week - 1)
            bars[key] = {"timestamp": bar_ts, "open": o, "high": h, "low": lo,
                         "close": cl, "volume": v, "first_ts": ts, "last_ts": ts}
            continue

        if ts < b["first_ts"]:
            b["first_ts"] = ts
            b["open"] = o
        if ts > b["last_ts"]:
            b["last_ts"] = ts
            b["close"] = cl
        if h > b["high"]:
            b["high"] = h
        if lo < b["low"]:
            b["low"] = lo
        b["volume"] += v

    return sorted(bars.values(), key=lambda x: x["first_ts"])


def _ema(series: list[float], period: int) -> float:
    """Final EMA value over the series. SMA seed over the first `period` values,
    then EMA for the remainder. Returns 0 if series too short."""
    if len(series) < period:
        return 0.0
    k = 2.0 / (period + 1)
    ema = sum(series[:period]) / period
    for x in series[period:]:
        ema = x * k + ema * (1.0 - k)
    return ema


def _adx(bars: list[dict[str, Any]], period: int = 14) -> float:
    """Wilder's ADX computed from OHLC bars. Returns 0 when we don't have enough
    history for the smoothing to stabilize (need > 2 * period bars).
    """
    if len(bars) < period * 2 + 1:
        return 0.0

    trs: list[float] = []
    plus_dms: list[float] = []
    minus_dms: list[float] = []
    for i in range(1, len(bars)):
        prev = bars[i - 1]
        cur = bars[i]
        high = cur["high"]; low = cur["low"]
        prev_close = prev["close"]; prev_high = prev["high"]; prev_low = prev["low"]

        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - prev_high
        down_move = prev_low - low

        plus_dm = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0) else 0.0

        trs.append(tr)
        plus_dms.append(plus_dm)
        minus_dms.append(minus_dm)

    # Wilder smoothing: seed with sum of first `period`, then smoothed = smoothed - smoothed/period + new
    atr = sum(trs[:period])
    plus_sm = sum(plus_dms[:period])
    minus_sm = sum(minus_dms[:period])

    dxs: list[float] = []
    for i in range(period, len(trs)):
        atr = atr - (atr / period) + trs[i]
        plus_sm = plus_sm - (plus_sm / period) + plus_dms[i]
        minus_sm = minus_sm - (minus_sm / period) + minus_dms[i]
        if atr <= 0:
            continue
        plus_di = 100.0 * plus_sm / atr
        minus_di = 100.0 * minus_sm / atr
        di_sum = plus_di + minus_di
        if di_sum <= 0:
            continue
        dx = 100.0 * abs(plus_di - minus_di) / di_sum
        dxs.append(dx)

    if len(dxs) < period:
        return 0.0

    # ADX = SMA of first `period` DX values, then Wilder-smoothed for the rest
    adx = sum(dxs[:period]) / period
    for x in dxs[period:]:
        adx = (adx * (period - 1) + x) / period
    return adx


def _classify_stack(ema9: float, ema21: float, ema50: float) -> str:
    if ema9 > ema21 > ema50:
        return "bullish"
    if ema9 < ema21 < ema50:
        return "bearish"
    return "mixed"


def _classify_adx(adx: float) -> str:
    if adx >= 25:
        return "trending"
    if adx <= 15:
        return "ranging"
    return "neutral"


def _price_vs_ema50(price: float, ema50: float) -> str:
    # ±0.1% band so we don't flicker when price sits exactly on the line
    if price > ema50 * 1.001:
        return "above"
    if price < ema50 * 0.999:
        return "below"
    return "at"


def _summarize(bars: list[dict[str, Any]]) -> dict[str, Any]:
    if len(bars) < 60:
        return {
            "bars_available": len(bars),
            "ema_stack": "insufficient_data",
            "adx_regime": "insufficient_data",
            "price_vs_ema50": "insufficient_data",
        }
    closes = [b["close"] for b in bars]
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    ema50 = _ema(closes, 50)
    adx = _adx(bars, 14)
    price = closes[-1]
    return {
        "bars_available": len(bars),
        "current_price": round(price, 6),
        "ema9": round(ema9, 6),
        "ema21": round(ema21, 6),
        "ema50": round(ema50, 6),
        "adx14": round(adx, 2),
        "ema_stack": _classify_stack(ema9, ema21, ema50),
        "adx_regime": _classify_adx(adx),
        "price_vs_ema50": _price_vs_ema50(price, ema50),
    }


# ─── Tool ────────────────────────────────────────────────────────────────────

@tool(
    "get_higher_tf_summary",
    "Multi-timeframe trend alignment for an instrument. Aggregates hourly candles on-the-fly into "
    "4H / 1D / 1W bars, computes EMA9 / EMA21 / EMA50 and ADX14 for each, and returns: EMA stack "
    "(bullish|bearish|mixed), ADX regime (trending|ranging|neutral), price vs EMA50 (above|at|below), "
    "and an overall alignment verdict. Use this to check whether higher-TF structure supports the "
    "signal direction before committing. Cheap — uses existing HOUR data, no screenshots.",
    {
        "instrument": str,
    },
)
async def get_higher_tf_summary(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]

    deepest = TF_CONFIG["1W"]["hours_to_fetch"]
    sql = """
        SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume
        FROM historical_candles
        WHERE epic = ? AND resolution = 'HOUR'
        ORDER BY timestamp DESC
    """
    try:
        rows = fetchall(sql, (deepest, instrument))
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}

    if not rows:
        return {"error": "no HOUR candles for this instrument", "instrument": instrument,
                "timeframes": {}, "alignment_verdict": "unknown"}

    rows.reverse()  # chronological for aggregation

    tfs: dict[str, dict[str, Any]] = {}
    for tf_label, cfg in TF_CONFIG.items():
        needed = cfg["hours_to_fetch"]
        tf_rows = rows[-needed:] if len(rows) > needed else rows
        bars = _aggregate_to_tf(tf_rows, tf_label)
        tfs[tf_label] = _summarize(bars)

    # Overall alignment: bullish iff every qualifying TF is bullish; bearish iff every is bearish; else mixed
    qualifying = [tfs[tf]["ema_stack"] for tf in ("4H", "1D", "1W")
                  if tfs[tf]["ema_stack"] in ("bullish", "bearish")]
    if qualifying and all(s == "bullish" for s in qualifying):
        alignment = "bullish"
    elif qualifying and all(s == "bearish" for s in qualifying):
        alignment = "bearish"
    else:
        alignment = "mixed"

    return {
        "instrument": instrument,
        "timeframes": tfs,
        "alignment_verdict": alignment,
        "hour_candles_fetched": len(rows),
    }


__all__ = [
    "get_higher_tf_summary",
    # Re-export helpers for tests
    "_aggregate_to_tf", "_ema", "_adx", "_summarize",
    "_classify_stack", "_classify_adx", "_price_vs_ema50",
]
