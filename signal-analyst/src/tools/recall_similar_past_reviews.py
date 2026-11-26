"""Tool: recall_similar_past_reviews.

RAG-lite over the analyst_reviews table. Given a signal's features (instrument,
direction, strategy, event_type, optional tags), returns the N most similar past
reviews with their verdicts AND — when the nightly backfill job has joined them
back to `trades` — the actual trade outcome (matched_trade_id / trade_outcome /
pnl_usd). Backfill runs via claude-sdk-agent-backfill.service at 20:00 UTC daily
(see src/jobs/backfill_outcomes.py).
"""

from __future__ import annotations

import json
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


def _loads_or_none(s: Any) -> Any:
    if not s:
        return None
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return None


@tool(
    "recall_similar_past_reviews",
    "Return the N most similar past analyst reviews for a signal, with each review's verdict, "
    "reasoning, and (when the trade has closed and been back-filled) its actual outcome. Rank "
    "priority: same instrument + direction, then same strategy, then recency. Use this FIRST "
    "in your review when you want historical context — cheap and diagnostic.",
    {
        "instrument": str,
        "direction": str,
        "strategy": str,
        "event_type": str,  # optional — pass empty string to skip filtering by event
        "limit": int,
    },
)
async def recall_similar_past_reviews(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    direction = args["direction"]
    strategy = args["strategy"]
    event_type = (args.get("event_type") or "").strip()
    limit = max(1, min(int(args.get("limit") or 5), 20))

    # Build a WHERE clause — same instrument + direction always, plus strategy
    # if we have any, and event_type if specified.
    where = ["instrument = ?", "direction = ?"]
    params: list[Any] = [instrument, direction]
    if strategy:
        where.append("strategy = ?")
        params.append(strategy)

    sql = f"""
        SELECT TOP (?)
            review_id, strategy, instrument, direction,
            entry_price, position_size, triggered_at,
            verdict, verdict_confidence, reasoning,
            red_flags, green_flags, tags,
            matched_trade_id, trade_outcome, pnl_usd, outcome_written_at,
            created_at, fail_open
        FROM analyst_reviews
        WHERE {' AND '.join(where)}
        ORDER BY created_at DESC
    """
    params.insert(0, limit)  # TOP (?) is first

    try:
        rows = fetchall(sql, tuple(params))
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument,
                "direction": direction, "reviews": []}

    # If event_type was requested, filter post-hoc on tags (not indexed)
    def matches_event(r: dict[str, Any]) -> bool:
        if not event_type:
            return True
        tags = _loads_or_none(r.get("tags")) or []
        return event_type in tags

    reviews = []
    for r in rows:
        if not matches_event(r):
            continue
        reviews.append({
            "review_id":         r["review_id"],
            "strategy":          r["strategy"],
            "instrument":        r["instrument"],
            "direction":         r["direction"],
            "entry_price":       _to_float(r["entry_price"]),
            "position_size":     _to_float(r["position_size"]),
            "triggered_at":      r["triggered_at"].isoformat() if r["triggered_at"] else None,
            "verdict":           r["verdict"],
            "verdict_confidence": _to_float(r["verdict_confidence"]),
            "reasoning":         r["reasoning"],
            "red_flags":         _loads_or_none(r["red_flags"]) or [],
            "green_flags":       _loads_or_none(r["green_flags"]) or [],
            "tags":              _loads_or_none(r["tags"]) or [],
            "matched_trade_id":  r["matched_trade_id"],
            "trade_outcome":     r["trade_outcome"],
            "pnl_usd":           _to_float(r["pnl_usd"]),
            "outcome_written_at": r["outcome_written_at"].isoformat() if r["outcome_written_at"] else None,
            "created_at":        r["created_at"].isoformat() if r["created_at"] else None,
            "fail_open":         bool(r["fail_open"]),
        })

    return {
        "instrument":   instrument,
        "direction":    direction,
        "strategy":     strategy,
        "event_type_filter": event_type or None,
        "count":        len(reviews),
        "reviews":      reviews,
    }


__all__ = ["recall_similar_past_reviews"]
