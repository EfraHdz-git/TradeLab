"""Experimental NG exit agent.

Runs every 30 min. NEW MODEL (split-brain, mirrors entry side):
this agent does NOT close positions directly. It is the EXIT STRATEGIST:
it reads structure, decides what would invalidate the thesis, and emits
EXIT triggers (rows in experimental_ng_watch_triggers with kind='EXIT'
and trade_id=<the open trade>). The watcher polls those triggers every 60s
against live M1 from Capital.com and executes the close the moment any
of them match.

Why split-brain on exits too: 30-min cadence was leaving structural breaks
sitting open for up to half an hour. With watcher fidelity, exits fire
within ~60s of conditions printing. Pattern is identical to the entry side
(scout → triggers → watcher).

The HARD time cap (MAX_HOLD_HOURS) is enforced by the watcher directly
(deterministic, no LLM needed). This file just gives the agent the
opportunity to articulate structural invalidation conditions before the
time cap fires.

Persists every tick to experimental_ng_exit_reviews so the chain of
decisions is replayable.

Run as:  python -m src.agents.experimental_ng_exit
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

from ..config import get_settings
from ..db import DbUnavailable, execute, fetchone
from ..services.capital_com_client import CapitalComClient, CapitalComError
from ..tools.registry import DISCOVERY_TOOL_NAMES, build_discovery_mcp_server


log = logging.getLogger("experimental_ng_exit")

INSTRUMENT = "NATURALGAS"
MAX_HOLD_HOURS = 6.0
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


# ─── Position lookup ─────────────────────────────────────────────────────────

def get_open_trade() -> dict[str, Any] | None:
    """Return the single OPEN experimental trade (we enforce one-at-a-time).

    Includes take_profit, take_profit_2, and extension_applied_at so the
    watcher can mechanically extend TP1→TP2 + lock 50% profit at 80% of TP1
    (one move per trade — extension_applied_at is the idempotency guard)."""
    try:
        row = fetchone(
            """SELECT TOP 1 trade_id, created_at, direction, entry_setup_type, entry_price,
                          size, stop_price, take_profit, take_profit_2, extension_applied_at,
                          entry_confidence, entry_reasoning, entry_capital_deal_id
               FROM experimental_ng_trades WHERE status = 'OPEN'
               ORDER BY created_at DESC""",
        )
        return dict(row) if row else None
    except DbUnavailable as e:
        log.error("db_unavailable: %s", e)
        return None


# ─── Prompt construction ─────────────────────────────────────────────────────

EXIT_PROMPT_TEMPLATE = """You are managing an OPEN experimental NATURALGAS trade. Your job is to articulate the structural conditions under which this position must be closed.

### Current time
{weekday}, {now_utc} UTC

### The trade
- Direction: {direction}
- Setup type at entry: {setup_type}
- Entry price: {entry_price:.4f}
- Stop price (broker-side): {stop_price:.4f}
- Size: {size}
- Held for: {bars_held:.1f} hours
- Current price: {current_price:.4f}
- Unrealized P/L: {unrealized_pl}

### Original entry reasoning (the thesis we're checking against)
{entry_reasoning}

### Split-brain architecture — YOU EMIT EXIT TRIGGERS, A WATCHER EXECUTES THEM

You do NOT close the trade. You emit `exit_triggers` describing the M1-evaluable
conditions under which the watcher should close. The watcher polls every 60s,
fetches LIVE M1 candles from Capital.com, evaluates your conditions against the
current bar, and closes the moment any of them match.

A separate hard time cap ({max_hold:.0f}h from entry) is enforced by the watcher
directly. You don't need to emit a time-cap trigger — but you can emit a
*shorter* time-based trigger if you think the trade should have worked by now.

### Your workflow

**Step 0 — Anchor in current price.** Pull fresh M15 so your read isn't on a stale H1 close:
- `fetch_historical_candles(NATURALGAS, MINUTE_15, 8)` — last 2 hours of M15. Use the latest close as your now-price.

