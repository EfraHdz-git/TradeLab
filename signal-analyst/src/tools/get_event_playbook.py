"""Tool: get_event_playbook.

Loads the playbook markdown for a given setup name. Serves both:
  - ML event playbooks (what TradeLab's per-event models detected; used by the
    reviewer when signal.ml_output.event_type is set)
  - Discovery playbooks (price-action strategies the NatGasAgent scans for;
    used by the discovery agent to decide which setup fits current action, and
    by the reviewer when validating discovery-agent signals)

Each playbook documents: what the pattern is, exact detection rules, high-
quality vs low-quality criteria, failure modes, red/green flags, entry/stop/
target rules, and a decision heuristic.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._sdk import tool

# Per-event ML playbooks — kept in sync with schemas.EventType.
VALID_EVENTS = {
    "EMA9_BOUNCE", "EMA21_BOUNCE", "EMA50_BOUNCE",
    "BOS_BREAKOUT",
    "SWEEP_RECLAIM",
    "RANGE_BREAKOUT",
    "MOMENTUM_EXPANSION",
    "SESSION_IMPULSE",
    "EMA_CROSSOVER",
    "RSI_REVERSAL",
}

# Discovery playbooks used by the NatGasAgent (4H, NATURALGAS).
VALID_DISCOVERY_PLAYBOOKS = {
    "TREND_PULLBACK_EMA",
    "FVG_CONTINUATION",
    "SWEEP_RECLAIM_REVERSAL",
    "BREAKOUT_RETEST",
    "CANDLE_REVERSAL_AT_LEVEL",
}

PLAYBOOK_DIR = Path(__file__).resolve().parent.parent / "playbooks"


@tool(
    "get_event_playbook",
    "Return the trader's playbook for a given setup name. Handles two catalogs: "
    "(1) ML event playbooks (EMA9_BOUNCE, EMA21_BOUNCE, EMA50_BOUNCE, BOS_BREAKOUT, SWEEP_RECLAIM, "
    "RANGE_BREAKOUT, MOMENTUM_EXPANSION, SESSION_IMPULSE, EMA_CROSSOVER, RSI_REVERSAL); "
    "(2) Discovery playbooks used by NatGasAgent (TREND_PULLBACK_EMA, FVG_CONTINUATION, "
    "SWEEP_RECLAIM_REVERSAL, BREAKOUT_RETEST, CANDLE_REVERSAL_AT_LEVEL). Returns the playbook "
    "markdown with detection rules, quality criteria, failure modes, and entry/stop/target rules.",
    {
        "event_type": str,
    },
)
async def get_event_playbook(args: dict[str, Any]) -> dict[str, Any]:
    event_type = args["event_type"].strip().upper()

    if event_type not in VALID_EVENTS and event_type not in VALID_DISCOVERY_PLAYBOOKS:
        return {
            "error": f"unknown_event_type: {event_type!r}",
            "valid_ml_events": sorted(VALID_EVENTS),
            "valid_discovery_playbooks": sorted(VALID_DISCOVERY_PLAYBOOKS),
        }

    path = PLAYBOOK_DIR / f"{event_type}.md"
    if not path.exists():
        return {"error": f"playbook_missing: {event_type}.md not found at {path}"}

    try:
        body = path.read_text(encoding="utf-8")
    except Exception as e:
        return {"error": f"read_failed: {type(e).__name__}: {e}"}

    kind = "discovery" if event_type in VALID_DISCOVERY_PLAYBOOKS else "ml_event"
    return {
        "event_type": event_type,
        "kind": kind,
        "source": f"src/playbooks/{event_type}.md",
        "playbook_markdown": body,
    }


__all__ = ["get_event_playbook", "VALID_EVENTS", "VALID_DISCOVERY_PLAYBOOKS"]
