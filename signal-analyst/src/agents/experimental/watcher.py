"""Experimental watcher daemon.

Long-running process, ticks every 60s. Per-instrument: one watcher service
per INSTRUMENT env value. Polls ACTIVE watch triggers for its instrument,
evaluates them against live M1 from Capital.com, places or closes trades
on match.

Holds a process-wide singleton CapitalComClient across ticks (cuts auth
calls from ~900/day to ~50/day vs auth-per-tick).

Run as: python -m src.agents.experimental.watcher
"""

from __future__ import annotations

import logging
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...db import DbUnavailable, execute
from ..watcher_primitives import evaluate_trigger
from . import broker, extension
from .config import PROJECT_ROOT, get_active_instrument, get_config
from .extremes_guard import fetch_m15, is_at_extreme
from .guards import (
    daily_loss_cap,
    get_open_trade,
    is_dry_run,
    kill_switch,
    trading_window,
)
from .persistence import (
    mark_trade_closed,
    persist_exit_review,
    persist_trade,
)
from .triggers import (
    cancel_exit_triggers_for_closed_trade,
    cancel_siblings,
    cancel_trigger,
    expire_stale,
    load_active_entry_triggers,
    load_active_exit_triggers,
    mark_matched,
    record_eval,
)


log = logging.getLogger("experimental.watcher")

TICK_INTERVAL_SECONDS = 60


# ─── Strategist spawn (for entry→exit and close→entry transitions) ────────────

