"""Entry and exit output handlers — invoked by strategist.run_tick after the
LLM call returns a parsed verdict. Kept separate so strategist.py stays small.

Each handler is responsible for:
  - Logging the decision
  - Writing the scheduled_runs row
  - Writing watch_triggers (entry) or exit_triggers + exit_review (exit)
  - Synchronous CLOSE_NOW on the exit path (avoids races with watcher's
    expire-before-eval cleanup of always_true triggers)
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from .commitments import (
    apply_tighten_only,
    is_commitment_trigger,
    replace_structural_only,
)
from .config import InstrumentConfig
from .persistence import (
    persist_exit_review,
    persist_exit_trigger,
    persist_scheduled_run,
    persist_watch_trigger,
)
from .triggers import replace_active_entry_triggers


log = logging.getLogger("experimental.handlers")


def handle_entry(
    *,
    cfg: InstrumentConfig,
    output: dict[str, Any],
    run_id: str,
    latency_ms: int,
    tools_used: int,
    model: str,
) -> int:
    """Persist entry-mode output: scheduled_run + watch_triggers."""
    action = (output.get("entry_action") or "PASS").upper()
    triggers_in = output.get("entry_triggers") or []

    proposal = {
        "action":                action,
        "direction":             output.get("entry_direction"),
        "setup_type":            output.get("entry_setup_type"),
        "entry_price":           None,
        "confidence":            output.get("entry_confidence"),
        "reasoning":             output.get("reasoning"),
        "plain_english_summary": output.get("plain_english_summary"),
    }

    log.info("entry decision: action=%s triggers=%d setup=%s conf=%s",
             action, len(triggers_in), output.get("entry_setup_type"),
             output.get("entry_confidence"))

    if action == "PASS" or not triggers_in:
        persist_scheduled_run(
            instrument=cfg.epic,
            action="PASS", proposal=proposal,
            latency_ms=latency_ms, tools_used=tools_used,
            model=model, run_id=run_id,
        )
        return 0

    replaced = replace_active_entry_triggers(cfg.epic, run_id)
    if replaced:
        log.info("marked %d prior entry trigger(s) REPLACED", replaced)

    confidence = float(output.get("entry_confidence") or 0)
    if confidence < 0.60:
        log.info("entry confidence %.2f below 0.60 floor — discarding", confidence)
        persist_scheduled_run(
            instrument=cfg.epic,
            action="PASS", proposal=proposal,
            placement_status="confidence_floor",
            latency_ms=latency_ms, tools_used=tools_used,
            model=model, run_id=run_id,
        )
        return 0

    written = 0
    fire_reasoning = output.get("reasoning") or ""
    for trig in triggers_in:
        if not isinstance(trig, dict):
            continue
        tid = persist_watch_trigger(
            instrument=cfg.epic,
            parent_run_id=run_id,
            trigger=trig,
            fire_reasoning=fire_reasoning,
        )
        if tid:
            written += 1
            log.info("wrote entry trigger %s: %s %s conf=%s setup=%s",
                     tid, trig.get("side"), trig.get("name"),
                     trig.get("confidence"), trig.get("setup_type"))

    persist_scheduled_run(
        instrument=cfg.epic,
        action="WATCH", proposal=proposal,
        placement_status=f"{written} trigger(s) armed",
        latency_ms=latency_ms, tools_used=tools_used,
        model=model, run_id=run_id,
    )
    return 0


def handle_exit(
    *,
    cfg: InstrumentConfig,
    output: dict[str, Any],
    trade: dict[str, Any],
    current_price: float,
    unrealized_pl: float | None,
    hours_held: float,
    run_id: str,
    latency_ms: int,
    tools_used: int,
    model: str,
    close_now_fn: Callable[..., bool],
) -> int:
    """Persist exit-mode output. Three rules:
      1) CLOSE_NOW closes synchronously via close_now_fn (no always_true triggers)
      2) Time caps + PL floors are TIGHTEN-ONLY across fires (see commitments.py)
      3) Structural triggers REPLACE on each fire; commitments preserved
    """
    decision = (output.get("exit_decision") or "HOLD").upper()
    confidence = float(output.get("exit_confidence") or 0)
    reasoning = (output.get("reasoning") or "")[:4000]
    triggers_in = output.get("exit_triggers") or []
    direction = (trade["direction"] or "").upper()

    log.info("exit decision: %s (conf %.2f) triggers=%d — held %.1fh @ %.4f P/L=%s",
             decision, confidence, len(triggers_in), hours_held, current_price,
             f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown")

    persist_exit_review(
        trade["trade_id"], current_price, unrealized_pl, hours_held,
        decision, confidence, reasoning, latency_ms, tools_used,
        fail_open=False,
        plain_english_summary=output.get("plain_english_summary"),
    )

    proposal = {
        "action":                "EXIT_REVIEW",
        "direction":             direction,
        "setup_type":            None,
        "entry_price":           float(trade["entry_price"]),
        "confidence":            confidence,
        "reasoning":             reasoning,
        "plain_english_summary": output.get("plain_english_summary"),
    }

    # Rule 1: CLOSE_NOW → close synchronously
    if decision == "CLOSE_NOW":
        log.warning("🚨 CLOSE_NOW — closing trade %s synchronously at $%.4f",
                    trade["trade_id"], current_price)
        try:
            close_now_fn(
                trade,
                exit_reason="strategist_close_now",
                reasoning=reasoning,
                exit_price=current_price,
                unrealized_pl=unrealized_pl,
                hours_held=hours_held,
            )
        except Exception as e:
            log.exception("synchronous CLOSE_NOW failed: %s", e)
        persist_scheduled_run(
            instrument=cfg.epic,
            action="EXIT_REVIEW", proposal=proposal,
            placement_status="decision=CLOSE_NOW closed_synchronously",
            latency_ms=latency_ms, tools_used=tools_used,
            model=model, run_id=run_id,
        )
        return 0

    persist_scheduled_run(
        instrument=cfg.epic,
        action="EXIT_REVIEW", proposal=proposal,
        placement_status=f"decision={decision} triggers={len(triggers_in)}",
        latency_ms=latency_ms, tools_used=tools_used,
        model=model, run_id=run_id,
    )

    # Rules 2 + 3: separate structural and commitment triggers
    commitment_new: list[dict[str, Any]] = []
    structural_new: list[dict[str, Any]] = []
    for trig in triggers_in:
        if not isinstance(trig, dict):
            continue
        (commitment_new if is_commitment_trigger(trig) else structural_new).append(trig)

    replaced_struct = replace_structural_only(trade["trade_id"], run_id)
    if replaced_struct:
        log.info("replaced %d structural exit trigger(s); commitments preserved",
                 replaced_struct)

    written_struct = 0
    for trig in structural_new:
        tid = persist_exit_trigger(
            instrument=cfg.epic,
            trade_id=trade["trade_id"],
            parent_run_id=run_id,
            trigger=trig,
            fire_reasoning=reasoning,
            direction=direction,
        )
        if tid:
            written_struct += 1
            log.info("wrote structural exit trigger %s: %s", tid, trig.get("name"))

    written_commit = apply_tighten_only(
        instrument=cfg.epic,
        trade_id=trade["trade_id"],
        parent_run_id=run_id,
        direction=direction,
        fire_reasoning=reasoning,
        commitment_triggers=commitment_new,
    )

    log.info("exit tick complete: structural=%d commitment_changes=%d total_written=%d",
             written_struct, written_commit, written_struct + written_commit)
    return 0
