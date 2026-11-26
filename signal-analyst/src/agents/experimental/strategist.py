"""Unified strategist for the experimental pipeline.

One LLM invocation per fire produces a single `market_view` and dispatches
either ENTRY triggers (no open position) or EXIT triggers + review (open
position). Mode is server-decided; the agent's `mode` field in the output
is logged-and-ignored if it disagrees.

Driven by INSTRUMENT env var via config.get_active_instrument().
Run as: python -m src.agents.experimental.strategist
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

from ...config import get_settings
from ...db import execute
from ...tools.registry import DISCOVERY_TOOL_NAMES, build_discovery_mcp_server
from . import broker
from .config import PROJECT_ROOT, get_active_instrument, get_config
from .guards import (
    daily_loss_cap,
    get_open_trade,
    is_dry_run,
    kill_switch,
    trading_window,
)
from .handlers import handle_entry, handle_exit
from .persistence import mark_trade_closed, persist_scheduled_run
from .prompts import build_prompt
from .recent_history import (
    fetch_recent_closed_trades,
    fetch_recent_exit_reviews,
    fetch_recent_runs,
)
from .triggers import replace_active_exit_triggers
from .verdict import extract_json, has_market_view_or_mode


log = logging.getLogger("experimental.strategist")


async def run_tick(instrument_name: str | None = None) -> int:
    """One strategist fire. Returns 0 on success/skip, nonzero on error."""
    instrument_name = instrument_name or get_active_instrument()
    cfg = get_config(instrument_name)
    now = datetime.now(timezone.utc)
    settings = get_settings()
    run_id = f"exp_run_{uuid4().hex[:16]}"

    ok, detail = kill_switch(cfg)
    log.info("pre-flight kill_switch: %s (%s)", "OK" if ok else "SKIP", detail)
    if not ok:
        return 0

    # Determine mode from DB state. ENTRY mode also gates on window/loss-cap.
    trade = get_open_trade(cfg.epic)
    mode = "EXIT" if trade else "ENTRY"
    bias_row: dict | None = None  # populated in ENTRY mode; injected into prompt below

    if mode == "ENTRY":
        for label, fn, args in (
            ("trading_window", trading_window, (cfg, now)),
            ("daily_loss_cap", daily_loss_cap, (cfg, cfg.epic, now)),
        ):
            ok, detail = fn(*args)
            log.info("pre-flight %s: %s (%s)", label, "OK" if ok else "SKIP", detail)
            if not ok:
                if label != "trading_window":
                    persist_scheduled_run(
                        instrument=cfg.epic,
                        action="SKIPPED",
                        skipped_at_step=label,
                        skip_reason=detail,
                        model=settings.model,
                        run_id=run_id,
                    )
                return 0

        # Directional bias guard — PAUSE entries if no bias set OR expired.
        # Human-in-the-loop pattern: human sets daily direction (BUY/SELL),
        # strategist executes within it. If no bias active, system idles.
        from .bias import get_current_bias
        bias_row = get_current_bias(cfg.epic)
        bias_dir = (bias_row or {}).get("direction") or "NONE"
        log.info("pre-flight directional_bias: %s", bias_dir)
        if not bias_row or bias_dir == "NONE":
            persist_scheduled_run(
                instrument=cfg.epic,
                action="SKIPPED",
                skipped_at_step="directional_bias",
                skip_reason=(
                    "no active directional bias — human hasn't set today's direction "
                    "(or it expired). Entries paused until bias is set."
                ),
                model=settings.model,
                run_id=run_id,
            )
            return 0

    current_price: float | None = None
    unrealized_pl: float | None = None
    hours_held: float | None = None

    if mode == "EXIT" and trade is not None:
        # USER-MANAGED MODE (since 2026-06-06): the strategist no longer
        # analyzes or manages open trades. The user is the sole decider —
        # they monitor and close via the UI's Close button. Skip the LLM
        # call entirely (saves cost + avoids any chance of the agent
        # tightening targets behind the user's back).
        log.info("EXIT mode disabled (user-managed) — skipping LLM call for open trade %s",
                 trade["trade_id"])
        persist_scheduled_run(
            instrument=cfg.epic,
            action="SKIPPED",
            skipped_at_step="exit_mode_disabled",
            skip_reason=(
                "User-managed mode: strategist EXIT analysis disabled. "
                "Open trade exits ONLY via broker stop/TP or manual Close button."
            ),
            trade_id=trade["trade_id"],
            model=settings.model,
            run_id=run_id,
        )
        return 0

    log.info("running strategist instrument=%s mode=%s run_id=%s",
             cfg.epic, mode, run_id)

    # Build prompt with per-instrument macro context + recent history + bias
    prompt = build_prompt(
        cfg=cfg, now=now, mode=mode, open_trade=trade,
        current_price=current_price,
        unrealized_pl=unrealized_pl,
        hours_held=hours_held,
        recent_runs=fetch_recent_runs(cfg.epic),
        recent_reviews=fetch_recent_exit_reviews(cfg.epic),
        recent_closes=fetch_recent_closed_trades(cfg.epic),
        directional_bias=bias_row,
    )

    # Spawn agent
    tradelab_mcp = build_discovery_mcp_server()
    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers={"tradelab": tradelab_mcp},
        allowed_tools=list(DISCOVERY_TOOL_NAMES),
        cwd=str(PROJECT_ROOT),
    )

    started = time.monotonic()
    final_text, tools_used = await _run_agent_call(
        prompt, options, settings.discovery_timeout_seconds,
    )
    latency_ms = int((time.monotonic() - started) * 1000)

    if final_text is None:
        persist_scheduled_run(
            instrument=cfg.epic,
            action="AGENT_ERROR", skip_reason="agent timeout/error",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, run_id=run_id,
        )
        return 0

    output = extract_json(final_text, has_market_view_or_mode)
    if output is None:
        log.warning("no parseable verdict (text len=%d)", len(final_text))
        persist_scheduled_run(
            instrument=cfg.epic,
            action="AGENT_ERROR", skip_reason="no parseable verdict",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, run_id=run_id,
        )
        return 0

    declared_mode = (output.get("mode") or mode).upper()
    log.info("strategist verdict: mode=%s market_view=%s",
             declared_mode, output.get("market_view") or "UNKNOWN")
    if declared_mode != mode:
        log.warning("agent mode=%s but server mode=%s — using server", declared_mode, mode)

    if mode == "EXIT" and trade is not None:
        # Late import to avoid a circular: handlers needs close_now_fn from watcher,
        # but watcher imports strategist for fire_strategist_now. We pass it in.
        from .watcher import close_open_trade  # noqa: WPS433
        return handle_exit(
            cfg=cfg, output=output, trade=trade,
            current_price=current_price or float(trade["entry_price"]),
            unrealized_pl=unrealized_pl, hours_held=hours_held or 0.0,
            run_id=run_id, latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, close_now_fn=close_open_trade,
        )

    return handle_entry(
        cfg=cfg, output=output, run_id=run_id,
        latency_ms=latency_ms, tools_used=tools_used, model=settings.model,
    )


async def _run_agent_call(prompt: str, options: ClaudeAgentOptions,
                          timeout_seconds: float) -> tuple[str | None, int]:
    """Run the Claude Agent SDK query loop. Returns (final_text, tools_used).
    final_text is None on timeout or exception (caller persists agent_error)."""
    final_text = ""
    tools_used = 0
    try:
        async with asyncio.timeout(timeout_seconds):
            async for msg in query(prompt=prompt, options=options):
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            final_text = block.text
                        else:
                            tools_used += 1
                elif isinstance(msg, ResultMessage):
                    pass
    except asyncio.TimeoutError:
        log.warning("strategist agent timeout")
        return None, tools_used
    except Exception as e:
        log.exception("strategist agent error: %s", e)
        return None, tools_used
    return final_text, tools_used


async def _reconcile_broker_state(cfg, trade: dict, run_id: str,
                                  model: str) -> bool | None:
    """Broker reconciliation before exit-mode LLM call. Returns:
      True   — position confirmed live; proceed in EXIT mode
      False  — position confirmed gone; caller should fall through to ENTRY
      None   — transient API error; caller should abort this tick"""
    deal_id = trade.get("entry_capital_deal_id")
    dry_run = is_dry_run(cfg)

    pos, status = broker.fetch_position_state(deal_id, cfg.epic, trade["trade_id"])

    if status == "found_via_fallback":
        real_deal_id = ((pos or {}).get("position") or {}).get("dealId")
        if real_deal_id and real_deal_id != deal_id:
            try:
                execute(
                    "UPDATE experimental_trades SET entry_capital_deal_id = ? "
                    "WHERE trade_id = ?",
                    (real_deal_id, trade["trade_id"]),
                )
                log.warning("healed deal_id for %s: %s -> %s",
                            trade["trade_id"], deal_id, real_deal_id)
            except Exception as e:
                log.warning("could not heal deal_id: %s", e)
        return True

    if status == "not_at_broker" and not dry_run:
        log.warning("Position %s not at broker — broker stop or manual close", deal_id)
        mark_trade_closed(
            trade["trade_id"], float(trade["stop_price"]),
            exit_reason="broker_stop_or_external",
            reasoning="Position not found at broker on strategist tick.",
        )
        replace_active_exit_triggers(trade["trade_id"], run_id)
        return False

    if status == "unknown":
        log.warning("broker state unknown for %s — aborting tick", trade["trade_id"])
        persist_scheduled_run(
            instrument=cfg.epic,
            action="SKIPPED",
            skipped_at_step="broker_reconciliation_unknown",
            skip_reason=f"could not verify position state for {deal_id}",
            model=model, run_id=run_id,
        )
        return None

    return True  # 'found' or dry-run no-position


def _exit_cadence_skip_reason(cfg, trade_id: str, now: datetime) -> str | None:
    """Return a skip reason if the most recent exit_review for this trade was
    written less than `cfg.exit_review_min_interval_minutes` ago. Otherwise
    return None (run normally).

    AGENT_ERROR rows are NOT counted — only successful exit_reviews block the
    next run, so a flaky LLM call doesn't lock us out for an hour.
    """
    from ...db import fetchone
    try:
        row = fetchone(
            "SELECT TOP 1 DATEDIFF(MINUTE, reviewed_at, SYSUTCDATETIME()) AS mins_ago "
            "FROM experimental_exit_reviews "
            "WHERE trade_id = ? "
            "ORDER BY reviewed_at DESC",
            (trade_id,),
        )
    except Exception as e:
        log.warning("exit-cadence query failed: %s — running normally", e)
        return None
    if not row:
        return None  # first review for this trade — proceed
    mins_ago = int(row.get("mins_ago") or 0)
    if mins_ago < cfg.exit_review_min_interval_minutes:
        return (f"last review was {mins_ago} min ago; "
                f"interval is {cfg.exit_review_min_interval_minutes} min "
                f"(triggers from that review remain active and polled every 60s)")
    return None


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    instrument = get_active_instrument()
    log.info("experimental.strategist tick start at %s UTC for %s",
             datetime.now(timezone.utc).isoformat(), instrument)
    try:
        return asyncio.run(run_tick(instrument))
    except Exception as e:
        log.exception("crashed: %s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
