"""Directional bias — the human-in-the-loop knob.

Each `set_bias()` call writes a new row to `experimental_directional_bias`.
`get_current_bias()` returns the most-recent unexpired row for an instrument,
or None if expired/unset. The strategist consults this at the start of ENTRY
mode and PAUSEs entries if the bias is NONE/missing.

EXIT mode does NOT consult the bias — once a trade is open, the strategist
manages it on its own structural read. The bias is entry-side only.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from ...db import execute, fetchone


log = logging.getLogger("experimental.bias")

# Rolling validity window. Set at 11:00 UTC Mon → expires 11:00 UTC Tue.
# User can always set fresh to refresh. After expiry the strategist treats
# the instrument as "no bias" → entries paused.
DEFAULT_VALIDITY_HOURS = 24

VALID_DIRECTIONS = ("BUY", "SELL", "NONE")


def get_current_bias(instrument: str) -> dict[str, Any] | None:
    """Return the most recent unexpired bias row for this instrument, or None.
    None means: no row, or all rows expired → strategist should PAUSE entries."""
    try:
        row = fetchone(
            "SELECT TOP 1 id, instrument, direction, set_at, expires_at, set_by, notes "
            "FROM experimental_directional_bias "
            "WHERE instrument = ? AND expires_at > SYSUTCDATETIME() "
            "ORDER BY set_at DESC",
            (instrument,),
        )
        return dict(row) if row else None
    except Exception as e:
        log.warning("get_current_bias(%s) failed: %s", instrument, e)
        return None


def get_all_current_biases() -> dict[str, dict[str, Any]]:
    """Return a dict keyed by instrument with each one's current bias.
    Used by the GET /scout/bias endpoint to render the Daily Direction panel."""
    from ...db import fetchall
    try:
        rows = fetchall(
            "WITH ranked AS ("
            "  SELECT id, instrument, direction, set_at, expires_at, set_by, notes,"
            "         ROW_NUMBER() OVER (PARTITION BY instrument ORDER BY set_at DESC) AS rn"
            "  FROM experimental_directional_bias"
            "  WHERE expires_at > SYSUTCDATETIME()"
            ") "
            "SELECT id, instrument, direction, set_at, expires_at, set_by, notes "
            "FROM ranked WHERE rn = 1",
        )
        return {r["instrument"]: dict(r) for r in rows}
    except Exception as e:
        log.warning("get_all_current_biases failed: %s", e)
        return {}


def set_bias(
    instrument: str,
    direction: str,
    set_by: str | None = None,
    notes: str | None = None,
    validity_hours: int = DEFAULT_VALIDITY_HOURS,
) -> dict[str, Any]:
    """Set the directional bias for an instrument. Inserts a new row (full
    history is preserved — never UPDATE). Returns the inserted row.

    When `direction` differs from the prior bias, the caller should ALSO
    call `cancel_stale_entry_triggers()` to wipe any in-flight triggers
    that were emitted under the old direction.
    """
    direction = (direction or "").upper().strip()
    if direction not in VALID_DIRECTIONS:
        raise ValueError(f"direction must be one of {VALID_DIRECTIONS}, got {direction!r}")

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(hours=max(1, int(validity_hours)))

    execute(
        "INSERT INTO experimental_directional_bias "
        "(instrument, direction, set_at, expires_at, set_by, notes) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (instrument, direction, now, expires_at, set_by, (notes or None)),
    )
    log.info("bias set: %s -> %s (by=%s, expires=%s, notes=%r)",
             instrument, direction, set_by, expires_at.isoformat(), notes)

    return {
        "instrument": instrument,
        "direction": direction,
        "set_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
        "set_by": set_by,
        "notes": notes,
    }


def cancel_stale_entry_triggers(instrument: str, new_direction: str) -> int:
    """When bias direction flips (or moves to NONE), cancel any ACTIVE ENTRY
    triggers for the instrument that no longer match the new bias. Otherwise
    the watcher could still fire a trigger in the OLD direction while the
    human is now expecting the new one.

    Rules:
      direction=BUY  → cancel all ACTIVE SELL entry triggers
      direction=SELL → cancel all ACTIVE BUY entry triggers
      direction=NONE → cancel ALL active entry triggers

    Returns the number of triggers cancelled.
    """
    new_direction = (new_direction or "").upper().strip()
    base = (
        "UPDATE experimental_watch_triggers "
        "SET status = 'CANCELLED', cancelled_reason = ? "
        "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'ENTRY'"
    )
    reason = f"superseded by directional bias change → {new_direction}"
    try:
        if new_direction == "NONE":
            return execute(base, (reason, instrument))
        # Cancel the opposite-direction triggers; same-direction stay armed
        opposite = "SELL" if new_direction == "BUY" else "BUY"
        return execute(
            base + " AND side = ?",
            (reason, instrument, opposite),
        )
    except Exception as e:
        log.warning("cancel_stale_entry_triggers failed: %s", e)
        return 0


def format_bias_for_prompt(bias: dict[str, Any] | None, instrument: str) -> str:
    """Render the bias state as a prompt-ready string for the strategist."""
    if not bias or bias.get("direction") == "NONE":
        return (
            f"⚠️ DIRECTIONAL BIAS: NONE / EXPIRED for {instrument}.\n"
            f"The human has NOT set a direction for today. ENTRIES ARE PAUSED.\n"
            f"You MUST emit entry_action: PASS regardless of structural setup. "
            f"Wait for the human to set a daily bias before considering any entry."
        )
    direction = bias["direction"]
    set_at = bias.get("set_at")
    expires_at = bias.get("expires_at")
    notes = bias.get("notes")
    age_str = ""
    if isinstance(set_at, datetime):
        age = datetime.now(timezone.utc) - (set_at if set_at.tzinfo else set_at.replace(tzinfo=timezone.utc))
        hours = age.total_seconds() / 3600.0
        age_str = f" (set {hours:.1f}h ago)"
    notes_str = f"\nUser's rationale: {notes}" if notes else ""
    return (
        f"🎯 DIRECTIONAL BIAS: {direction}-ONLY for {instrument}{age_str}.\n"
        f"The human has set a {direction} bias for today. You MUST emit ONLY {direction} setups.\n"
        f"If no clean {direction} structure exists right now, emit PASS — do NOT consider the "
        f"opposite direction even if it looks cleaner. The human reads the chart + fundamentals; "
        f"trust their daily directional call and focus on EXECUTION (best entry, stop, targets) "
        f"within the chosen direction.{notes_str}"
    )
