"""Tool: get_recent_trade_outcomes.

Returns recent CLOSED trades for an instrument with win/loss outcomes.
Helps the analyst spot cold streaks or repeat-failure patterns at a price zone.
"""

from __future__ import annotations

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
    "get_recent_trade_outcomes",
    "Return recent CLOSED trades for an instrument (last N days) with per-trade P&L and exit "
    "reason. Use to detect cold streaks or patterns of loss in the current price zone.",
    {
        "instrument": str,
        "days": int,
    },
)
async def get_recent_trade_outcomes(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    days = max(1, min(int(args["days"]), 90))

    sql = """
        SELECT TOP 50
            trade_id, direction, entry_price, exit_price, entry_time, exit_time,
            profit_loss, profit_loss_percentage, exit_reason, entry_reason,
            ml_confidence, timeframe
        FROM trades
        WHERE instrument = ? AND status = 'CLOSED'
          AND exit_time >= DATEADD(day, -?, SYSUTCDATETIME())
        ORDER BY exit_time DESC
    """
    try:
        rows = fetchall(sql, (instrument, days))
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument,
                "window_days": days, "trades": []}

    trades = []
    wins = 0
    losses = 0
    net_pnl = 0.0
    for r in rows:
        pnl = _to_float(r["profit_loss"]) or 0.0
        if pnl > 0:
            wins += 1
        elif pnl < 0:
            losses += 1
        net_pnl += pnl
        trades.append({
            "trade_id":    r["trade_id"],
            "direction":   r["direction"],
            "entry":       _to_float(r["entry_price"]),
            "exit":        _to_float(r["exit_price"]),
            "pnl_usd":     pnl,
            "pnl_pct":     _to_float(r["profit_loss_percentage"]),
            "entry_time":  r["entry_time"].isoformat() if r["entry_time"] else None,
            "exit_time":   r["exit_time"].isoformat() if r["exit_time"] else None,
            "exit_reason": r["exit_reason"],
            "entry_reason": r["entry_reason"],
            "ml_confidence": _to_float(r["ml_confidence"]),
            "timeframe":   r["timeframe"],
        })

    return {
        "instrument": instrument,
        "window_days": days,
        "count": len(trades),
        "wins": wins,
        "losses": losses,
        "breakevens": len(trades) - wins - losses,
        "net_pnl_usd": round(net_pnl, 4),
        "win_rate": round(wins / len(trades), 3) if trades else 0.0,
        "trades": trades,
    }


__all__ = ["get_recent_trade_outcomes"]
