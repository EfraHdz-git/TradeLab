"""Cross-fire continuity queries for the strategist prompt.

Three short lists injected into the prompt's history block:
  - recent_scheduled_runs: the last few strategist fires
  - recent_exit_reviews:   the last few exit verdicts
  - recent_closed_trades:  the last few closed trades

All three are filtered by instrument so the agent sees its OWN history,
not other instruments' history mixed in.
"""

from __future__ import annotations

import logging
from typing import Any

from ...db import fetchall


log = logging.getLogger("experimental.recent_history")


def fetch_recent_runs(instrument: str, limit: int = 4) -> list[dict[str, Any]]:
    """Most recent strategist fires for this instrument."""
    try:
        rows = fetchall(
            "SELECT TOP (?) ran_at, action, direction, setup_type, confidence, reasoning "
            "FROM experimental_scheduled_runs "
            "WHERE instrument = ? "
            "ORDER BY ran_at DESC",
            (limit, instrument),
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("could not fetch recent runs: %s", e)
        return []


def fetch_recent_exit_reviews(instrument: str, limit: int = 3) -> list[dict[str, Any]]:
    """Most recent exit reviews, joined with trade direction for context."""
    try:
        rows = fetchall(
            "SELECT TOP (?) r.reviewed_at, r.decision, r.reasoning, r.unrealized_pl, t.direction "
            "FROM experimental_exit_reviews r "
            "JOIN experimental_trades t ON t.trade_id = r.trade_id "
            "WHERE t.instrument = ? "
            "ORDER BY r.reviewed_at DESC",
            (limit, instrument),
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("could not fetch recent exit reviews: %s", e)
        return []


def fetch_recent_closed_trades(instrument: str, limit: int = 3) -> list[dict[str, Any]]:
    """Most recent CLOSED trades for this instrument."""
    try:
        rows = fetchall(
            "SELECT TOP (?) trade_id, direction, entry_price, exit_price, "
            "       exit_reason, profit_loss, "
            "       CONVERT(varchar, closed_at, 120) AS closed_at "
            "FROM experimental_trades "
            "WHERE status = 'CLOSED' AND instrument = ? "
            "ORDER BY closed_at DESC",
            (limit, instrument),
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("could not fetch recent closes: %s", e)
        return []
