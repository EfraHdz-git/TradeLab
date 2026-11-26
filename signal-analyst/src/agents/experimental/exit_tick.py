"""Watcher's exit-path tick.

USER-MANAGED MODE (active since 2026-06-06): the strategist no longer
manages open trades. The user closes manually via the UI's Close button
(POST /scout/trades/{id}/close). The watcher's only job for an open
position is:
  1. Keep the DB in sync with the broker (heal stored dealId, detect
     external close — broker stop/TP hits, manual close, etc.)
  2. NOTHING ELSE: no time-cap, no mechanical TP extension, no exit
     trigger evaluation. The trade exits ONLY via broker stop, broker
     TP, or the user.

If you re-enable autonomous exit management later, restore the removed
blocks from git history (commits before 2026-06-06).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

from ...db import execute
from . import broker
from .guards import is_dry_run
from .persistence import mark_trade_closed
from .triggers import cancel_exit_triggers_for_closed_trade


log = logging.getLogger("experimental.exit_tick")


def run(cfg, now: datetime, trade: dict[str, Any],
        close_open_trade: Callable[..., bool]) -> int:
    """Execute one exit-path tick. Returns 0 on completion.

    USER-MANAGED MODE: only broker reconciliation + external-close detection.
    No trigger evaluation. The `close_open_trade` callback is still accepted
    (called only when the broker-side position is gone) so the existing
    sync-on-external-close path continues to work."""
    trade_id = trade["trade_id"]
    deal_id = trade.get("entry_capital_deal_id")
    created_at = trade["created_at"]
    if isinstance(created_at, datetime) and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    hours_held = (now - created_at).total_seconds() / 3600.0
    dry_run = is_dry_run(cfg)

    # ─── Broker reconciliation ─────────────────────────────────────────────
    pos, status = broker.fetch_position_state(deal_id, cfg.epic, trade_id)

    if status == "found_via_fallback":
        # Heal stored deal_id (we had the workingOrderId, not the position dealId)
        real_deal_id = ((pos or {}).get("position") or {}).get("dealId")
        if real_deal_id and real_deal_id != deal_id:
            try:
                execute(
                    "UPDATE experimental_trades SET entry_capital_deal_id = ? "
                    "WHERE trade_id = ?",
                    (real_deal_id, trade_id),
                )
                log.warning("healed deal_id for %s: %s -> %s",
                            trade_id, deal_id, real_deal_id)
                deal_id = real_deal_id
            except Exception as e:
                log.warning("could not heal deal_id for %s: %s", trade_id, e)

    elif status == "not_at_broker" and not dry_run:
        _handle_external_close(cfg, trade, deal_id, created_at)
        return 0

    elif status == "unknown":
        log.warning("broker state unknown for %s — skip this tick", trade_id)
        return 0

    # Position is alive at the broker — log a heartbeat and exit. User
    # decides when to close. No automated action.
    if pos:
        details = pos.get("position", {}) or {}
        cur_px = float(details.get("level") or trade["entry_price"])
        upl = details.get("upl")
        log.info("%s open (held %.2fh, P/L=%s) — user-managed, no auto-exit",
                 trade_id, hours_held,
                 f"${float(upl):.2f}" if upl is not None else "unknown")
    return 0


def _handle_external_close(cfg, trade: dict[str, Any], deal_id: str | None,
                           opened_at: datetime) -> None:
    """Position is gone from the broker (broker stop/TP hit, manual close at
    Capital.com, or user-triggered close via our endpoint). Query realized
    P/L from transaction history; fall back to stop_level placeholder if
    unavailable. Mark DB closed."""
    trade_id = trade["trade_id"]
    log.warning("Position %s not at broker — broker stop/TP, manual, or external close",
                deal_id)

    realized_pnl, tx_ref = broker.query_realized_pnl(deal_id, opened_at) if deal_id else (None, None)
    if realized_pnl is not None:
        log.info("realized P/L from transactions: %s (tx_ref=%s)", realized_pnl, tx_ref)
        mark_trade_closed(
            trade_id, float(trade["entry_price"]),
            exit_reason="broker_stop_or_external",
            reasoning=f"Closed at broker; realized P/L = {realized_pnl} (tx {tx_ref}).",
            profit_loss=realized_pnl,
        )
    else:
        log.warning("could not retrieve realized P/L — using stop_price placeholder")
        mark_trade_closed(
            trade_id, float(trade["stop_price"]),
            exit_reason="broker_stop_or_external",
            reasoning="Position not found at broker on watcher tick; P/L unavailable.",
        )

    cancelled = cancel_exit_triggers_for_closed_trade(trade_id, "broker_stop_or_external")
    if cancelled:
        log.info("cancelled %d residual exit trigger(s)", cancelled)

    # Spawn strategist for next entry analysis
    from .watcher import fire_strategist_now
    fire_strategist_now()
