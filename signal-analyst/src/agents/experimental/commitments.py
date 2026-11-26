"""Tighten-only logic for exit-trigger commitments (time caps + PL floors).

Commitment primitives are time caps (`position_hold_hours_above`) and PL
floors (`position_unrealized_pl_below`). Each strategist fire emitting a
new value for either can only TIGHTEN — looser values are rejected silently.

Why: without this, the agent extended a 4h cap to 24h across 50 fires
(2026-06-02 incident). Trade ran to broker stop instead of closing
structurally. Tighten-only makes commitments stickier than chart reads.

Rules:
  position_hold_hours_above:    new.hours < existing.hours        (shorter = tighter)
  position_unrealized_pl_below: new.threshold > existing.threshold (less negative = tighter)
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ...db import execute, fetchall
from .persistence import persist_exit_trigger


log = logging.getLogger("experimental.commitments")

PRIMITIVES = {"position_hold_hours_above", "position_unrealized_pl_below"}


def is_commitment_trigger(trig: dict[str, Any]) -> bool:
    """True iff every condition in the trigger is a commitment primitive."""
    conds = trig.get("conditions") or []
    return bool(conds) and all(
        (c or {}).get("type") in PRIMITIVES for c in conds
    )


def replace_structural_only(trade_id: str, run_id: str) -> int:
    """Mark all ACTIVE *non-commitment* EXIT triggers for the trade REPLACED.
    Preserves commitment triggers (they live untouched). Returns count."""
    try:
        return execute(
            "UPDATE experimental_watch_triggers "
            "SET status = 'REPLACED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND trigger_kind = 'EXIT' AND trade_id = ? "
            "  AND NOT EXISTS ("
            "    SELECT 1 FROM (VALUES "
            "      ('position_hold_hours_above'), "
            "      ('position_unrealized_pl_below')"
            "    ) AS commits(t) "
            "    WHERE CHARINDEX('\"type\": \"' + commits.t + '\"', conditions_json) > 0"
            "  )",
            (f"superseded by exit review {run_id}"[:500], trade_id),
        )
    except Exception as e:
        log.warning("replace_structural_only failed: %s", e)
        return 0


def _new_is_tighter(primitive_type: str, new_val: float, existing_val: float) -> bool:
    if primitive_type == "position_hold_hours_above":
        return new_val < existing_val  # shorter wait
    if primitive_type == "position_unrealized_pl_below":
        return new_val > existing_val  # less negative
    return False


def _extract(cond: dict[str, Any]) -> tuple[str, float] | None:
    t = (cond or {}).get("type")
    if t == "position_hold_hours_above":
        return t, float(cond.get("hours") or 0)
    if t == "position_unrealized_pl_below":
        return t, float(cond.get("threshold") or 0)
    return None


def _existing_for_trade(trade_id: str) -> list[dict[str, Any]]:
    """Load ACTIVE commitment triggers for this trade. Each row has parsed conditions."""
    try:
        rows = fetchall(
            "SELECT trigger_id, name, conditions_json "
            "FROM experimental_watch_triggers "
            "WHERE status='ACTIVE' AND trigger_kind='EXIT' AND trade_id=? "
            "  AND expires_at > SYSUTCDATETIME()",
            (trade_id,),
        )
    except Exception as e:
        log.warning("could not load commitments: %s", e)
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            conds = json.loads(r["conditions_json"]) if r["conditions_json"] else []
        except Exception:
            conds = []
        if conds and all((c or {}).get("type") in PRIMITIVES for c in conds):
            out.append({**dict(r), "conditions": conds})
    return out


def apply_tighten_only(
    *,
    instrument: str,
    trade_id: str,
    parent_run_id: str,
    direction: str,
    fire_reasoning: str,
    commitment_triggers: list[dict[str, Any]],
) -> int:
    """For each new commitment trigger, write it if no existing of the same type,
    or replace existing if strictly tighter, or reject silently if looser.
    Returns count of new commitment triggers actually written."""
    existing = _existing_for_trade(trade_id)
    written = 0

    def _find(ptype: str) -> tuple[dict[str, Any], float] | None:
        for e in existing:
            for c in e["conditions"]:
                pv = _extract(c)
                if pv and pv[0] == ptype:
                    return e, pv[1]
        return None

    for trig in commitment_triggers:
        conds = trig.get("conditions") or []
        if len(conds) != 1:
            log.warning("skip commitment with %d conditions: %s", len(conds), trig.get("name"))
            continue
        pv = _extract(conds[0])
        if pv is None:
            continue
        ptype, new_val = pv

        match = _find(ptype)
        if match is None:
            tid = persist_exit_trigger(
                instrument=instrument, trade_id=trade_id,
                parent_run_id=parent_run_id, trigger=trig,
                fire_reasoning=fire_reasoning, direction=direction,
            )
            if tid:
                written += 1
                log.info("wrote new commitment %s: %s=%s", tid, ptype, new_val)
            continue

        existing_row, existing_val = match
        if _new_is_tighter(ptype, new_val, existing_val):
            try:
                execute(
                    "UPDATE experimental_watch_triggers SET status='REPLACED', "
                    "cancelled_reason=? WHERE trigger_id=?",
                    (f"tightened to {new_val} (was {existing_val})"[:500],
                     existing_row["trigger_id"]),
                )
            except Exception as e:
                log.warning("could not mark old commitment REPLACED: %s", e)
            tid = persist_exit_trigger(
                instrument=instrument, trade_id=trade_id,
                parent_run_id=parent_run_id, trigger=trig,
                fire_reasoning=fire_reasoning, direction=direction,
            )
            if tid:
                written += 1
                log.info("TIGHTENED %s: %s -> %s (was %s)",
                         ptype, existing_row["name"], new_val, existing_val)
        else:
            log.info("rejected looser %s=%s (existing %s=%s stays)",
                     ptype, new_val, existing_row["name"], existing_val)

    return written
