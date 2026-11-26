"""Watch-trigger lifecycle: load, evaluate-result recording, status transitions.

All functions take `instrument` and (where applicable) `trade_id` explicitly —
no module-level state, no NG-specific assumptions. Caller-supplied filtering
keeps the SQL simple and lets the watcher / strategist share the same code.

Status state machine:
  ACTIVE → MATCHED  (a trigger's conditions evaluated true; trade placed/closed)
         → CANCELLED (sibling matched first, or broker rejected, or trade closed)
         → REPLACED  (newer strategist fire wrote a fresh set)
         → EXPIRED   (expires_at < now without matching)
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from ...db import execute, fetchall


log = logging.getLogger("experimental.triggers")


# ─── Load ─────────────────────────────────────────────────────────────────────

_BASE_SELECT = (
    "SELECT trigger_id, parent_run_id, expires_at, name, side, setup_type, "
    "       confidence, conditions_json, trade_size, trade_stop_price, "
    "       trade_take_profit, trade_take_profit_2, reasoning, trigger_kind, "
    "       trade_id, close_reason "
    "FROM experimental_watch_triggers "
)


def load_active_entry_triggers(instrument: str) -> list[dict[str, Any]]:
    """ENTRY triggers for the instrument, ordered by confidence desc then age."""
    rows = fetchall(
        _BASE_SELECT
        + "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'ENTRY' "
        + "  AND expires_at > SYSUTCDATETIME() "
        + "ORDER BY confidence DESC, created_at ASC",
        (instrument,),
    )
    return _hydrate(rows)


def load_active_exit_triggers(instrument: str, trade_id: str) -> list[dict[str, Any]]:
    """EXIT triggers tied to a specific open trade, oldest-first."""
    rows = fetchall(
        _BASE_SELECT
        + "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'EXIT' "
        + "  AND trade_id = ? AND expires_at > SYSUTCDATETIME() "
        + "ORDER BY created_at ASC",
        (instrument, trade_id),
    )
    return _hydrate(rows)


def _hydrate(rows: list[Any]) -> list[dict[str, Any]]:
    """Parse conditions_json into a list and merge it back as `conditions`."""
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            conds = json.loads(r["conditions_json"]) if r["conditions_json"] else []
        except Exception as e:
            log.warning("trigger %s has malformed conditions_json: %s", r["trigger_id"], e)
            conds = []
        out.append({**r, "conditions": conds})
    return out


# ─── Status transitions ───────────────────────────────────────────────────────

def record_eval(trigger_id: str, results: list[dict[str, Any]]) -> None:
    """Persist per-condition eval debug to the trigger row for auditability."""
    try:
        execute(
            "UPDATE experimental_watch_triggers "
            "SET last_eval_at = SYSUTCDATETIME(), last_eval_result = ? "
            "WHERE trigger_id = ?",
            (json.dumps(results)[:3500], trigger_id),
        )
    except Exception as e:
        log.warning("record_eval failed for %s: %s", trigger_id, e)


def mark_matched(trigger_id: str, matched_trade_id: str) -> None:
    try:
        execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'MATCHED', matched_at = SYSUTCDATETIME(), matched_trade_id = ? "
            "WHERE trigger_id = ?",
            (matched_trade_id, trigger_id),
        )
    except Exception as e:
        log.warning("mark_matched failed for %s: %s", trigger_id, e)


def cancel_siblings(parent_run_id: str, except_trigger_id: str, reason: str) -> int:
    """When one trigger fires, cancel ALL other ACTIVE triggers from the same
    fire. We want one entry per fire, one exit-close per trade."""
    try:
        return execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'CANCELLED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND parent_run_id = ? AND trigger_id <> ?",
            (reason[:500], parent_run_id, except_trigger_id),
        )
    except Exception as e:
        log.warning("cancel_siblings failed: %s", e)
        return 0


def cancel_trigger(trigger_id: str, reason: str) -> None:
    """Mark a single trigger CANCELLED (e.g., after broker rejection)."""
    try:
        execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'CANCELLED', cancelled_reason = ? "
            "WHERE trigger_id = ?",
            (reason[:500], trigger_id),
        )
    except Exception as e:
        log.warning("cancel_trigger failed for %s: %s", trigger_id, e)


def cancel_exit_triggers_for_closed_trade(trade_id: str, reason: str) -> int:
    """When a trade closes, mark all of its ACTIVE EXIT triggers CANCELLED.
    Otherwise they'd linger as orphans (status='ACTIVE' but trade is gone)."""
    try:
        return execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'CANCELLED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND trigger_kind = 'EXIT' AND trade_id = ?",
            (f"trade closed ({reason})"[:500], trade_id),
        )
    except Exception as e:
        log.warning("cancel_exit_triggers_for_closed_trade failed: %s", e)
        return 0


def expire_stale(now: datetime) -> int:
    """Mark any ACTIVE trigger whose expires_at < now as EXPIRED.
    Cross-instrument — there's no reason to scope it."""
    try:
        return execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'EXPIRED' "
            "WHERE status = 'ACTIVE' AND expires_at < ?",
            (now,),
        )
    except Exception as e:
        log.warning("expire_stale failed: %s", e)
        return 0


def replace_active_entry_triggers(instrument: str, new_run_id: str) -> int:
    """A fresh strategist fire supersedes its prior read — mark prior ACTIVE
    ENTRY triggers REPLACED before writing the new ones. EXIT triggers are
    NOT touched here (they belong to live trades and use the structural-only
    replacement in the strategist's exit handler)."""
    try:
        return execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'REPLACED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'ENTRY'",
            (f"superseded by run_id={new_run_id}"[:500], instrument),
        )
    except Exception as e:
        log.warning("replace_active_entry_triggers failed: %s", e)
        return 0


def replace_active_exit_triggers(trade_id: str, new_run_id: str) -> int:
    """Mark all ACTIVE EXIT triggers for a trade as REPLACED. Used when the
    position is confirmed closed at the broker — strategist no longer needs
    those triggers tracking a non-existent position."""
    try:
        return execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'REPLACED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND trigger_kind = 'EXIT' AND trade_id = ?",
            (f"superseded by run_id={new_run_id}"[:500], trade_id),
        )
    except Exception as e:
        log.warning("replace_active_exit_triggers failed: %s", e)
        return 0
