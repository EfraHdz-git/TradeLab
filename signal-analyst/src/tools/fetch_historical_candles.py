"""Tool: fetch_historical_candles.

Reads the last N OHLCV candles for an instrument/resolution from TradeLab's
`historical_candles` table. Columns: `epic`, `resolution`, `timestamp`,
`open_price`, `high_price`, `low_price`, `close_price`, `volume`.

TradeLab-Backend only keeps MINUTE_15 and HOUR rows fresh (it needs them for ML
predictions). HOUR_4 / DAY / WEEK rows in `historical_candles` are stale / not
maintained — so for those resolutions we aggregate from HOUR on the fly using
the same session-aligned bucketing as `get_higher_tf_summary`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall
from .get_higher_tf_summary import _aggregate_to_tf

VALID_RESOLUTIONS = {"MINUTE_15", "HOUR", "HOUR_4", "DAY", "WEEK"}
NATIVE_RESOLUTIONS = {"MINUTE_15", "HOUR"}
AGG_TF_LABEL = {"HOUR_4": "4H", "DAY": "1D", "WEEK": "1W"}
AGG_HOURS_PER_BAR = {"HOUR_4": 4, "DAY": 24, "WEEK": 168}


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


@tool(
    "fetch_historical_candles",
    "Fetch the last N OHLCV candles for an instrument at a given resolution. "
    "Resolution must be one of: MINUTE_15, HOUR, HOUR_4, DAY, WEEK. "
    "HOUR_4/DAY/WEEK are aggregated from HOUR on the fly (the pre-aggregated "
    "rows in historical_candles are stale — don't bypass this tool). "
    "Returns bars ordered oldest→newest so trend reasoning reads naturally.",
    {
        "instrument": str,
        "resolution": str,
        "lookback_bars": int,
    },
)
async def fetch_historical_candles(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    lookback = max(1, min(int(args["lookback_bars"]), 500))

    if resolution not in VALID_RESOLUTIONS:
        return {"error": f"invalid_resolution: {resolution!r}",
                "valid_resolutions": sorted(VALID_RESOLUTIONS)}

    try:
        if resolution in NATIVE_RESOLUTIONS:
            rows = fetchall(
                "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
                "FROM historical_candles WHERE epic = ? AND resolution = ? ORDER BY timestamp DESC",
                (lookback, instrument, resolution),
            )
            rows.reverse()  # oldest first
            bars = [
                {
                    "timestamp": r["timestamp"].isoformat() if r["timestamp"] else None,
                    "open":  _to_float(r["open_price"]),
                    "high":  _to_float(r["high_price"]),
                    "low":   _to_float(r["low_price"]),
                    "close": _to_float(r["close_price"]),
                    "volume": _to_float(r["volume"]),
                }
                for r in rows
            ]
        else:
            # Aggregate from HOUR. Pull enough HOUR rows to cover `lookback` target
            # bars plus one bar of slack on each end.
            hpb = AGG_HOURS_PER_BAR[resolution]
            hour_rows = fetchall(
                "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
                "FROM historical_candles WHERE epic = ? AND resolution = 'HOUR' ORDER BY timestamp DESC",
                (lookback * hpb + hpb * 2, instrument),
            )
            hour_rows.reverse()
            agg = _aggregate_to_tf(hour_rows, AGG_TF_LABEL[resolution])
            agg = agg[-lookback:] if len(agg) > lookback else agg
            bars = [
                {
                    "timestamp": b["timestamp"].isoformat() if b.get("timestamp") else None,
                    "open":  b["open"],
                    "high":  b["high"],
                    "low":   b["low"],
                    "close": b["close"],
                    "volume": b["volume"],
                }
                for b in agg
            ]
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument,
                "resolution": resolution, "bars": []}

    return {
        "instrument": instrument,
        "resolution": resolution,
        "count": len(bars),
        "bars": bars,
    }


__all__ = ["fetch_historical_candles"]
