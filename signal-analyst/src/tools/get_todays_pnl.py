"""Tool: get_todays_pnl.

Returns today's realized P&L (from closed trades) + unrealized P&L (from latest
snapshot of open trades), plus a trade count and win rate. "Today" is anchored
on UTC date.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ._sdk import tool

from ..db import DbUnavailable, fetchall, fetchone


def _to_float(x: Any) -> float | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


@tool(
    "get_todays_pnl",
    "Return today's realized + unrealized P&L across all accounts, trade count, and win rate. "
    "Use to detect a drawdown day (defensive bias warranted) or a great day (bank-it bias).",
    {},
)
async def get_todays_pnl(args: dict[str, Any]) -> dict[str, Any]:
    # Realized: SUM(profit_loss) for trades closed since UTC midnight today.
    realized_sql = """
        SELECT
            COUNT(*)              AS trade_count,
            SUM(profit_loss)      AS realized_total,
            SUM(CASE WHEN profit_loss > 0 THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN profit_loss < 0 THEN 1 ELSE 0 END) AS losses
        FROM trades
        WHERE status = 'CLOSED'
          AND exit_time >= CAST(CAST(SYSUTCDATETIME() AS DATE) AS DATETIME2)
    """
    # Unrealized: SUM of latest-snapshot P&L for currently-OPEN trades.
    unrealized_sql = """
        SELECT ISNULL(SUM(ls.snapshot_profit_loss), 0) AS unrealized
        FROM trades t
        OUTER APPLY (
            SELECT TOP 1 snapshot_profit_loss
            FROM trade_snapshots WHERE trade_id = t.trade_id
            ORDER BY snapshot_time DESC
        ) ls
        WHERE t.status = 'OPEN'
    """
    try:
        r = fetchone(realized_sql) or {}
        u = fetchone(unrealized_sql) or {}
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}"}

    trade_count = int(r.get("trade_count") or 0)
    realized = _to_float(r.get("realized_total")) or 0.0
    wins = int(r.get("wins") or 0)
    losses = int(r.get("losses") or 0)
    unrealized = _to_float(u.get("unrealized")) or 0.0

    from datetime import datetime, timezone
    return {
        "date_utc": datetime.now(timezone.utc).date().isoformat(),
        "realized_pnl_usd": round(realized, 4),
        "unrealized_pnl_usd": round(unrealized, 4),
        "total_pnl_usd": round(realized + unrealized, 4),
        "trades_closed_today": trade_count,
        "wins_today": wins,
        "losses_today": losses,
        "win_rate_today": round(wins / trade_count, 3) if trade_count else 0.0,
    }


__all__ = ["get_todays_pnl"]
