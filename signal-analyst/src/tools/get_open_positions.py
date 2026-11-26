"""Tool: get_open_positions.

Returns currently-open trades across all accounts with their latest P&L
snapshot. Joins `trades` with the most recent `trade_snapshots` row per trade.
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
    "get_open_positions",
    "Return all currently open trades across accounts: instrument, direction, entry, size, "
    "entry time, ML confidence, entry_reason, and the most recent unrealized P&L snapshot. "
    "Use to detect correlated exposure or already-in-position situations.",
    {},
)
async def get_open_positions(args: dict[str, Any]) -> dict[str, Any]:
    # OUTER APPLY gives the latest snapshot per trade; empty if no snapshot exists.
    sql = """
        SELECT
            t.trade_id,
            t.bot_id,
            t.instrument,
            t.direction,
            t.size,
            t.entry_price,
            t.entry_time,
            t.entry_reason,
            t.timeframe,
            t.ml_confidence,
            t.ml_model_version,
            ls.snapshot_time    AS latest_snapshot_time,
            ls.snapshot_price   AS latest_price,
            ls.snapshot_profit_loss AS unrealized_pnl
        FROM trades t
        OUTER APPLY (
            SELECT TOP 1 snapshot_time, snapshot_price, snapshot_profit_loss
            FROM trade_snapshots
            WHERE trade_id = t.trade_id
            ORDER BY snapshot_time DESC
        ) ls
        WHERE t.status = 'OPEN'
        ORDER BY t.entry_time DESC
    """
    try:
        rows = fetchall(sql)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "count": 0, "positions": []}

    positions = []
    for r in rows:
        positions.append({
            "trade_id":          r["trade_id"],
            "bot_id":            r["bot_id"],
            "instrument":        r["instrument"],
            "direction":         r["direction"],
            "size":              _to_float(r["size"]),
            "entry_price":       _to_float(r["entry_price"]),
            "entry_time":        r["entry_time"].isoformat() if r["entry_time"] else None,
            "entry_reason":      r["entry_reason"],
            "timeframe":         r["timeframe"],
            "ml_confidence":     _to_float(r["ml_confidence"]),
            "ml_model_version":  r["ml_model_version"],
            "latest_snapshot_time": r["latest_snapshot_time"].isoformat() if r["latest_snapshot_time"] else None,
            "latest_price":      _to_float(r["latest_price"]),
            "unrealized_pnl_usd": _to_float(r["unrealized_pnl"]),
        })

    total_unrealized = sum(
        (p["unrealized_pnl_usd"] or 0.0) for p in positions
    )
    return {
        "count": len(positions),
        "total_unrealized_pnl_usd": round(total_unrealized, 4),
        "positions": positions,
    }


__all__ = ["get_open_positions"]
