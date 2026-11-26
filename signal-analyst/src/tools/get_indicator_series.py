"""Tool: get_indicator_series.

Return the last N values of a named indicator (EMA, RSI, ADX, ATR, MACD, BB)
for an instrument at a given resolution. Lets the agent see how an indicator has
EVOLVED recently — e.g. "has RSI been rising for 5 bars?" — not just its current
value.

Resolutions:
  MINUTE_15 → native query of historical_candles
  HOUR      → native query of historical_candles
  HOUR_4    → aggregated on-the-fly from HOUR (HOUR_4 table is stale)
  DAY       → aggregated on-the-fly from HOUR
  WEEK      → aggregated on-the-fly from HOUR
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall
from .get_higher_tf_summary import _aggregate_to_tf


SUPPORTED_INDICATORS = {
    "EMA9", "EMA21", "EMA50", "RSI14", "ADX14", "ATR14",
    "MACD", "MACD_SIGNAL", "MACD_HIST",
    "BB_UPPER", "BB_MID", "BB_LOWER",
    # Volume-based accumulation/distribution indicators (2026-05-28)
    "OBV",   # On-Balance Volume — cumulative, +vol on up days, -vol on down days
    "NVI",   # Negative Volume Index — tracks "smart money" days (volume falling)
    # PVI/MFI added 2026-06-06 to match the TradingView analyst's toolkit:
    "PVI",   # Positive Volume Index — tracks aggressive participation (volume rising)
    "MFI14", # Money Flow Index — volume-weighted RSI, oscillator 0..100
}

# For each non-native resolution, how many HOUR candles per bar and the target
# minimum of HOUR candles to fetch for a safe compute window.
AGG_HOURS_PER_BAR = {"HOUR_4": 4, "DAY": 24, "WEEK": 168}
AGG_TF_LABEL = {"HOUR_4": "4H", "DAY": "1D", "WEEK": "1W"}


# ─── Helpers (pure, testable) ────────────────────────────────────────────────

def _f(x: Any) -> float:
    if x is None:
        return 0.0
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def _ema_series(values: list[float], period: int) -> list[float | None]:
    """EMA over a series. SMA-seeded at index (period-1). Earlier values are None."""
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1)
    ema = seed
    for i in range(period, len(values)):
        ema = values[i] * k + ema * (1.0 - k)
        out[i] = ema
    return out


def _rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder's RSI over a close series. Returns None until we have `period`+1 values."""
    out: list[float | None] = [None] * len(closes)
    if len(closes) < period + 1:
        return out

    gains = [0.0] * len(closes)
    losses = [0.0] * len(closes)
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains[i] = max(diff, 0.0)
        losses[i] = max(-diff, 0.0)

    avg_gain = sum(gains[1:period + 1]) / period
    avg_loss = sum(losses[1:period + 1]) / period
    if avg_loss == 0:
        out[period] = 100.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - 100.0 / (1.0 + rs)

    for i in range(period + 1, len(closes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - 100.0 / (1.0 + rs)
    return out


def _atr_series(bars: list[dict[str, Any]], period: int = 14) -> list[float | None]:
    """Wilder's ATR over OHLC bars. Bars must have high/low/close."""
    out: list[float | None] = [None] * len(bars)
    if len(bars) < period + 1:
        return out
    trs: list[float] = [0.0]
    for i in range(1, len(bars)):
        h = bars[i]["high"]; lo = bars[i]["low"]; pc = bars[i - 1]["close"]
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    atr = sum(trs[1:period + 1]) / period
    out[period] = atr
    for i in range(period + 1, len(bars)):
        atr = (atr * (period - 1) + trs[i]) / period
        out[i] = atr
    return out


def _adx_series(bars: list[dict[str, Any]], period: int = 14) -> list[float | None]:
    """Wilder's ADX series. Emits None until the second smoothing stabilizes."""
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period * 2 + 1:
        return out

    trs: list[float] = [0.0]
    plus_dms: list[float] = [0.0]
    minus_dms: list[float] = [0.0]
    for i in range(1, n):
        prev = bars[i - 1]; cur = bars[i]
        h = cur["high"]; lo = cur["low"]
        up = h - prev["high"]
        dn = prev["low"] - lo
        plus_dms.append(up if (up > dn and up > 0) else 0.0)
        minus_dms.append(dn if (dn > up and dn > 0) else 0.0)
        trs.append(max(h - lo, abs(h - prev["close"]), abs(lo - prev["close"])))

    atr = sum(trs[1:period + 1])
    psm = sum(plus_dms[1:period + 1])
    msm = sum(minus_dms[1:period + 1])

    dxs: list[tuple[int, float]] = []  # (bar_index, dx)
    for i in range(period + 1, n):
        atr = atr - (atr / period) + trs[i]
        psm = psm - (psm / period) + plus_dms[i]
        msm = msm - (msm / period) + minus_dms[i]
        if atr <= 0:
            continue
        pdi = 100.0 * psm / atr
        mdi = 100.0 * msm / atr
        s = pdi + mdi
        if s <= 0:
            continue
        dxs.append((i, 100.0 * abs(pdi - mdi) / s))

    if len(dxs) < period:
        return out

    # Seed ADX with SMA of first `period` DX values, then Wilder-smoothed
    seed_idx = dxs[period - 1][0]
    adx = sum(d for _, d in dxs[:period]) / period
    out[seed_idx] = adx
    for i in range(period, len(dxs)):
        bar_i, dx = dxs[i]
        adx = (adx * (period - 1) + dx) / period
        out[bar_i] = adx
    return out


def _macd_series(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Return (macd, signal_line, histogram). All three arrays are len(closes)."""
    ema_fast = _ema_series(closes, fast)
    ema_slow = _ema_series(closes, slow)
    macd: list[float | None] = [
        (ef - es) if (ef is not None and es is not None) else None
        for ef, es in zip(ema_fast, ema_slow)
    ]
    # Signal = EMA(signal, MACD) but only over non-None portion
    nn = [(i, v) for i, v in enumerate(macd) if v is not None]
    sig: list[float | None] = [None] * len(closes)
    hist: list[float | None] = [None] * len(closes)
    if len(nn) >= signal:
        values = [v for _, v in nn]
        sig_values = _ema_series(values, signal)
        for (orig_i, _), sv in zip(nn, sig_values):
            sig[orig_i] = sv
    for i in range(len(closes)):
        if macd[i] is not None and sig[i] is not None:
            hist[i] = macd[i] - sig[i]
    return macd, sig, hist


def _obv_series(bars: list[dict[str, Any]]) -> list[float | None]:
    """On-Balance Volume — cumulative. Up day adds volume, down day subtracts.

    Up day  = close[i] > close[i-1]   → OBV[i] = OBV[i-1] + volume[i]
    Down day = close[i] < close[i-1]  → OBV[i] = OBV[i-1] - volume[i]
    Flat day = otherwise              → OBV[i] = OBV[i-1]

    Used to detect price-vs-OBV divergence (price prints HH but OBV doesn't —
    distribution behind the new high). Returns the same length as `bars`;
    OBV starts at 0 on the first bar (no prior reference).
    """
    n = len(bars)
    out: list[float | None] = [None] * n
    if n == 0:
        return out
    obv = 0.0
    out[0] = obv
    for i in range(1, n):
        c = bars[i]["close"]; pc = bars[i - 1]["close"]
        v = bars[i].get("volume", 0.0) or 0.0
        if c > pc:
            obv += v
        elif c < pc:
            obv -= v
        out[i] = obv
    return out


def _nvi_series(bars: list[dict[str, Any]], seed: float = 1000.0) -> list[float | None]:
    """Negative Volume Index — cumulative. Updates only on days when volume FELL
    vs the prior day (the "smart money" days where the move happened with little
    participation). On those days the NVI grows by today's % price change.

    Theory (Fosback): institutions accumulate on quiet days; NVI tracks that flow.

    Seed value is conventional (1000), then percentage-compounded. Returns same
    length as `bars`; first value = seed.
    """
    n = len(bars)
    out: list[float | None] = [None] * n
    if n == 0:
        return out
    nvi = seed
    out[0] = nvi
    for i in range(1, n):
        v = bars[i].get("volume", 0.0) or 0.0
        pv = bars[i - 1].get("volume", 0.0) or 0.0
        pc = bars[i - 1]["close"]
        if v < pv and pc > 0:
            pct = (bars[i]["close"] - pc) / pc
            nvi = nvi * (1.0 + pct)
        out[i] = nvi
    return out


def _pvi_series(bars: list[dict[str, Any]], seed: float = 1000.0) -> list[float | None]:
    """Positive Volume Index — cumulative. Updates only on days when volume ROSE
    vs the prior day (the "crowd / aggressive participation" days). On those
    days PVI grows by today's % price change.

    Theory (Fosback): the public moves on high-volume days; PVI tracks that flow.
    Used in conjunction with NVI:
      PVI rising + NVI rising  → broad-based bullish move
      PVI rising + NVI falling → aggressive buyers (chasing), passive money sitting out
      PVI falling + NVI rising → smart money accumulating quietly, crowd selling
      PVI falling + NVI falling → broad bearish capitulation

    Seed = 1000 (conventional). Returns same length as bars; first value = seed.
    """
    n = len(bars)
    out: list[float | None] = [None] * n
    if n == 0:
        return out
    pvi = seed
    out[0] = pvi
    for i in range(1, n):
        v = bars[i].get("volume", 0.0) or 0.0
        pv = bars[i - 1].get("volume", 0.0) or 0.0
        pc = bars[i - 1]["close"]
        if v > pv and pc > 0:
            pct = (bars[i]["close"] - pc) / pc
            pvi = pvi * (1.0 + pct)
        out[i] = pvi
    return out


def _mfi_series(bars: list[dict[str, Any]], period: int = 14) -> list[float | None]:
    """Money Flow Index — volume-weighted RSI. Oscillator 0..100.

    For each bar i ≥ 1:
      typical_price[i] = (high + low + close) / 3
      raw_money_flow[i] = typical_price[i] * volume[i]
      if typical_price[i] > typical_price[i-1]: positive flow += raw_money_flow[i]
      else if typical_price[i] < typical_price[i-1]: negative flow += raw_money_flow[i]
    MFI[i] = 100 - (100 / (1 + (positive_flow_sum / negative_flow_sum))) over a `period` window.

    >80 = overbought (heavy buying volume into the trend); <20 = oversold.
    Divergence: price makes HH but MFI makes LH → bullish exhaustion / sellers in.
    """
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out
    tps = [(float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0 for b in bars]
    raw_mf = [tps[i] * float(bars[i].get("volume", 0.0) or 0.0) for i in range(n)]
    pos = [0.0] * n
    neg = [0.0] * n
    for i in range(1, n):
        if tps[i] > tps[i - 1]:
            pos[i] = raw_mf[i]
        elif tps[i] < tps[i - 1]:
            neg[i] = raw_mf[i]
    for i in range(period, n):
        psum = sum(pos[i - period + 1:i + 1])
        nsum = sum(neg[i - period + 1:i + 1])
        if nsum <= 0:
            out[i] = 100.0
        else:
            mfr = psum / nsum
            out[i] = 100.0 - (100.0 / (1.0 + mfr))
    return out


def _bollinger_series(closes: list[float], period: int = 20, std_mult: float = 2.0) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Return (upper, mid, lower) Bollinger Bands using SMA + population stddev."""
    n = len(closes)
    upper: list[float | None] = [None] * n
    mid: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    if n < period:
        return upper, mid, lower
    for i in range(period - 1, n):
        window = closes[i - period + 1:i + 1]
        m = sum(window) / period
        var = sum((x - m) ** 2 for x in window) / period
        sd = var ** 0.5
        mid[i] = m
        upper[i] = m + std_mult * sd
        lower[i] = m - std_mult * sd
    return upper, mid, lower


def _compute(indicator: str, bars: list[dict[str, Any]]) -> list[float | None]:
    closes = [b["close"] for b in bars]
    if indicator == "EMA9":
        return _ema_series(closes, 9)
    if indicator == "EMA21":
        return _ema_series(closes, 21)
    if indicator == "EMA50":
        return _ema_series(closes, 50)
    if indicator == "RSI14":
        return _rsi_series(closes, 14)
    if indicator == "ADX14":
        return _adx_series(bars, 14)
    if indicator == "ATR14":
        return _atr_series(bars, 14)
    if indicator == "MACD":
        return _macd_series(closes)[0]
    if indicator == "MACD_SIGNAL":
        return _macd_series(closes)[1]
    if indicator == "MACD_HIST":
        return _macd_series(closes)[2]
    if indicator == "BB_UPPER":
        return _bollinger_series(closes)[0]
    if indicator == "BB_MID":
        return _bollinger_series(closes)[1]
    if indicator == "BB_LOWER":
        return _bollinger_series(closes)[2]
    if indicator == "OBV":
        return _obv_series(bars)
    if indicator == "NVI":
        return _nvi_series(bars)
    if indicator == "PVI":
        return _pvi_series(bars)
    if indicator == "MFI14":
        return _mfi_series(bars, period=14)
    return [None] * len(bars)


def _fetch_bars(instrument: str, resolution: str, hours_to_fetch: int) -> list[dict[str, Any]]:
    """Fetch bars for the given resolution. For native resolutions (MINUTE_15, HOUR)
    we query directly. For aggregated resolutions, we fetch HOUR and aggregate."""
    if resolution in ("HOUR", "MINUTE_15"):
        sql = """
            SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume
            FROM historical_candles
            WHERE epic = ? AND resolution = ?
            ORDER BY timestamp DESC
        """
        rows = fetchall(sql, (hours_to_fetch, instrument, resolution))
        rows.reverse()
        return [
            {"timestamp": r["timestamp"], "open": _f(r["open_price"]),
             "high": _f(r["high_price"]), "low": _f(r["low_price"]),
             "close": _f(r["close_price"]), "volume": _f(r["volume"])}
            for r in rows
        ]

    if resolution in AGG_HOURS_PER_BAR:
        hours_per_bar = AGG_HOURS_PER_BAR[resolution]
        hour_rows = fetchall(
            "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
            "FROM historical_candles WHERE epic = ? AND resolution = 'HOUR' ORDER BY timestamp DESC",
            (hours_to_fetch * hours_per_bar, instrument),
        )
        hour_rows.reverse()
        # _aggregate_to_tf expects raw rows with {timestamp, open_price, ...}
        return _aggregate_to_tf(hour_rows, AGG_TF_LABEL[resolution])

    raise ValueError(f"unsupported resolution: {resolution}")


# ─── Tool ────────────────────────────────────────────────────────────────────

@tool(
    "get_indicator_series",
    "Return the last N values of a named indicator for an instrument at a resolution, so you can "
    "see how it's been TRENDING. Indicators: EMA9, EMA21, EMA50, RSI14, ADX14, ATR14, MACD, "
    "MACD_SIGNAL, MACD_HIST, BB_UPPER, BB_MID, BB_LOWER, OBV (On-Balance Volume), NVI (Negative "
    "Volume Index — passive/smart-money days), PVI (Positive Volume Index — aggressive/crowd "
    "days), MFI14 (Money Flow Index — volume-weighted RSI, 0..100 oscillator). Resolutions: "
    "MINUTE_15, HOUR (native); HOUR_4, DAY, WEEK (aggregated from HOUR on-the-fly). Examples: "
    "'has RSI been climbing the last 5 bars?', 'is MACD histogram shrinking?', 'is OBV diverging "
    "from price (price HH but OBV LH = distribution)?', 'PVI rising while NVI falling = "
    "aggressive buyers chasing, passive money sitting out'.",
    {
        "instrument": str,
        "resolution": str,
        "indicator": str,
        "lookback_bars": int,
    },
)
async def get_indicator_series(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    indicator = args["indicator"].upper()
    lookback = max(1, min(int(args["lookback_bars"]), 200))

    if indicator not in SUPPORTED_INDICATORS:
        return {
            "error": f"unsupported indicator '{indicator}'. Supported: {sorted(SUPPORTED_INDICATORS)}",
            "instrument": instrument, "resolution": resolution, "indicator": indicator,
        }

    # Need enough warm-up bars for the longest indicator path (EMA50 needs 50, MACD 26+9, BB 20)
    # Plus the requested lookback window.
    warmup = 60
    needed_bars = warmup + lookback

    try:
        bars = _fetch_bars(instrument, resolution, needed_bars)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument,
                "resolution": resolution, "indicator": indicator}
    except ValueError as e:
        return {"error": str(e), "instrument": instrument,
                "resolution": resolution, "indicator": indicator}

    if len(bars) < warmup:
        return {
            "instrument": instrument, "resolution": resolution, "indicator": indicator,
            "values": [],
            "note": f"insufficient bars ({len(bars)}) for {indicator} warmup (need {warmup})",
        }

    series = _compute(indicator, bars)

    # Take the tail — last `lookback` values that are not None
    tail_bars = bars[-lookback:]
    tail_series = series[-lookback:]

    values = []
    for b, v in zip(tail_bars, tail_series):
        values.append({
            "timestamp": b["timestamp"].isoformat() if hasattr(b["timestamp"], "isoformat") else str(b["timestamp"]),
            "value": None if v is None else round(v, 6),
        })

    non_null = [x["value"] for x in values if x["value"] is not None]
    trend_note = None
    if len(non_null) >= 3:
        first, last = non_null[0], non_null[-1]
        if last > first * 1.001:
            trend_note = "rising"
        elif last < first * 0.999:
            trend_note = "falling"
        else:
            trend_note = "flat"

    return {
        "instrument": instrument,
        "resolution": resolution,
        "indicator": indicator,
        "lookback_bars": lookback,
        "bars_returned": len(values),
        "trend_over_window": trend_note,
        "first_value": non_null[0] if non_null else None,
        "last_value": non_null[-1] if non_null else None,
        "values": values,
    }


__all__ = [
    "get_indicator_series",
    # Re-export helpers for tests
    "_ema_series", "_rsi_series", "_atr_series", "_adx_series",
    "_macd_series", "_bollinger_series", "_obv_series", "_nvi_series",
    "_pvi_series", "_mfi_series",
    "_compute", "_fetch_bars",
]