**Recheck the structural thesis with these tools (4-7 total):**
- `detect_structural_sequence(NATURALGAS, HOUR_4, 80)` — is trend structure still intact?
- `detect_structural_sequence(NATURALGAS, DAY, 60)` — daily view unchanged?
- `detect_volume_divergence(NATURALGAS, HOUR_4, 80)` — momentum exhausting? Hidden divergence forming against us?
- `get_indicator_series(NATURALGAS, HOUR_4, OBV, 20)` — cumulative flow still in our favor?
- `detect_candle_patterns(NATURALGAS, HOUR_4, 8)` — recent reversal signals?
- `get_higher_tf_summary(NATURALGAS)` — HTF EMA stacks shifted?

### What kinds of exit triggers to emit

Think like a discretionary trader writing the rules for an assistant who has to
close the trade. You're identifying the EXACT conditions that would invalidate
the thesis. Examples for a BUY position:

  1. **Structural HL break** — "If M1 closes below the structural HL that the
     entry was anchored on, the trend is broken."
       conditions: [{"type": "m1_close_below", "level": <HL>}]

  2. **Sweep against us** — "If price wicks above a key supply level and gets
     rejected back, smart money just trapped longs."
       conditions: [
         {"type": "m1_wicked_above_then_reclaimed", "level": <supply>, "window_bars": 15}
       ]

  3. **Stop running level** — "If price grinds below my stop area, the thesis is dead."
       conditions: [{"type": "m1_close_below", "level": <stop_level>}]

  4. **Time-based exit** — "If we haven't worked by now, get out."
       conditions: [{"type": "position_hold_hours_above", "hours": <X>}]
       Use X < {max_hold:.0f} (the hard cap). Common: 4.5 for "give it 4.5h max."

  5. **Hard PL floor** — "If unrealized PL gets this bad, just cut."
       conditions: [{"type": "position_unrealized_pl_below", "threshold": -50.0}]

  6. **Adverse cents move** — "If price moves X cents against entry, close."
       conditions: [{"type": "position_drawdown_atr_above", "cents": 25}]

Emit 1-4 triggers. Multiple triggers means "close on whichever fires first" (OR).
Stacking conditions inside ONE trigger means "all must match" (AND).

### Trigger condition grammar — closed enum

```
always_true                                   — fires immediately
price_above        { level }
price_below        { level }
price_in_range     { low, high }
m1_close_above     { level }
m1_close_below     { level }
m1_is_bullish
m1_is_bearish
m1_body_pct_above       { pct: 0..1 }
m1_lower_wick_above     { pct: 0..1 }
m1_upper_wick_above     { pct: 0..1 }
m1_wicked_below_then_reclaimed   { level, window_bars: 15 }
m1_wicked_above_then_reclaimed   { level, window_bars: 15 }
m1_volume_above_avg              { ratio: 1.5, lookback_bars: 10 }
```

EXIT-only (require this open position context):

```
position_hold_hours_above        { hours }
position_unrealized_pl_below     { threshold }
position_unrealized_pl_above     { threshold }
position_drawdown_atr_above      { cents }
```

### When to also emit a "close now" trigger

If the analysis shows the thesis IS ALREADY BROKEN right now, emit a trigger
with a single `always_true` condition and `expires_in_minutes: 1`. The watcher
will close on its next tick.

### Output contract — return ONLY this JSON

```json
{
  "decision": "HOLD" | "CLOSE_NOW" | "ARMED",
  "confidence": 0.0,
  "reasoning": "One paragraph. Cite which tools you checked and what they said about the thesis. Explain WHY you chose these triggers.",
  "exit_triggers": [
    {
      "name": "human-readable name",
      "close_reason": "short label e.g. structural_HL_break, sweep_reclaim_against, time_cap_4h",
      "expires_in_minutes": 60..720,
      "conditions": [ {"type": "...", ...}, ... ]
    }
  ]
}
```

- `HOLD`: no concerning signals, emit minimal triggers (e.g. just a structural-floor watch)
- `ARMED`: triggers describe specific invalidation conditions to wait for
- `CLOSE_NOW`: thesis is broken right now → include at least one trigger with always_true + expires_in_minutes: 1

