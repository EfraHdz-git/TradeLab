"""Row writers for the experimental tables.

  - persist_scheduled_run: every strategist fire writes one row (timeline view)
  - persist_watch_trigger:  ENTRY triggers (one per `entry_triggers[]`)
  - persist_exit_trigger:   EXIT triggers (one per `exit_triggers[]`)
  - persist_trade:          new OPEN trade row after broker placement
  - mark_trade_closed:      flip OPEN → CLOSED with exit_price + P/L
  - persist_exit_review:    every exit-strategist evaluation (HOLD/ARMED/CLOSE)

All functions take instrument as the first positional argument where
applicable so the same code handles NG, OIL, and US500."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from ...db import execute


log = logging.getLogger("experimental.persistence")


# ─── scheduled_runs ───────────────────────────────────────────────────────────

def persist_scheduled_run(
    *,
    instrument: str,
    action: str,
    proposal: dict[str, Any] | None = None,
    skipped_at_step: str | None = None,
    skip_reason: str | None = None,
    trade_id: str | None = None,
    placement_status: str | None = None,
    latency_ms: int | None = None,
    tools_used: int | None = None,
    model: str | None = None,
    run_id: str | None = None,
) -> str:
    """Insert one row into experimental_scheduled_runs. Fire-and-forget on
    persistence failure — must not break the strategist's main flow."""
    run_id = run_id or f"exp_run_{uuid4().hex[:16]}"
    direction   = (proposal or {}).get("direction")
    setup_type  = (proposal or {}).get("setup_type")
    entry_price = (proposal or {}).get("entry_price")
    confidence  = (proposal or {}).get("confidence")
    reasoning   = ((proposal or {}).get("reasoning") or "")[:4000] or None
    plain       = ((proposal or {}).get("plain_english_summary") or "") or None

    sql = """
        INSERT INTO experimental_scheduled_runs (
            run_id, instrument, action, direction, setup_type, entry_price, confidence,
            reasoning, plain_english_summary, skipped_at_step, skip_reason,
            trade_id, placement_status, latency_ms, tools_used, model
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    try:
        execute(sql, (
            run_id, instrument, action.upper(),
            direction, setup_type,
            float(entry_price) if entry_price is not None else None,
            float(confidence) if confidence is not None else None,
            reasoning, plain,
            skipped_at_step, (skip_reason or "")[:500] or None,
            trade_id, placement_status,
            latency_ms, tools_used, model,
        ))
    except Exception as e:
        log.warning("could not persist scheduled run: %s", e)
    return run_id


# ─── watch_triggers — ENTRY ───────────────────────────────────────────────────

def persist_watch_trigger(
    *,
    instrument: str,
    parent_run_id: str,
    trigger: dict[str, Any],
    fire_reasoning: str | None,
) -> str | None:
    """Insert one ENTRY watch trigger row. Returns trigger_id on success."""
    trigger_id = f"trig_{uuid4().hex[:16]}"
    try:
        name = (trigger.get("name") or "unnamed")[:200]
        side = (trigger.get("side") or "").upper()
        if side not in ("BUY", "SELL"):
            log.warning("trigger %s rejected: invalid side %s", trigger_id, side)
            return None

        setup_type = trigger.get("setup_type")
        confidence = trigger.get("confidence")
        confidence_f = float(confidence) if confidence is not None else None

        expires_at = _resolve_expires_at(trigger)

        conditions = trigger.get("conditions") or []
        if not isinstance(conditions, list):
            log.warning("trigger %s rejected: conditions must be a list", trigger_id)
            return None

        trade = trigger.get("trade") or {}
        trade_size = trade.get("size")
        trade_stop = trade.get("stop_price")
        trade_tp = trade.get("take_profit")
        trade_tp_2 = trade.get("take_profit_2")

        execute(
            """
            INSERT INTO experimental_watch_triggers (
                trigger_id, parent_run_id, expires_at, instrument, name, side,
                setup_type, confidence, conditions_json,
                trade_size, trade_stop_price, trade_take_profit, trade_take_profit_2,
                reasoning
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trigger_id, parent_run_id, expires_at, instrument, name, side,
                setup_type, confidence_f, json.dumps(conditions),
                float(trade_size) if trade_size is not None else None,
                float(trade_stop) if trade_stop is not None else None,
                float(trade_tp) if trade_tp is not None else None,
                float(trade_tp_2) if trade_tp_2 is not None else None,
                (fire_reasoning or "")[:4000] or None,
            ),
        )
        return trigger_id
    except Exception as e:
        log.warning("could not persist trigger %s: %s", trigger_id, e)
        return None


