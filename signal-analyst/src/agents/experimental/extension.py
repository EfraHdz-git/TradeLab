"""Mechanical TP extension: TP1 → TP2 + lock 50% profit.

When the strategist set BOTH a TP1 and a TP2 at entry and live price has
covered ≥80% of (entry → TP1), the watcher:
  (a) moves broker TP from TP1 to TP2
  (b) tightens broker stop to halfway between entry and current price
      (locks in ≥50% of the realized move)

`extension_applied_at` is the idempotency guard — once set, this is
skipped forever for that trade. ONE move per trade, no laddering.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from ...db import execute
from ...services.capital_com_client import CapitalComError
from . import broker


log = logging.getLogger("experimental.extension")

TRIGGER_PCT = 0.80


def maybe_apply(trade: dict[str, Any], current_price: float,
                deal_id: str | None, dry_run: bool) -> None:
    """Apply the one-shot TP extension if conditions are met. Mutates `trade`
    in place on success so the caller's subsequent logic sees the new values."""
    take_profit_2 = trade.get("take_profit_2")
    if take_profit_2 is None:
        return
    if trade.get("extension_applied_at") is not None:
        return  # already fired
    tp1 = trade.get("take_profit")
    if tp1 is None:
        return  # no TP1, can't compute progress

    direction = (trade.get("direction") or "").upper()
    entry_price = float(trade["entry_price"])
    tp1_f = float(tp1)
    tp2_f = float(take_profit_2)
    trade_id = trade["trade_id"]

    # Direction-aware progress + side sanity
    if direction == "BUY":
        if tp1_f <= entry_price or tp2_f <= tp1_f:
            log.warning("trade %s: BUY but TP1=%.4f <= entry=%.4f or TP2=%.4f <= TP1 — skip",
                        trade_id, tp1_f, entry_price, tp2_f)
            return
        progress = (current_price - entry_price) / (tp1_f - entry_price)
    elif direction == "SELL":
        if tp1_f >= entry_price or tp2_f >= tp1_f:
            log.warning("trade %s: SELL but TP1=%.4f >= entry=%.4f or TP2=%.4f >= TP1 — skip",
                        trade_id, tp1_f, entry_price, tp2_f)
            return
        progress = (entry_price - current_price) / (entry_price - tp1_f)
    else:
        log.warning("trade %s: unknown direction %r — skip", trade_id, direction)
        return

    if progress < TRIGGER_PCT:
        return  # not yet at 80%

    # Halfway between entry and current — locks ≥50% of realized move
    if direction == "BUY":
        new_stop = round(entry_price + 0.5 * (current_price - entry_price), 4)
    else:
        new_stop = round(entry_price - 0.5 * (entry_price - current_price), 4)
    new_tp = round(tp2_f, 4)

    log.warning("🎯 TP EXTENSION trade %s: progress %.1f%% (entry=%.4f price=%.4f TP1=%.4f) "
                "→ TP2=%.4f, stop %.4f→%.4f (lock 50%%)",
                trade_id, progress * 100, entry_price, current_price, tp1_f, new_tp,
                float(trade["stop_price"]), new_stop)

    if dry_run:
        log.warning("[DRY RUN] would PUT /positions/%s stopLevel=%.4f profitLevel=%.4f",
                    deal_id, new_stop, new_tp)
    else:
        if not deal_id:
            log.warning("trade %s: no deal_id — can't push to broker", trade_id)
            return
        try:
            cap = broker.get_client()
            cap.update_position(deal_id, stop_level=new_stop, profit_level=new_tp)
        except CapitalComError as e:
            log.exception("broker update_position failed for %s: %s", trade_id, e)
            return
        except Exception as e:
            log.exception("broker update_position crashed for %s: %s", trade_id, e)
            return

    # Persist new levels + idempotency stamp
    try:
        execute(
            "UPDATE experimental_trades "
            "SET stop_price = ?, take_profit = ?, extension_applied_at = SYSUTCDATETIME() "
            "WHERE trade_id = ?",
            (new_stop, new_tp, trade_id),
        )
        trade["stop_price"] = new_stop
        trade["take_profit"] = new_tp
        trade["extension_applied_at"] = datetime.now(timezone.utc)
    except Exception as e:
        log.warning("could not persist extension for %s: %s", trade_id, e)