Now run the workflow and return the JSON."""


def build_prompt(trade: dict[str, Any], current_price: float,
                 unrealized_pl: float | None, hours_held: float, now: datetime) -> str:
    """Substitute placeholders into the prompt body using str.replace, not
    str.format — the prompt contains JSON examples and trigger-grammar
    snippets with literal `{` and `}` that would crash str.format."""
    entry_price = float(trade["entry_price"])
    stop_price = float(trade["stop_price"])
    size = float(trade["size"])
    upl_str = f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown"
    entry_reasoning = (trade.get("entry_reasoning") or "(no reasoning recorded)")[:2000]

    replacements = {
        "{weekday}":        now.strftime("%A"),
        "{now_utc}":        now.strftime("%Y-%m-%d %H:%M"),
        "{direction}":      trade["direction"],
        "{setup_type}":     trade.get("entry_setup_type", "UNKNOWN"),
        "{entry_price:.4f}":   f"{entry_price:.4f}",
        "{stop_price:.4f}":    f"{stop_price:.4f}",
        "{size}":              f"{size}",
        "{bars_held:.1f}":     f"{hours_held:.1f}",
        "{current_price:.4f}": f"{current_price:.4f}",
        "{unrealized_pl}":     upl_str,
        "{entry_reasoning}":   entry_reasoning,
        "{max_hold:.0f}":      f"{MAX_HOLD_HOURS:.0f}",
    }
    out = EXIT_PROMPT_TEMPLATE
    for k, v in replacements.items():
        out = out.replace(k, v)
    return out


def _find_balanced_json_objects(text: str) -> list[str]:
    """Walk the text and return every top-level balanced {...} substring.
    Handles nested braces inside JSON (e.g. exit_triggers array)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth = 0
        in_str = False
        escape = False
        start = i
        while i < n:
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        out.append(text[start : i + 1])
                        i += 1
                        break
            i += 1
        else:
            break
    return out


def extract_decision(text: str) -> dict[str, Any] | None:
    """Extract the exit agent's decision JSON. Tries fenced blocks first,
    then a balanced-brace scan so bare/nested JSON also parses."""
    candidates: list[str] = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates.extend(_find_balanced_json_objects(text))
    for raw in reversed(candidates):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "decision" in obj:
            return obj
    return None


# ─── Broker interaction ──────────────────────────────────────────────────────

def fetch_position_state(deal_id: str | None) -> dict[str, Any] | None:
    """Fetch live position from Capital.com. Returns None if no broker access
    or position not found (likely closed broker-side)."""
    if not deal_id:
        return None
    try:
        with CapitalComClient() as cap:
            return cap.get_position(deal_id)
    except CapitalComError as e:
        log.warning("could not fetch position %s: %s", deal_id, e)
        return None


def close_via_broker(deal_id: str | None, dry_run: bool) -> dict[str, Any]:
    """Close a position at Capital.com. Returns the deal-reference response."""
    if not deal_id:
        return {"status": "no_deal_id", "error": "trade has no entry_capital_deal_id"}
    if dry_run:
        log.warning("[DRY RUN] would close position deal_id=%s", deal_id)
        return {"status": "dry_run", "deal_id": deal_id}
    try:
        with CapitalComClient() as cap:
            resp = cap.close_position(deal_id)
            return {"status": "closed", "deal_id": deal_id, "broker_response": resp}
    except CapitalComError as e:
        log.exception("broker close failed: %s", e)
        return {"status": "broker_error", "deal_id": deal_id, "error": str(e)}


# ─── Persistence ─────────────────────────────────────────────────────────────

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
        INSERT INTO experimental_ng_exit_reviews (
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
            (plain_english_summary or None),
        ))
    except Exception as e:
        log.warning("could not persist exit review: %s", e)