# ─── watch_triggers — EXIT ────────────────────────────────────────────────────

def persist_exit_trigger(
    *,
    instrument: str,
    trade_id: str,
    parent_run_id: str,
    trigger: dict[str, Any],
    fire_reasoning: str | None,
    direction: str,
) -> str | None:
    """Insert one EXIT trigger row. trigger_kind='EXIT', side = opposite of position."""
    trigger_id = f"trig_xt_{uuid4().hex[:16]}"
    try:
        name = (trigger.get("name") or "exit_trigger")[:200]
        close_reason = (trigger.get("close_reason") or trigger.get("name") or "agent_exit")[:200]
        expires_at = _resolve_expires_at(trigger)

        conditions = trigger.get("conditions") or []
        if not isinstance(conditions, list):
            log.warning("exit trigger %s rejected: conditions must be a list", trigger_id)
            return None

        close_side = "SELL" if direction.upper() == "BUY" else "BUY"

        execute(
            """
            INSERT INTO experimental_watch_triggers (
                trigger_id, parent_run_id, expires_at, instrument, name, side,
                setup_type, confidence, conditions_json,
                trade_size, trade_stop_price, trade_take_profit, reasoning,
                trigger_kind, trade_id, close_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trigger_id, parent_run_id, expires_at, instrument, name, close_side,
                None, None, json.dumps(conditions),
                None, None, None,
                (fire_reasoning or "")[:4000] or None,
                "EXIT", trade_id, close_reason,
            ),
        )
        return trigger_id
    except Exception as e:
        log.warning("could not persist exit trigger %s: %s", trigger_id, e)
        return None


def _resolve_expires_at(trigger: dict[str, Any]) -> datetime:
    """Either explicit ISO timestamp, or relative minutes (clamped to [1, 720])."""
    if trigger.get("expires_at"):
        return datetime.fromisoformat(str(trigger["expires_at"]).replace("Z", "+00:00"))
    mins = int(trigger.get("expires_in_minutes") or 240)
    mins = max(1, min(mins, 720))
    return datetime.now(timezone.utc) + timedelta(minutes=mins)


# ─── trades ──────────────────────────────────────────────────────────────────

def persist_trade(
    *,
    instrument: str,
    trade_id: str,
    proposal: dict[str, Any],
    placement: dict[str, Any],
    confirmation: dict[str, Any] | None,
    latency_ms: int,
    tools_used: int,
    default_size: float,
) -> None:
    """Insert an OPEN trade row. Resolves the real position dealId from
    confirmation.affectedDeals[0] (top-level dealId is workingOrderId for
    our account — the historical false-close bug)."""
    direction = proposal["direction"].upper()
    entry_price = float(proposal["entry_price"])
    stop_price = placement.get("stop_price")
    take_profit = placement.get("take_profit")
    # Pull TP2 from the placement result (validated) — NOT from proposal.
    # Otherwise an unvalidated TP2 could land in the DB even when its TP1 was
    # rejected, leaving the mechanical extension in an inconsistent state.
    take_profit_2 = placement.get("take_profit_2")
    confidence = float(proposal.get("confidence") or 0.0)
    setup_type = proposal.get("setup_type") or "UNKNOWN"
    reasoning = (proposal.get("reasoning") or "")[:4000]

    deal_id = None
    if confirmation:
        affected = confirmation.get("affectedDeals") or []
        if isinstance(affected, list) and affected:
            deal_id = (affected[0] or {}).get("dealId")
        if not deal_id:
            deal_id = confirmation.get("dealId")
            if deal_id:
                log.warning("trade %s using top-level confirmation.dealId — "
                            "may be workingOrderId; watcher will auto-heal", trade_id)
    if not deal_id:
        deal_id = (placement.get("broker_response") or {}).get("dealReference")
        log.warning("trade %s falling back to dealReference — watcher will recover via list_positions",
                    trade_id)

    raw_resp = json.dumps({"placement": placement, "confirmation": confirmation},
                          default=str)[:1990]
    fill_price = ((confirmation or {}).get("level")
                  or (confirmation or {}).get("price")
                  or entry_price)

    sql = """
        INSERT INTO experimental_trades (
            trade_id, instrument, direction, entry_setup_type, entry_price, size,
            stop_price, take_profit, take_profit_2, entry_confidence, entry_reasoning,
            entry_capital_deal_id, entry_capital_response, status,
            agent_latency_ms, agent_tools_used
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
    """
    try:
        execute(sql, (
            trade_id, instrument, direction, setup_type, float(fill_price), default_size,
            stop_price,
            float(take_profit) if take_profit is not None else None,
            float(take_profit_2) if take_profit_2 is not None else None,
            confidence, reasoning, deal_id, raw_resp,
            latency_ms, tools_used,
        ))
        log.info("persisted %s trade %s status=%s deal_id=%s stop=%s tp=%s tp2=%s",
                 instrument, trade_id, placement.get("status"), deal_id, stop_price,
                 f"{take_profit:.4f}" if take_profit is not None else "none",
                 f"{take_profit_2:.4f}" if take_profit_2 is not None else "none")
    except Exception as e:
        log.warning("could not persist trade %s: %s", trade_id, e)


def mark_trade_closed(
    trade_id: str,
    exit_price: float,
    exit_reason: str,
    reasoning: str,
    profit_loss: float | None = None,
) -> None:
    """Flip OPEN → CLOSED with exit_price + P/L."""
    sql = """
        UPDATE experimental_trades
        SET status = 'CLOSED', closed_at = SYSUTCDATETIME(),
            exit_price = ?, exit_reason = ?, exit_reasoning = ?, profit_loss = ?
        WHERE trade_id = ?
    """
    try:
        execute(sql, (exit_price, exit_reason, reasoning[:2000], profit_loss, trade_id))
        log.info("marked %s CLOSED at %.4f reason=%s pl=%s",
                 trade_id, exit_price, exit_reason, profit_loss)
    except Exception as e:
        log.warning("could not mark trade %s closed: %s", trade_id, e)


# ─── exit_reviews ────────────────────────────────────────────────────────────

def persist_exit_review(
    trade_id: str,
    current_price: float,
    unrealized_pl: float | None,
    bars_held: float,
    decision: str,
    confidence: float | None,
    reasoning: str,
    latency_ms: int,
    tools_used: int,
    fail_open: bool,
    plain_english_summary: str | None = None,
) -> None:
    review_id = f"xrev_{uuid4().hex[:16]}"
    sql = """
        INSERT INTO experimental_exit_reviews (
            review_id, trade_id, current_price, unrealized_pl, bars_held,
            decision, decision_confidence, reasoning, latency_ms, tools_used, fail_open,
            plain_english_summary
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    try:
        execute(sql, (
            review_id, trade_id, current_price, unrealized_pl, int(bars_held),
            decision, confidence, reasoning[:4000], latency_ms, tools_used,
            1 if fail_open else 0,
            plain_english_summary or None,
        ))
    except Exception as e:
        log.warning("could not persist exit review: %s", e)