def fire_strategist_now() -> None:
    """Spawn the strategist immediately as a detached child. Closes the
    blind spot between a trade opening/closing and the next 15-min scheduled
    fire. Inherits INSTRUMENT env from the watcher process."""
    try:
        subprocess.Popen(
            [sys.executable, "-m", "src.agents.experimental.strategist"],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.info("spawned strategist for immediate fire")
    except Exception as e:
        log.warning("could not spawn strategist: %s", e)


# ─── Entry / placement ────────────────────────────────────────────────────────

def place_from_trigger(cfg, trig: dict[str, Any], latest_price: float
                       ) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    """Place a trade from a matched entry trigger. Returns (placement, confirmation, trade_id)."""
    direction = trig["side"].upper()
    proposal = {
        "direction":              direction,
        "entry_price":            latest_price,
        "setup_type":             trig.get("setup_type") or "UNKNOWN",
        "confidence":             float(trig.get("confidence") or 0.0),
        "reasoning":              (trig.get("reasoning") or "")[:4000],
        "stop_price_override":    trig.get("trade_stop_price"),
        "take_profit_override":   trig.get("trade_take_profit"),
        "take_profit_2_override": trig.get("trade_take_profit_2"),
    }

    placement, confirmation = broker.place(
        direction=direction,
        entry_price=latest_price,
        agent_stop=proposal["stop_price_override"],
        agent_tp=proposal["take_profit_override"],
        agent_tp_2=proposal["take_profit_2_override"],
        cfg=cfg,
        dry_run=is_dry_run(cfg),
    )

    trade_id = f"exp_{cfg.epic.lower()[:3]}_{uuid4().hex[:16]}"
    if placement.get("status") in ("placed", "dry_run"):
        persist_trade(
            instrument=cfg.epic, trade_id=trade_id, proposal=proposal,
            placement=placement, confirmation=confirmation,
            latency_ms=0, tools_used=0, default_size=cfg.size,
        )
    elif placement.get("status") == "rejected":
        log.warning("broker rejected — no trade row persisted (reason: %s)",
                    placement.get("reject_reason"))

    return placement, confirmation, trade_id


def tick_entry_path(cfg, now: datetime) -> int:
    """No open position → evaluate ENTRY triggers, place on first match."""
    triggers = load_active_entry_triggers(cfg.epic)
    if not triggers:
        log.info("no active entry triggers — idle")
        return 0
    log.info("evaluating %d active entry trigger(s)", len(triggers))

    ok, detail = daily_loss_cap(cfg, cfg.epic, now)
    if not ok:
        log.info("daily_loss_cap SKIP: %s", detail)
        return 0

    m1_bars, latest_price = broker.fetch_m1(cfg.epic, n_bars=15)
    if not m1_bars or latest_price is None:
        log.warning("no M1 data — skipping evaluation")
        return 0
    log.info("M1 fetched: %d bars, latest close=%.4f", len(m1_bars), latest_price)

    # Higher-TF bars for m15_close_* / h1_close_* primitives (entry triggers
    # rarely use them but the agent CAN — e.g., breakout retest confirmed on
    # H1 close). Cheap — 2 extra REST calls per tick.
    m15_bars_htf = broker.fetch_htf(cfg.epic, "MINUTE_15", n_bars=5)
    h1_bars_htf = broker.fetch_htf(cfg.epic, "HOUR", n_bars=5)

    m15_data = fetch_m15(cfg.epic)
    if m15_data is None:
        log.info("extremes guard: no M15 ATR — guard disabled this tick")

    for trig in triggers:
        fires, results = evaluate_trigger(
            trig["conditions"], m1_bars=m1_bars, latest_price=latest_price,
            m15_bars=m15_bars_htf, h1_bars=h1_bars_htf,
        )
        record_eval(trig["trigger_id"], results)
        result_str = " AND ".join(f"{r['type']}={'✓' if r['ok'] else '✗'}" for r in results)
        log.info("entry trigger %s (%s %s conf=%s): %s — fires=%s",
                 trig["trigger_id"], trig["side"], trig.get("setup_type"),
                 trig.get("confidence"), result_str, fires)
        if not fires:
            continue

        if m15_data is not None:
            m15_bars, atr_m15 = m15_data
            blocked, debug = is_at_extreme(trig["side"], latest_price, m15_bars, atr_m15)
            if blocked:
                log.warning("trigger %s MATCH but BLOCKED by extremes guard: %s",
                            trig["trigger_id"], debug)
                continue
            log.info("extremes guard cleared: %s", debug)

        log.warning("🚨 ENTRY MATCH: %s — placing %s at %.4f",
                    trig["name"], trig["side"], latest_price)
        try:
            placement, _conf, trade_id = place_from_trigger(cfg, trig, latest_price)
        except Exception as e:
            log.exception("placement failed for %s: %s", trig["trigger_id"], e)
            return 1

        status = placement.get("status")
        if status in ("placed", "dry_run"):
            mark_matched(trig["trigger_id"], trade_id)
            cancelled = cancel_siblings(
                trig["parent_run_id"], trig["trigger_id"],
                f"sibling {trig['trigger_id']} matched first",
            )
            log.warning("entry placed: trade_id=%s, cancelled %d siblings", trade_id, cancelled)
            fire_strategist_now()
        elif status == "rejected":
            cancel_trigger(trig["trigger_id"],
                           f"broker rejected ({placement.get('reject_reason')})")
            log.warning("trigger %s CANCELLED after rejection", trig["trigger_id"])
        else:
            log.error("entry placement non-success status: %s", status)
        return 0

    log.info("no entry triggers matched this tick")
    return 0


# ─── Exit path ────────────────────────────────────────────────────────────────

def close_open_trade(
    trade: dict[str, Any],
    *,
    exit_reason: str,
    reasoning: str,
    exit_price: float,
    unrealized_pl: float | None,
    hours_held: float,
) -> bool:
    """Close at broker, mark DB closed, persist exit_review, cancel residual
    exit triggers, fire strategist for fresh entry view."""
    deal_id = trade.get("entry_capital_deal_id")
    trade_id = trade["trade_id"]
    cfg = get_config(trade.get("instrument") or get_active_instrument())
    dry_run = is_dry_run(cfg)

    result = broker.close(deal_id, dry_run=dry_run)
    if result.get("status") not in ("closed", "dry_run"):
        log.error("close FAILED for trade %s: %s", trade_id, result)
        return False

    mark_trade_closed(
        trade_id, exit_price, exit_reason=exit_reason,
        reasoning=reasoning, profit_loss=unrealized_pl,
    )
    persist_exit_review(
        trade_id, exit_price, unrealized_pl, hours_held,
        decision="CLOSE", confidence=1.0,
        reasoning=reasoning, latency_ms=0, tools_used=0, fail_open=False,
    )
    cancelled = cancel_exit_triggers_for_closed_trade(trade_id, exit_reason)
    if cancelled:
        log.info("cancelled %d residual exit trigger(s)", cancelled)
    log.warning("trade %s CLOSED by watcher: reason=%s @ %.4f, P/L=%s",
                trade_id, exit_reason, exit_price,
                f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown")
    fire_strategist_now()
    return True


def tick_exit_path(cfg, now: datetime, trade: dict[str, Any]) -> int:
    """Position is OPEN: broker reconciliation, mechanical extension, time cap,
    exit-trigger evaluation."""
    from .exit_tick import run as run_exit_tick  # extracted for line-count
    return run_exit_tick(cfg, now, trade, close_open_trade)


# ─── Main loop ────────────────────────────────────────────────────────────────

def tick(cfg) -> int:
    """One watcher cycle. Routes to entry or exit path based on open-position state."""
    now = datetime.now(timezone.utc)
    log.info("watcher tick instrument=%s at %s", cfg.epic, now.isoformat())

    ok, detail = kill_switch(cfg)
    if not ok:
        log.info("kill_switch SKIP: %s", detail)
        return 0

    ok, detail = trading_window(cfg, now)
    if not ok:
        log.info("trading_window SKIP: %s", detail)
        n = expire_stale(now)
        if n:
            log.info("expired %d stale trigger(s)", n)
        return 0

    expired = expire_stale(now)
    if expired:
        log.info("expired %d stale trigger(s)", expired)

    open_trade = get_open_trade(cfg.epic)
    if open_trade:
        return tick_exit_path(cfg, now, open_trade)
    return tick_entry_path(cfg, now)


_shutdown_requested = False


def _install_signal_handlers() -> None:
    """systemd sends SIGTERM on stop. Finish the in-flight tick and exit clean."""
    def handler(signum, _frame):
        global _shutdown_requested
        log.info("received signal %d — graceful shutdown", signum)
        _shutdown_requested = True

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    instrument = get_active_instrument()
    cfg = get_config(instrument)
    log.info("experimental.watcher daemon starting instrument=%s tick=%ds",
             instrument, TICK_INTERVAL_SECONDS)
    _install_signal_handlers()

    while not _shutdown_requested:
        loop_start = time.monotonic()
        try:
            tick(cfg)
        except DbUnavailable as e:
            log.error("DB unavailable: %s", e)
        except Exception as e:
            log.exception("watcher tick crashed: %s", e)

        elapsed = time.monotonic() - loop_start
        remaining = max(0.0, TICK_INTERVAL_SECONDS - elapsed)
        end = time.monotonic() + remaining
        while not _shutdown_requested and time.monotonic() < end:
            time.sleep(min(1.0, end - time.monotonic()))

    log.info("shutdown requested — tearing down")
    broker.reset_client()
    log.info("experimental.watcher daemon exited cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
