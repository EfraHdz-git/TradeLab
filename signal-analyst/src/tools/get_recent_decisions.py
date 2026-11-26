"""Tool: get_recent_decisions.

Anti-flip-flop guard. Returns the last N hours of analyst decisions on the
SAME instrument (both directions) joined to trade outcomes, and explicitly
flags the dangerous case where the analyst is about to ALLOW a direction
opposite to one it just won on hours earlier.

Mandatory call at the start of every review (per CLAUDE.md). The agent
must address the `anti_flip_analysis` block in its reasoning and BLOCK
when `auto_pass_recommended` is true.

Failure mode this guards against: 2026-05-05 SILVER. Agent ALLOWED a BUY
at 06:08 (won +$285 at TP 73.39 by 07:04), then ALLOWED a SELL at 11:03
at 73.55 — 4 ticks above the prior win's exit, with 1W bullish stack
unchanged. SELL stopped out -$220. The two reviews directly contradicted
each other on whether 1W bullish was supportive or merely-acceptable
opposition. Net day: -$99 from a coin-flip the agent voluntarily took.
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


def _latest_close(instrument: str) -> float | None:
    """Latest HOUR close from historical_candles. Returns None if unavailable."""
    sql = """
        SELECT TOP 1 close_price
        FROM historical_candles
        WHERE epic = ? AND resolution = 'HOUR'
        ORDER BY [timestamp] DESC
    """
    try:
        rows = fetchall(sql, (instrument,))
    except DbUnavailable:
        return None
    if not rows:
        return None
    return _to_float(rows[0]["close_price"])


@tool(
    "get_recent_decisions",
    "Anti-flip-flop guard. Returns last N hours of analyst decisions on this instrument "
    "(both directions) with each trade's outcome, and explicitly flags the dangerous case "
    "where you're about to ALLOW the opposite of a recent winning direction. "
    "MANDATORY call at the start of every review. If the response sets "
    "`auto_pass_recommended: true`, you MUST BLOCK and cite the anti-flip rule.",
    {
        "instrument": str,
        "current_direction": str,   # the direction being reviewed NOW ("BUY" or "SELL")
        "current_price": float,     # signal's entry_price; pass 0 to auto-fetch latest HOUR close
        "lookback_hours": int,      # how far back to look (default 12, max 48)
    },
)
async def get_recent_decisions(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    current_direction = (args.get("current_direction") or "").upper()
    current_price = _to_float(args.get("current_price")) or 0.0
    lookback_hours = max(1, min(int(args.get("lookback_hours") or 12), 48))

    if current_direction not in ("BUY", "SELL"):
        return {
            "error": f"invalid current_direction: {current_direction!r} (expected 'BUY' or 'SELL')",
            "instrument": instrument,
            "decisions": [],
        }

    # Auto-fetch current price if caller passed 0/None — important so the agent
    # can call this without first calling fetch_historical_candles.
    if current_price <= 0:
        latest = _latest_close(instrument)
        if latest is not None:
            current_price = latest

    sql = """
        SELECT
            r.review_id, r.created_at, r.direction, r.verdict, r.verdict_confidence,
            r.entry_price AS signal_entry_price, r.matched_trade_id, r.trade_outcome,
            r.pnl_usd, r.reasoning,
            t.entry_price AS actual_entry, t.exit_price, t.exit_time, t.profit_loss,
            t.exit_reason, t.status AS trade_status
        FROM analyst_reviews r
        LEFT JOIN trades t ON r.matched_trade_id = t.trade_id
        WHERE r.instrument = ?
          AND r.created_at >= DATEADD(hour, -?, SYSUTCDATETIME())
        ORDER BY r.created_at DESC
    """

    try:
        rows = fetchall(sql, (instrument, lookback_hours))
    except DbUnavailable as e:
        return {
            "error": f"db_unavailable: {e}",
            "instrument": instrument,
            "decisions": [],
        }

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    opposite = "SELL" if current_direction == "BUY" else "BUY"

    decisions: list[dict[str, Any]] = []
    most_recent_opposite_allow: dict[str, Any] | None = None

    for r in rows:
        created_at = r["created_at"]
        # SQL Server datetime2 → datetime; ensure tz-aware
        if created_at and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        hours_ago = round((now - created_at).total_seconds() / 3600.0, 2) if created_at else None

        d = {
            "review_id":       r["review_id"],
            "created_at":      created_at.isoformat() if created_at else None,
            "hours_ago":       hours_ago,
            "direction":       r["direction"],
            "verdict":         r["verdict"],
            "confidence":      _to_float(r["verdict_confidence"]),
            "signal_entry_price": _to_float(r["signal_entry_price"]),
            "trade_outcome":   r["trade_outcome"],
            "actual_entry":    _to_float(r["actual_entry"]),
            "exit_price":      _to_float(r["exit_price"]),
            "exit_time":       r["exit_time"].isoformat() if r["exit_time"] else None,
            "pnl_usd":         _to_float(r["pnl_usd"]) if r["pnl_usd"] is not None else _to_float(r["profit_loss"]),
            "exit_reason":     r["exit_reason"],
            "trade_status":    r["trade_status"],
            "reasoning":       (r["reasoning"] or "")[:300],
        }
        decisions.append(d)

        if (most_recent_opposite_allow is None
                and d["direction"] == opposite
                and d["verdict"] == "ALLOW"):
            most_recent_opposite_allow = d

    # ─── Anti-flip analysis ──────────────────────────────────────────
    anti_flip: dict[str, Any] = {
        "current_direction": current_direction,
        "current_price": current_price if current_price > 0 else None,
        "has_recent_opposite_allow": most_recent_opposite_allow is not None,
        "most_recent_opposite": None,
        "is_recent_win_flip": False,
        "retracement_pct_of_prior_move": None,
        "auto_pass_recommended": False,
        "auto_pass_reason": None,
        "soft_warning": None,
    }

    if most_recent_opposite_allow:
        mr = most_recent_opposite_allow
        anti_flip["most_recent_opposite"] = {
            "review_id":     mr["review_id"],
            "direction":     mr["direction"],
            "hours_ago":     mr["hours_ago"],
            "trade_outcome": mr["trade_outcome"],
            "actual_entry":  mr["actual_entry"],
            "exit_price":    mr["exit_price"],
            "pnl_usd":       mr["pnl_usd"],
            "exit_reason":   mr["exit_reason"],
        }

        # Soft warning: any opposite-direction ALLOW within window, regardless of outcome.
        anti_flip["soft_warning"] = (
            f"You ALLOWED a {mr['direction']} trade {mr['hours_ago']:.1f}h ago on this instrument "
            f"(outcome: {mr['trade_outcome'] or 'OPEN'}). You MUST address in your reasoning why "
            f"your prior {mr['direction']} thesis no longer holds before allowing the opposite "
            f"{current_direction} now. If you cannot construct a coherent reason that wouldn't "
            f"have prevented your prior decision, BLOCK."
        )

        # Hard auto-pass: prior opposite WON via TP within last 6h AND price has not
        # retraced ≥50% of that move. This catches "I called the bottom right, took
        # profit, now I'm shorting into the same move I just validated."
        is_win = mr["trade_outcome"] == "WIN"
        is_tp_hit = (mr["exit_reason"] or "") == "take_profit_hit"
        within_6h = (mr["hours_ago"] or 999) <= 6.0

        if is_win and is_tp_hit and within_6h:
            anti_flip["is_recent_win_flip"] = True

            entry = mr["actual_entry"]
            exit_p = mr["exit_price"]
            move = None
            retr_pct: float | None = None

            if entry is not None and exit_p is not None and current_price > 0:
                if mr["direction"] == "BUY":
                    # BUY won: exit > entry. Retracement = (exit - now) / (exit - entry).
                    move = exit_p - entry
                    retr_pct = ((exit_p - current_price) / move * 100.0) if move > 0 else None
                else:
                    # SELL won: exit < entry. Retracement = (now - exit) / (entry - exit).
                    move = entry - exit_p
                    retr_pct = ((current_price - exit_p) / move * 100.0) if move > 0 else None

            if retr_pct is not None:
                retr_pct = round(retr_pct, 1)
                anti_flip["retracement_pct_of_prior_move"] = retr_pct
                if retr_pct < 50.0:
                    anti_flip["auto_pass_recommended"] = True
                    anti_flip["auto_pass_reason"] = (
                        f"HARD ANTI-FLIP RULE: prior {mr['direction']} trade WON +${mr['pnl_usd']:.2f} "
                        f"at TP (exit {exit_p}) just {mr['hours_ago']:.1f}h ago. Current price "
                        f"{current_price} has retraced only {retr_pct}% of that move — well below the "
                        f"50% threshold. Allowing the opposite {current_direction} here is shorting "
                        f"into the same move you just took profit on. BLOCK."
                    )
            else:
                # Can't compute retracement (missing prices) — still flag, but as soft.
                anti_flip["auto_pass_reason"] = (
                    f"Prior {mr['direction']} trade WON via TP {mr['hours_ago']:.1f}h ago — retracement "
                    f"could not be computed (missing prices). Treat as strong red flag; BLOCK unless "
                    f"you can articulate why the move that just paid you is now reversing."
                )
                anti_flip["auto_pass_recommended"] = True  # err on the side of blocking when uncertain

    return {
        "instrument":        instrument,
        "lookback_hours":    lookback_hours,
        "count":             len(decisions),
        "decisions":         decisions,
        "anti_flip_analysis": anti_flip,
    }


__all__ = ["get_recent_decisions"]