def mark_trade_closed(
    trade_id: str,
    exit_price: float,
    exit_reason: str,
    reasoning: str,
    profit_loss: float | None = None,
) -> None:
    sql = """
        UPDATE experimental_ng_trades
        SET status = 'CLOSED', closed_at = SYSUTCDATETIME(),
            exit_price = ?, exit_reason = ?, exit_reasoning = ?, profit_loss = ?
        WHERE trade_id = ?
    """
    try:
        execute(sql, (exit_price, exit_reason, reasoning[:2000], profit_loss, trade_id))
        log.info("marked trade %s CLOSED at %.4f reason=%s pl=%s",
                 trade_id, exit_price, exit_reason, profit_loss)
    except Exception as e:
        log.warning("could not mark trade %s closed: %s", trade_id, e)


# ─── Main orchestrator ───────────────────────────────────────────────────────

def replace_active_exit_triggers(trade_id: str, new_run_id: str) -> int:
    """Mark all currently ACTIVE EXIT triggers for this trade as REPLACED
    before writing the fresh set from this agent fire."""
    try:
        return execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'REPLACED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND trigger_kind = 'EXIT' AND trade_id = ?",
            (f"superseded by exit review {new_run_id}"[:500], trade_id),
        )
    except Exception as e:
        log.warning("replace_active_exit_triggers failed: %s", e)
        return 0


