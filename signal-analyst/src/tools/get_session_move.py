"""Tool: get_session_move.

How far price has moved since the current UTC trading day's open, in raw %
and in daily-ATR(14) units. Anchors the agent's "am I chasing an extended
day?" reasoning — a 1.5+ daily-ATR move in the signal direction on a
trend-continuation pattern is late-cycle territory.

Session boundary used: 00:00 UTC (calendar day). For CFDs the broker-day
boundary is technically 22:00 UTC, but UTC midnight is consistent across
all our instruments and aligns with how most quote screens display
"today's change %." A few hours' difference at the boundary is immaterial
for a stretched-day signal.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


@tool(
    "get_session_move",
    "Return how far price has moved since 00:00 UTC today on this instrument: "
    "session_open, current_price, pct_change_since_open, daily_atr_14, "
    "move_in_daily_atr (signed), and a classification (NORMAL / STRETCHED / EXTREME). "
    "Mandatory call on every review — cheap and answers 'am I chasing an extended day?' "
    "in one read. Cross-instrument comparable via daily-ATR units.",
    {
        "instrument": str,
    },
)
async def get_session_move(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]

    # 1) Latest HOUR close = current price
    sql_now = """
        SELECT TOP 1 [timestamp], close_price
        FROM historical_candles
        WHERE epic = ? AND resolution = 'HOUR'
        ORDER BY [timestamp] DESC
    """
    try:
        cur_rows = fetchall(sql_now, (instrument,))
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}
    if not cur_rows:
        return {"error": "no_hour_data", "instrument": instrument}

    now_ts = cur_rows[0]["timestamp"]
    current_price = _to_float(cur_rows[0]["close_price"])
    if now_ts and now_ts.tzinfo is None:
        now_ts = now_ts.replace(tzinfo=timezone.utc)

    # 2) Session open = open of the HOUR candle at-or-after most recent 00:00 UTC
    session_start = now_ts.replace(hour=0, minute=0, second=0, microsecond=0)

    sql_open = """
        SELECT TOP 1 [timestamp], open_price
        FROM historical_candles
        WHERE epic = ? AND resolution = 'HOUR' AND [timestamp] >= ?
        ORDER BY [timestamp] ASC
    """
    open_rows = fetchall(sql_open, (instrument, session_start))
    if not open_rows:
        return {
            "instrument":         instrument,
            "current_price":      current_price,
            "session_start_utc":  session_start.isoformat(),
            "error":              "no_session_open_yet",
            "note":               "No HOUR candle on or after today's 00:00 UTC — instrument may be pre-session or weekend.",
        }

    session_open = _to_float(open_rows[0]["open_price"])
    session_open_ts = open_rows[0]["timestamp"]
    if session_open_ts and session_open_ts.tzinfo is None:
        session_open_ts = session_open_ts.replace(tzinfo=timezone.utc)

    if not session_open or session_open <= 0 or current_price is None:
        return {"error": "invalid_prices", "instrument": instrument}

    pct_change = (current_price - session_open) / session_open * 100

    # 3) Daily ATR(14) — aggregate from HOUR. Pull last ~16 days of HOUR bars.
    sql_hour = """
        SELECT TOP 400 [timestamp], open_price, high_price, low_price, close_price
        FROM historical_candles
        WHERE epic = ? AND resolution = 'HOUR'
        ORDER BY [timestamp] DESC
    """
    rows = list(reversed(fetchall(sql_hour, (instrument,))))

    day_buckets: dict[Any, list[Any]] = defaultdict(list)
    for r in rows:
        ts = r["timestamp"]
        if ts and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        day_buckets[ts.date()].append(r)

    days = []
    for date in sorted(day_buckets.keys()):
        bars = day_buckets[date]
        days.append({
            "date":  date,
            "open":  _to_float(bars[0]["open_price"]),
            "high":  max(_to_float(b["high_price"]) for b in bars),
            "low":   min(_to_float(b["low_price"]) for b in bars),
            "close": _to_float(bars[-1]["close_price"]),
        })

    # Exclude today (still forming) so ATR reflects completed sessions
    today = now_ts.date()
    complete = [d for d in days if d["date"] != today]

    daily_atr: float | None = None
    move_in_atr: float | None = None
    note: str | None = None

    if len(complete) < 15:
        note = f"insufficient daily history for ATR(14): only {len(complete)} complete days"
    else:
        last15 = complete[-15:]
        trs = []
        for i in range(1, len(last15)):
            h, lo, prev_c = last15[i]["high"], last15[i]["low"], last15[i - 1]["close"]
            trs.append(max(h - lo, abs(h - prev_c), abs(lo - prev_c)))
        daily_atr = sum(trs) / len(trs)
        if daily_atr > 0:
            move_in_atr = (current_price - session_open) / daily_atr

    if move_in_atr is None:
        classification = "UNKNOWN"
    elif abs(move_in_atr) >= 2.0:
        classification = "EXTREME"
    elif abs(move_in_atr) >= 1.0:
        classification = "STRETCHED"
    else:
        classification = "NORMAL"

    summary_text = (
        f"{instrument} {pct_change:+.2f}% since 00:00 UTC "
        f"({(move_in_atr if move_in_atr is not None else 0):+.2f} daily ATR; "
        f"daily ATR ≈ {(daily_atr/session_open*100 if daily_atr else 0):.2f}% of price). "
        f"Classification: {classification}."
    )
    if note:
        summary_text += f" Note: {note}"

    return {
        "instrument":             instrument,
        "session_open_utc":       session_open_ts.isoformat() if session_open_ts else None,
        "current_price_ts_utc":   now_ts.isoformat() if now_ts else None,
        "session_open":           round(session_open, 5),
        "current_price":          round(current_price, 5),
        "pct_change_since_open":  round(pct_change, 3),
        "daily_atr_14":           round(daily_atr, 5) if daily_atr is not None else None,
        "daily_atr_pct_of_price": round(daily_atr / session_open * 100, 3) if daily_atr is not None else None,
        "move_in_daily_atr":      round(move_in_atr, 2) if move_in_atr is not None else None,
        "classification":         classification,
        "summary_text":           summary_text,
    }


__all__ = ["get_session_move"]
