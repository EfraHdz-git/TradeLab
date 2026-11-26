"""Pre-flight guards for the experimental pipeline. All checks are
per-instrument so NG, OIL, and US500 each have independent kill switches,
windows, and loss caps.

Each guard returns (ok, detail) — `ok=False` means SKIP, `detail` is the
reason (logged + persisted to scheduled_runs)."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any

from ...db import DbUnavailable, fetchone
from .config import InstrumentConfig


log = logging.getLogger("experimental.guards")


def kill_switch(cfg: InstrumentConfig) -> tuple[bool, str]:
    """Master enable for this instrument. Default to ON if env var is unset."""
    if os.environ.get(cfg.kill_switch_env, "1") != "1":
        return False, f"{cfg.kill_switch_env} != '1' — pipeline disabled"
    return True, ""


def is_dry_run(cfg: InstrumentConfig) -> bool:
    return os.environ.get(cfg.dry_run_env, "0") == "1"


def trading_window(cfg: InstrumentConfig, now: datetime) -> tuple[bool, str]:
    """Block entries outside trading hours and on weekends."""
    if now.weekday() >= 5:
        return False, f"weekend ({now.strftime('%A')})"
    t = now.time()
    if not (cfg.trading_window_start_utc <= t < cfg.trading_window_end_utc):
        return False, (
            f"outside window "
            f"{cfg.trading_window_start_utc.strftime('%H:%M')}-"
            f"{cfg.trading_window_end_utc.strftime('%H:%M')} UTC"
        )
    return True, ""


def no_open_position(instrument: str) -> tuple[bool, str]:
    """Refuse to fire entry if this instrument already has an OPEN trade.
    Per-instrument — NG and OIL can hold simultaneously, just not 2 NGs."""
    try:
        row = fetchone(
            "SELECT COUNT(*) AS cnt FROM experimental_trades "
            "WHERE status = 'OPEN' AND instrument = ?",
            (instrument,),
        )
        cnt = int(row.get("cnt") or 0) if row else 0
        if cnt > 0:
            return False, f"{cnt} OPEN {instrument} trade(s) already"
        return True, ""
    except DbUnavailable as e:
        return False, f"db_unavailable on open-position check: {e}"


def daily_loss_cap(cfg: InstrumentConfig, instrument: str,
                   now: datetime) -> tuple[bool, str]:
    """Per-instrument daily loss cap. Counts CLOSED trades with negative P/L
    today (UTC). Hitting the cap blocks further entries for the day."""
    try:
        row = fetchone(
            "SELECT COUNT(*) AS cnt FROM experimental_trades "
            "WHERE instrument = ? "
            "  AND closed_at >= CAST(CAST(SYSUTCDATETIME() AS DATE) AS DATETIME2) "
            "  AND profit_loss IS NOT NULL AND profit_loss < 0",
            (instrument,),
        )
        n_losses = int(row.get("cnt") or 0) if row else 0
        if n_losses >= cfg.max_losses_per_day:
            return False, (
                f"daily loss cap hit: {n_losses} losing {instrument} trade(s) today "
                f"(cap = {cfg.max_losses_per_day})"
            )
        return True, f"{n_losses} losing {instrument} trade(s) today"
    except DbUnavailable as e:
        return False, f"db_unavailable on daily-loss check: {e}"


def get_open_trade(instrument: str) -> dict[str, Any] | None:
    """Return the OPEN trade for this instrument, or None. Includes the
    extension fields (take_profit_2, extension_applied_at) so the watcher's
    mechanical-extension check has what it needs."""
    try:
        row = fetchone(
            "SELECT TOP 1 trade_id, created_at, direction, entry_setup_type, "
            "       entry_price, size, stop_price, take_profit, take_profit_2, "
            "       extension_applied_at, entry_confidence, entry_reasoning, "
            "       entry_capital_deal_id, instrument "
            "FROM experimental_trades "
            "WHERE status = 'OPEN' AND instrument = ? "
            "ORDER BY created_at DESC",
            (instrument,),
        )
        return dict(row) if row else None
    except DbUnavailable as e:
        log.error("db_unavailable: %s", e)
        return None