def persist_exit_trigger(
    *,
    trade_id: str,
    parent_run_id: str,
    instrument: str,
    trigger: dict[str, Any],
    fire_reasoning: str | None,
    direction: str,
) -> str | None:
    """Insert one EXIT trigger row. Mirrors persist_watch_trigger in
    experimental_ng_entry but writes trigger_kind='EXIT' + trade_id."""
    trigger_id = f"trig_xt_{uuid4().hex[:16]}"
    try:
        name = (trigger.get("name") or "exit_trigger")[:200]
        close_reason = (trigger.get("close_reason") or trigger.get("name") or "agent_exit")[:200]

        # expires_at: either explicit ISO timestamp or relative minutes
        from datetime import timedelta
        expires_at: datetime
        if trigger.get("expires_at"):
            expires_at = datetime.fromisoformat(str(trigger["expires_at"]).replace("Z", "+00:00"))
        else:
            mins = int(trigger.get("expires_in_minutes") or 240)
            mins = max(1, min(mins, 720))
            expires_at = datetime.now(timezone.utc) + timedelta(minutes=mins)

        conditions = trigger.get("conditions") or []
        if not isinstance(conditions, list):
            log.warning("exit trigger %s rejected: conditions must be a list", trigger_id)
            return None

        # "side" of an exit trigger == OPPOSITE of position direction (we're closing).
        close_side = "SELL" if direction == "BUY" else "BUY"

        execute(
            """
            INSERT INTO experimental_ng_watch_triggers (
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


async def run_tick() -> int:
    """Exit-side scheduled fire.

    NEW MODEL (split-brain, mirrors entry side):
      1. Look up the open experimental trade (only one allowed)
      2. Reconcile broker state — if broker says position closed, mark DB closed
      3. Run LLM analysis of current structure vs entry thesis
      4. Persist exit_review (the decision rationale)
      5. Replace prior EXIT triggers for this trade, write new ones
      6. The watcher polls those triggers every 60s and closes when a match prints
    """
    now = datetime.now(timezone.utc)
    run_id = f"xrev_{uuid4().hex[:16]}"

    if os.environ.get("EXPERIMENTAL_NG_ENABLED", "1") != "1":
        log.info("EXPERIMENTAL_NG_ENABLED != 1 — skipping")
        return 0

    trade = get_open_trade()
    if not trade:
        log.info("no OPEN experimental trades — nothing to do")
        return 0

    trade_id = trade["trade_id"]
    deal_id = trade.get("entry_capital_deal_id")
    direction = (trade["direction"] or "").upper()
    entry_price = float(trade["entry_price"])
    created_at = trade["created_at"]
    if isinstance(created_at, datetime) and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    hours_held = (now - created_at).total_seconds() / 3600.0

    dry_run = os.environ.get("EXPERIMENTAL_NG_DRY_RUN", "0") == "1"

    # 1. Reconcile broker state. If broker doesn't have the position anymore,
    # the broker-side stop probably hit, or a manual close happened. Sync DB.
    pos = fetch_position_state(deal_id)
    if pos is None and deal_id and not dry_run:
        log.warning("Position %s not found at broker — assumed broker-stop hit", deal_id)
        mark_trade_closed(trade_id, float(trade["stop_price"]),
                          exit_reason="broker_stop_or_external",
                          reasoning="Position not found at broker on exit-tick lookup.")
        # Also cancel any pending exit triggers for this trade — moot now
        replace_active_exit_triggers(trade_id, run_id)
        return 0

    current_price = entry_price
    unrealized_pl: float | None = None
    if pos:
        details = pos.get("position", {}) or {}
        current_price = float(details.get("level") or entry_price)
        upl = details.get("upl")
        if upl is not None:
            unrealized_pl = float(upl)

    # 2. Spawn exit-strategist agent
    settings = get_settings()
    tradelab_mcp = build_discovery_mcp_server()
    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers={"tradelab": tradelab_mcp},
        allowed_tools=list(DISCOVERY_TOOL_NAMES),
        cwd=str(PROJECT_ROOT),
    )

    prompt = build_prompt(trade, current_price, unrealized_pl, hours_held, now)
    started = time.monotonic()
    final_text = ""
    tools_used = 0
    fail_open = False
    try:
        async with asyncio.timeout(settings.discovery_timeout_seconds):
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
        log.warning("exit agent timeout — leaving prior triggers in place")
        fail_open = True
    except Exception as e:
        log.exception("exit agent error: %s — leaving prior triggers in place", e)
        fail_open = True

    latency_ms = int((time.monotonic() - started) * 1000)
    decision_obj = extract_decision(final_text) if final_text else None

    # Fail-safe path: agent errored or returned unparseable output. Don't touch
    # existing exit triggers (last good ones remain in force). Log the failure.
    if decision_obj is None:
        log.warning("no parseable decision from agent — keeping prior exit triggers active")
        persist_exit_review(trade_id, current_price, unrealized_pl, hours_held,
                            decision="HOLD", confidence=0.0,
                            reasoning=("Agent produced no parseable decision; prior exit "
                                       "triggers remain active. Watcher will continue evaluating them."),
                            latency_ms=latency_ms, tools_used=tools_used, fail_open=True)
        return 0

    decision = (decision_obj.get("decision") or "HOLD").upper()
    confidence = float(decision_obj.get("confidence") or 0.0)
    reasoning = (decision_obj.get("reasoning") or "")[:4000]
    triggers_in = decision_obj.get("exit_triggers") or []

    persist_exit_review(trade_id, current_price, unrealized_pl, hours_held,
                        decision, confidence, reasoning, latency_ms, tools_used, fail_open)

    log.info("exit decision for %s: %s (conf %.2f) triggers=%d — held %.1fh @ %.4f, P/L %s",
             trade_id, decision, confidence, len(triggers_in),
             hours_held, current_price,
             f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown")

    # 3. Replace prior triggers and write the new set
    replaced = replace_active_exit_triggers(trade_id, run_id)
    if replaced:
        log.info("marked %d prior exit trigger(s) REPLACED", replaced)

    written = 0
    for trig in triggers_in:
        if not isinstance(trig, dict):
            continue
        tid = persist_exit_trigger(
            trade_id=trade_id,
            parent_run_id=run_id,
            instrument=INSTRUMENT,
            trigger=trig,
            fire_reasoning=reasoning,
            direction=direction,
        )
        if tid:
            written += 1
            log.info("wrote exit trigger %s: %s expires_in=%s min", tid,
                     trig.get("name"), trig.get("expires_in_minutes"))

    log.info("exit tick complete trade_id=%s triggers_written=%d", trade_id, written)
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("experimental_ng_exit tick start at %s UTC", datetime.now(timezone.utc).isoformat())
    try:
        return asyncio.run(run_tick())
    except Exception as e:
        log.exception("crashed: %s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
