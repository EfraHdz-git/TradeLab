"""Experimental NG strategist (unified entry + exit).

One LLM invocation every 15 min produces a single `market_view` and dispatches
either entry triggers (when no position is open) or exit triggers (when one
is). By construction, the entry and exit views CANNOT disagree about the
underlying market state — they descend from the same LLM call reading the
same chart.

Replaces:
  - experimental_ng_entry.run_tick (entry-only agent)
  - experimental_ng_exit.run_tick  (exit-only agent)

Both old files remain only as libraries — their helper functions (guards,
trade placement, broker close, persistence) are imported here. The watcher
also still imports those helpers; only the run_tick entry points are gone.

Run as: python -m src.agents.experimental_ng_strategist
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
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
from ..db import DbUnavailable, execute, fetchall, fetchone

# Entry-side helpers (guards, trigger persistence, scheduled-run row)
from .experimental_ng_entry import (
    INSTRUMENT,
    PROJECT_ROOT,
    guard_kill_switch,
    guard_trading_window,
    guard_no_open_position,  # not used here directly; mode is derived from get_open_trade
    guard_daily_loss_cap,
    persist_scheduled_run,
    replace_active_triggers,
    persist_watch_trigger,
)
# Exit-side helpers (open-trade lookup, broker reconciliation, exit-review row)
from .experimental_ng_exit import (
    MAX_HOLD_HOURS,
    get_open_trade,
    mark_trade_closed,
    persist_exit_review,
    persist_exit_trigger,
    replace_active_exit_triggers,
)
# Use the WATCHER's robust position-state fetch instead of the legacy
# fetch_position_state in experimental_ng_exit (which 404s on
# workingOrderId-stored deals and falsely concludes "not at broker").
# Also import close_open_trade so CLOSE_NOW can execute synchronously
# inside the strategist (no more relying on the watcher catching an
# always_true trigger before it expires).
from .experimental_ng_watcher import fetch_broker_position_state, close_open_trade
from ..tools.registry import DISCOVERY_TOOL_NAMES, build_discovery_mcp_server


log = logging.getLogger("experimental_ng_strategist")


# ─── Recent-context queries ───────────────────────────────────────────────────
# Two things give the unified agent continuity across fires:
#   1) recent_exit_reviews — the last few exit verdicts (so a fresh ENTRY
#      analysis sees that the prior trade exited because direction X was
#      invalidated, before deciding whether to re-emit direction X)
#   2) recent_scheduled_runs — the last few market_views (so the agent
#      maintains a consistent read of structure across consecutive fires
#      instead of flipping its view between every 15-min snapshot)

def _fetch_recent_exit_reviews(limit: int = 3) -> list[dict[str, Any]]:
    try:
        rows = fetchall(
            "SELECT TOP (?) reviewed_at, decision, reasoning, unrealized_pl, "
            "       (SELECT TOP 1 direction FROM experimental_ng_trades t "
            "        WHERE t.trade_id = r.trade_id) AS direction "
            "FROM experimental_ng_exit_reviews r ORDER BY reviewed_at DESC",
            (limit,),
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("could not fetch recent exit reviews: %s", e)
        return []


def _fetch_recent_runs(limit: int = 4) -> list[dict[str, Any]]:
    try:
        rows = fetchall(
            "SELECT TOP (?) ran_at, action, direction, setup_type, confidence, reasoning "
            "FROM experimental_ng_scheduled_runs ORDER BY ran_at DESC",
            (limit,),
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("could not fetch recent runs: %s", e)
        return []


def _fetch_recently_closed_trades(limit: int = 3) -> list[dict[str, Any]]:
    try:
        rows = fetchall(
            "SELECT TOP (?) trade_id, direction, entry_price, exit_price, "
            "       exit_reason, profit_loss, "
            "       CONVERT(varchar, closed_at, 120) AS closed_at "
            "FROM experimental_ng_trades WHERE status = 'CLOSED' "
            "ORDER BY closed_at DESC",
            (limit,),
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.warning("could not fetch recent closes: %s", e)
        return []


# ─── Unified prompt ───────────────────────────────────────────────────────────

PROMPT_TEMPLATE = """You are the unified strategist for NATURALGAS experimental trading.

### Current time
{weekday}, {now_utc} UTC ({now_desk} UTC-6 desk time)

### Mode: {mode}

{mode_context}

### Architecture you're operating in

You are the ONLY strategist — you replace what used to be two separate agents
(an entry agent and an exit agent). That split produced contradictions: the
exit agent would close a trade because "structure broke," and 2 minutes later
the entry agent would emit a same-direction trigger because "structure
favors that direction." Same chart, two different reads.

You do NOT have that problem because you produce ONE `market_view` per fire
that drives BOTH kinds of triggers. Internal consistency is mechanical, not
discretionary — if you say "trend broken" in your reasoning, you cannot then
recommend trading in that broken direction inside the same call.

You emit a JSON output that the watcher (a separate process polling every
60 seconds against live M1) executes deterministically. You do NOT place or
close trades yourself.

### Recent history (for continuity across fires)

{history_block}

### Your workflow

**Step 0 — Anchor in current price.** Most tools read H1 (up to 60 min stale).
Get a fresh M15 price first:
- `fetch_historical_candles(NATURALGAS, MINUTE_15, 8)` — use the **latest close**
  as your reference current price throughout the analysis.

**Step 1 — Read multi-TF structure:**
- `detect_structural_sequence(NATURALGAS, DAY, 60)` — daily HH/HL state
- `detect_structural_sequence(NATURALGAS, HOUR_4, 80)` — 4H structure
- `get_higher_tf_summary(NATURALGAS)` — EMA stacks + ADX on 4H/1D/1W

**Step 2 — Find demand/supply zones:**
- `detect_support_resistance(NATURALGAS, DAY)` — strong daily zones
- `detect_support_resistance(NATURALGAS, HOUR_4)` — 4H zones near current price

**Step 3 — Check momentum:**
- `detect_volume_divergence(NATURALGAS, DAY, 60)` — daily divergences
- `detect_volume_divergence(NATURALGAS, HOUR_4, 80)` — 4H divergences
  (returns regular + hidden bullish/bearish — hidden bullish (price HL, OBV LL)
   confirms HL-retest BUYs; hidden bearish confirms LH-retest SELLs)
- `get_indicator_series(NATURALGAS, HOUR_4, OBV, 20)` — OBV trend
- `get_indicator_series(NATURALGAS, HOUR_4, RSI14, 20)` — RSI extremes

**Step 4 — Price action context:**
- `detect_candle_patterns(NATURALGAS, HOUR_4, 10)` — reversal patterns
- `fetch_historical_candles(NATURALGAS, HOUR, 30)` — recent bars

**Step 5 — Catalysts + final guards:**
- `eia_next_release(NATURALGAS)` — block trading if EIA within 4h
- `forex_factory_calendar` — other high-impact events

### Form a coherent market_view first

Before emitting any trigger, write your `market_view` and `thesis`. Make them
internally consistent with the structural reads above. The market_view is
what the next call (15 min from now) will see in `recent history` — it
should describe THE MARKET, not whether you're trading it.

Permitted market_view values:
  UPTREND_INTACT, UPTREND_QUESTIONED, DOWNTREND_INTACT, DOWNTREND_QUESTIONED,
  RANGE, UNCLEAR, TRANSITION (use TRANSITION when structure just broke and
  the new regime hasn't established).

### Branch on mode

{mode_instructions}

### Trigger condition grammar — closed enum (same for entry and exit)

```
always_true                                   — fires next watcher tick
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

EXIT-only primitives (require an open position context):
```
position_hold_hours_above        { hours }
position_unrealized_pl_below     { threshold }
position_unrealized_pl_above     { threshold }
position_drawdown_atr_above      { cents }
```

ALL conditions in a trigger must be true (logical AND) for the trigger to fire.

### Output contract — return ONLY this JSON

```json
{
  "mode": "ENTRY" | "EXIT",
  "market_view": "UPTREND_INTACT | UPTREND_QUESTIONED | DOWNTREND_INTACT | DOWNTREND_QUESTIONED | RANGE | UNCLEAR | TRANSITION",
  "thesis": "One paragraph. The chart-level read — what's the market doing? This MUST be consistent with what your reasoning says. Same view drives both entry and exit decisions.",
  "reasoning": "One paragraph for the quant reviewer. Cite specific zones, prices, divergences, EMA stacks, ADX, structural sequence. Use trading jargon.",
  "plain_english_summary": "Markdown for the trader. Structure: (1) **Structure snapshot** — REQUIRED — bullet list of trend_state, HH/HL sequence with timestamps, DEMAND/SUPPLY zones with touches. (2) **What's happening now** — where price is, recent action. (3) Mode-specific narrative (see below). (4) **What would change my mind**.",

  // ENTRY mode fields (omit when mode=EXIT)
  "entry_action": "WATCH | PASS",
  "entry_direction": "BUY | SELL | BOTH | null",
  "entry_setup_type": "STRUCTURAL_HL_RETEST | STRUCTURAL_LH_RETEST | SWEEP_RECLAIM_DEMAND | SWEEP_RECLAIM_SUPPLY | DIVERGENCE_REVERSAL_TOP | DIVERGENCE_REVERSAL_BOTTOM | BREAKOUT_RETEST | null",
  "entry_confidence": 0.0,
  "entry_triggers": [
    {
      "name": "...",
      "side": "BUY | SELL",
      "setup_type": "...",
      "confidence": 0.0..1.0,
      "expires_in_minutes": 60..720,
      "conditions": [ {"type": "...", ...} ],
      "trade": {
        "stop_price":     <structural invalidation level, clamped 1%-5% from entry>,
        "take_profit":    <TP1 — immediate next opposing zone, ≥1% from entry on correct side>,
        "take_profit_2":  <TP2 — zone BEYOND TP1, further from entry than TP1, optional but recommended>
      }
    }
  ],

  // EXIT mode fields (omit when mode=ENTRY)
  "exit_decision": "HOLD | ARMED | CLOSE_NOW",
  "exit_confidence": 0.0,
  "exit_triggers": [
    {
      "name": "...",
      "close_reason": "short label (e.g. structural_HL_break, sweep_against, time_cap_4h)",
      "expires_in_minutes": 60..720,
      "conditions": [ {"type": "...", ...} ]
    }
  ]
}
```

### Stop-placement guidance (ENTRY only) — `trade.stop_price`

Set `trade.stop_price` to the structural invalidation level — just past the
swing point / zone edge that would invalidate the setup. The watcher clamps
to [1%, 5%] of entry; outside that range it falls back to a 3% default.

Setup-specific anchors:
- SWEEP_RECLAIM_DEMAND (BUY): just below the sweep low
- SWEEP_RECLAIM_SUPPLY (SELL): just above the sweep high
- STRUCTURAL_HL_RETEST (BUY): just below the HL (HL − 0.3 × 4H ATR)
- STRUCTURAL_LH_RETEST (SELL): just above the LH (LH + 0.3 × 4H ATR)
- BREAKOUT_RETEST (BUY/SELL): just past the broken level

### Take-profit guidance (ENTRY only) — `trade.take_profit` AND `trade.take_profit_2`

Commit to TWO targets at entry time, in order of likelihood:

- **`trade.take_profit`** (TP1, REQUIRED if any TP at all): the immediate next
  opposing zone — the FIRST place price is structurally likely to react.
  - BUY: next SUPPLY zone above (where sellers are expected to defend)
  - SELL: next DEMAND zone below (where buyers are expected to defend)

- **`trade.take_profit_2`** (TP2, OPTIONAL but recommended): the zone BEYOND TP1.
  This is where price would go if it slices through TP1 and the trend continues.
  - BUY: the supply zone AFTER the next one above
  - SELL: the demand zone AFTER the next one below

### How the ladder works (mechanical, no LLM call mid-trade)

You commit BOTH targets at entry. The watcher mechanically extends ONE TIME ONLY:

1. Trade opens with broker stop, broker TP = TP1
2. If price reaches 80% of the way from entry to TP1 AND trade is still open,
   AND TP2 is set:
   - Watcher moves broker TP from TP1 → TP2
   - Watcher moves broker stop to halfway between entry and current price
     (locks in ≥50% of the current profit)
3. After extension fires, NO MORE moves. Trade runs to TP2 or stops out at the
   ratcheted stop. No infinite laddering — exactly one stage of extension.

This means: by committing TP2 at entry, you're saying "if price reaches 80%
of TP1, I expect it to keep going to TP2 — set up the trade so that if I'm
right, I capture TP2's reward; if I'm wrong, I still lock in ≥half of TP1's
reward."

Only constraints (deterministic, watcher-enforced):
- TP1 must be ≥ 1% from entry on the correct side (above for BUY, below for SELL)
- TP2 (if provided) must be FURTHER from entry than TP1 in the trade direction
- No max distance — let TP2 be the genuinely-deeper structural target

If you can't justify a TP2, omit it. The trade runs to TP1 only.

### Required REQUIRED structure-snapshot format (in plain_english_summary)

Open plain_english_summary with exactly this section, filled with real data:

```
## Structure snapshot (4H)
**Trend state**: <classification>
**Higher highs sequence** (most recent first):
- HH at $X (date, age) — above/below prior HH at $Y
...
**Higher lows sequence** (most recent first):
...
**DEMAND zones nearby**: ...
**SUPPLY zones nearby**: ...
```

Now run the workflow and return the JSON.
"""


# Mode-specific instruction blocks injected into the unified template

ENTRY_INSTRUCTIONS = """You have NO position open. Your job: decide whether to emit
entry triggers and which direction.

Emit `entry_action: WATCH` (with `entry_triggers` populated) when ALL of:
- market_view supports a directional setup (clear trend or clean reversal)
- Price is reacting to a real zone (≥2 touches in detect_support_resistance) — not mid-range
- One of: structural retest (HL in uptrend, LH in downtrend — ideally with hidden
  divergence confirming) OR sweep-reclaim of a zone OR regular divergence
  reversal at an extreme
- No EIA/FOMC/NFP within 4h
- Entry confidence ≥ 0.60

Emit `entry_action: PASS` otherwise.

### Cross-fire consistency check (CRITICAL)

If `recent history` above shows a position was just closed because direction X
was structurally invalidated (e.g., exit reason `structural_low_reclaim` after
a SELL): you MUST justify in your `reasoning` why a new direction-X trigger is
now appropriate. The chart did not flip in 5 minutes — if the prior thesis broke,
your new triggers should reflect that. Acceptable scenarios for same-direction
re-entry:
- Re-entry at a higher-quality structural level (e.g., deeper retest, fresh sweep)
- The invalidation was actually a stop hunt and reverted (you can name the bar)
- Multi-TF context now confirms the original direction more strongly

Otherwise, prefer PASS or the OPPOSITE direction if structure now favors it.
"""

EXIT_INSTRUCTIONS = """You have an OPEN position. Your job: decide whether the thesis
that justified the entry is still valid, and write exit triggers that close the
trade when structural invalidation conditions print.

### Two outputs the trader will read

**`reasoning`** — your technical/structural read for a quant reviewer. Cite specific
levels, ATR values, ADX, OBV numbers, EMA stacks. Use jargon. Dense.

**`plain_english_summary`** — same content, translated for a trader who's NOT going to
re-derive the structure from the numbers. Required markdown sections:

```
## What's happening with this trade right now
One paragraph. Where price is relative to entry, what direction it's moving,
what's the unrealized P/L situation. NO jargon — write like you're texting the
trader: "the SELL is now ~30 pips in our favor, price is sitting just above the
strongest demand zone we've identified."

## Why I'm <holding | watching | closing>
One paragraph. WHY in plain words. Examples:
- HOLD: "The downtrend structure is still intact — we're not seeing the kind of
  bounce that would invalidate the SELL. Volume isn't confirming a reversal."
- ARMED: "I'm setting structural exits — if price reclaims [LEVEL] we cut, because
  that means the downtrend just broke and we don't want to be short into a fresh
  uptrend."
- CLOSE_NOW: "The downtrend just broke. Price reclaimed [LEVEL] which is the floor
  of our SELL thesis. Time to exit before this becomes a bigger loss."

## What will close this trade
Plain-language list of the exit triggers you set, what each means, AND the broker
stop. Example:
- "If a 1-min candle closes above $3.20 with conviction → close (that's the LH
  failing, no more downtrend)"
- "If unrealized loss hits –$80 → close (defensive floor before the full stop)"
- "If we've been in this trade more than 3 hours without working → close (likely
  a chop trap)"
- "Broker stop at $3.235 is the absolute backstop (–3% from entry)"

## What I'd watch for that would change my mind
One paragraph. If you're HOLD/ARMED, what would make you flip to CLOSE_NOW. If
you're CLOSE_NOW, what (if anything) would make you reconsider.
```

Decision values:
- `HOLD`: thesis intact, no immediate concern. Emit minimal exit_triggers
  (e.g., a hard structural floor + soft time cap).
- `ARMED`: triggers describe specific invalidation conditions; watcher waits.
- `CLOSE_NOW`: thesis is broken right now → the strategist closes the trade
  IMMEDIATELY (synchronously, no waiting). Do NOT emit `always_true` triggers
  for this — those are deprecated. Just set `exit_decision: CLOSE_NOW` and
  the trade closes within this same agent fire.

### IMPORTANT: time caps and PL floors are TIGHTEN-ONLY across fires

If you previously emitted (in a prior fire) `position_hold_hours_above: 4.0`,
the system will REJECT a new value of 5.0 (looser — extends the cap) but ACCEPT
a new value of 3.0 (tighter — closes sooner). Same for PL floors: a new
`position_unrealized_pl_below: -50` ACCEPTS over an existing -100 (tighter,
less negative) but REJECTS over an existing -30.

This is intentional. The system observed (2026-06-02) that without this rule,
the agent kept extending time caps from 4h → 5h → 8h → 12h → 24h across fires,
and a 4h cap that should have closed a stalled trade was never honored.

So: pick a time cap and PL floor you're WILLING to commit to. They become
floors, not suggestions. Subsequent fires can only tighten them.

Place exit triggers BETWEEN the current price and the broker stop. Examples
for a SELL position (broker stop is ABOVE entry):
- Structural-floor break: m1_close_above <key_level> below the broker stop
- Sweep against us:        m1_wicked_above_then_reclaimed <level>
- Time-based:              position_hold_hours_above <hours < 6h hard cap>
- Hard PL floor:           position_unrealized_pl_below <threshold>

The broker-side 3% stop is the absolute safety net. Your structural exits
should fire BEFORE the broker stop — that gives you a better exit price than
eating the full stop distance.

### Cross-fire consistency check

Your `market_view` should be consistent with the entry's market_view (in
`recent history`). If the chart genuinely changed (new structural break),
say so explicitly and recommend CLOSE_NOW. If you say "market_view: still
DOWNTREND_INTACT," the SELL is fine — don't recommend exit unless invalidation
conditions print.
"""


def _format_history_block(reviews: list[dict], runs: list[dict],
                          closes: list[dict]) -> str:
    """Compact recent-history summary to inject into the prompt."""
    out_lines: list[str] = []

    if runs:
        out_lines.append("Most recent strategist fires:")
        for r in runs[:4]:
            ran_at = r.get("ran_at")
            ts = ran_at.strftime("%H:%M") if isinstance(ran_at, datetime) else str(ran_at)[:16]
            out_lines.append(
                f"  - {ts} action={r.get('action')} dir={r.get('direction')} "
                f"setup={r.get('setup_type')} conf={r.get('confidence')}"
            )
            reason = (r.get("reasoning") or "")[:140]
            if reason:
                out_lines.append(f"    {reason}")

    if reviews:
        out_lines.append("\nMost recent exit reviews:")
        for r in reviews[:3]:
            ts = r.get("reviewed_at")
            ts = ts.strftime("%H:%M") if isinstance(ts, datetime) else str(ts)[:16]
            out_lines.append(
                f"  - {ts} dir={r.get('direction')} decision={r.get('decision')} "
                f"upl={r.get('unrealized_pl')}"
            )
            reason = (r.get("reasoning") or "")[:140]
            if reason:
                out_lines.append(f"    {reason}")

    if closes:
        out_lines.append("\nMost recently closed trades:")
        for t in closes[:3]:
            out_lines.append(
                f"  - {t.get('closed_at')} {t.get('direction')} "
                f"entry={t.get('entry_price')} exit={t.get('exit_price')} "
                f"P/L={t.get('profit_loss')} reason={t.get('exit_reason')}"
            )

    return "\n".join(out_lines) if out_lines else "(no prior context available)"


def _format_trade_context(trade: dict[str, Any], current_price: float,
                          unrealized_pl: float | None, hours_held: float) -> str:
    return f"""### Current position (this is what you're managing)
- Direction: {trade.get('direction')}
- Entry price: {float(trade['entry_price']):.4f}
- Stop price (broker-side): {float(trade['stop_price']):.4f}
- Size: {float(trade['size'])}
- Held for: {hours_held:.1f} hours
- Current price: {current_price:.4f}
- Unrealized P/L: {f"${unrealized_pl:.2f}" if unrealized_pl is not None else 'unknown'}

### Original entry reasoning (the thesis we're checking against)
{(trade.get('entry_reasoning') or '(no reasoning recorded)')[:1500]}
"""


def build_prompt(now: datetime, mode: str, open_trade: dict[str, Any] | None,
                 current_price: float | None, unrealized_pl: float | None,
                 hours_held: float | None) -> str:
    """Render the unified prompt with mode-appropriate context blocks."""
    from zoneinfo import ZoneInfo
    desk = now.astimezone(ZoneInfo("America/Mexico_City"))

    if mode == "EXIT" and open_trade is not None:
        mode_context = _format_trade_context(
            open_trade, current_price or 0.0, unrealized_pl, hours_held or 0.0,
        )
        mode_instructions = EXIT_INSTRUCTIONS
    else:
        mode_context = ("No position is currently open. You're looking for a new "
                        "entry opportunity if structure supports it.")
        mode_instructions = ENTRY_INSTRUCTIONS

    history = _format_history_block(
        _fetch_recent_exit_reviews(3),
        _fetch_recent_runs(4),
        _fetch_recently_closed_trades(3),
    )

    return (PROMPT_TEMPLATE
            .replace("{weekday}",          now.strftime("%A"))
            .replace("{now_utc}",          now.strftime("%Y-%m-%d %H:%M"))
            .replace("{now_desk}",         desk.strftime("%H:%M"))
            .replace("{mode}",             mode)
            .replace("{mode_context}",     mode_context)
            .replace("{mode_instructions}",mode_instructions)
            .replace("{history_block}",    history))


# ─── Output extraction (balanced-brace scan, same as the prior agents) ────────

def _find_balanced_json_objects(text: str) -> list[str]:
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
                if escape: escape = False
                elif ch == "\\": escape = True
                elif ch == '"': in_str = False
            else:
                if ch == '"': in_str = True
                elif ch == "{": depth += 1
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


def extract_strategist_output(text: str) -> dict[str, Any] | None:
    """Extract the strategist's JSON. Tries fenced blocks first, then a
    balanced-brace scan over the full text. Returns the latest candidate
    that parses + has at least one of (mode, market_view) keys."""
    candidates: list[str] = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates.extend(_find_balanced_json_objects(text))
    for raw in reversed(candidates):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and ("market_view" in obj or "mode" in obj):
            return obj
    return None


# ─── Main tick ────────────────────────────────────────────────────────────────

async def run_tick() -> int:
    """One unified strategist fire. Detects mode from open-position state,
    runs ONE LLM call, dispatches output to entry or exit persistence."""
    now = datetime.now(timezone.utc)
    settings = get_settings()
    run_id = f"exp_run_{uuid4().hex[:16]}"

    # Kill switch always applies (lets you halt EVERYTHING instantly)
    ok, detail = guard_kill_switch()
    log.info("pre-flight kill_switch: %s (%s)", "OK" if ok else "SKIP", detail)
    if not ok:
        return 0

    # Determine mode FIRST so we can apply mode-specific guards.
    # EXIT mode: manage open positions even outside the entry trading window.
    # ENTRY mode: only consider new entries during trading hours + within loss cap.
    trade = get_open_trade()
    mode = "EXIT" if trade else "ENTRY"

    if mode == "ENTRY":
        # Entry-only guards
        for label, fn, args in (
            ("trading_window",  guard_trading_window, (now,)),
            ("daily_loss_cap",  guard_daily_loss_cap, (now,)),
        ):
            ok, detail = fn(*args)
            log.info("pre-flight %s: %s (%s)", label, "OK" if ok else "SKIP", detail)
            if not ok:
                if label != "trading_window":
                    persist_scheduled_run(
                        action="SKIPPED",
                        skipped_at_step=label,
                        skip_reason=detail,
                        model=settings.model,
                        run_id=run_id,
                    )
                return 0

    current_price: float | None = None
    unrealized_pl: float | None = None
    hours_held: float | None = None

    if mode == "EXIT":
        deal_id = trade.get("entry_capital_deal_id")
        created_at = trade["created_at"]
        if isinstance(created_at, datetime) and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        hours_held = (now - created_at).total_seconds() / 3600.0

        # Broker reconciliation — use the watcher's robust function so
        # workingOrderId-stored deal_ids self-heal via list_positions and
        # transient API errors don't get treated as "closed externally."
        dry_run = os.environ.get("EXPERIMENTAL_NG_DRY_RUN", "0") == "1"
        pos, pos_status = fetch_broker_position_state(deal_id, trade_id=trade["trade_id"])

        if pos_status == "found_via_fallback":
            # Heal the stored deal_id so future lookups use the correct one.
            real_deal_id = ((pos or {}).get("position") or {}).get("dealId")
            if real_deal_id and real_deal_id != deal_id:
                try:
                    execute(
                        "UPDATE experimental_ng_trades SET entry_capital_deal_id = ? WHERE trade_id = ?",
                        (real_deal_id, trade["trade_id"]),
                    )
                    log.warning("healed deal_id for trade %s: %s -> %s",
                                trade["trade_id"], deal_id, real_deal_id)
                    deal_id = real_deal_id
                except Exception as e:
                    log.warning("could not heal deal_id for trade %s: %s", trade["trade_id"], e)

        elif pos_status == "not_at_broker" and not dry_run:
            log.warning("Position %s confirmed not at broker — broker-stop or manual close", deal_id)
            mark_trade_closed(
                trade["trade_id"], float(trade["stop_price"]),
                exit_reason="broker_stop_or_external",
                reasoning="Position not found at broker on strategist tick.",
            )
            replace_active_exit_triggers(trade["trade_id"], run_id)
            # Fall through to ENTRY mode now that position is gone
            mode = "ENTRY"
            trade = None

        elif pos_status == "unknown":
            # Transient broker API error. Don't touch DB; abort this tick and let
            # the next 15-min fire retry. NEVER mark closed on uncertain state.
            log.warning("broker state unknown for trade %s — aborting this strategist tick, will retry next 15 min",
                        trade["trade_id"])
            persist_scheduled_run(
                action="SKIPPED",
                skipped_at_step="broker_reconciliation_unknown",
                skip_reason=f"could not verify position state for {deal_id}",
                model=settings.model,
                run_id=run_id,
            )
            return 0

        if pos:
            details = (pos or {}).get("position", {}) or {}
            current_price = float(details.get("level") or trade["entry_price"])
            upl = details.get("upl")
            if upl is not None:
                unrealized_pl = float(upl)

    log.info("running strategist mode=%s run_id=%s", mode, run_id)

    # Build unified prompt + spawn agent
    tradelab_mcp = build_discovery_mcp_server()
    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers={"tradelab": tradelab_mcp},
        allowed_tools=list(DISCOVERY_TOOL_NAMES),
        cwd=str(PROJECT_ROOT),
    )
    prompt = build_prompt(now, mode, trade, current_price, unrealized_pl, hours_held)

    started = time.monotonic()
    final_text = ""
    tools_used = 0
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
        log.warning("strategist agent timeout")
        persist_scheduled_run(
            action="AGENT_ERROR", skip_reason="agent timeout",
            latency_ms=int((time.monotonic() - started) * 1000),
            tools_used=tools_used, model=settings.model, run_id=run_id,
        )
        return 0
    except Exception as e:
        log.exception("strategist agent error: %s", e)
        persist_scheduled_run(
            action="AGENT_ERROR", skip_reason=f"{type(e).__name__}: {e}",
            latency_ms=int((time.monotonic() - started) * 1000),
            tools_used=tools_used, model=settings.model, run_id=run_id,
        )
        return 0

    latency_ms = int((time.monotonic() - started) * 1000)
    output = extract_strategist_output(final_text)
    if output is None:
        log.warning("no parseable verdict from strategist (text len=%d)", len(final_text))
        persist_scheduled_run(
            action="AGENT_ERROR", skip_reason="no parseable verdict",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, run_id=run_id,
        )
        return 0

    market_view = output.get("market_view") or "UNKNOWN"
    declared_mode = (output.get("mode") or mode).upper()
    log.info("strategist verdict: mode=%s market_view=%s", declared_mode, market_view)

    # Dispatch by mode (use server-decided mode as source of truth, but log if agent disagreed)
    if declared_mode != mode:
        log.warning("agent declared mode=%s but server mode=%s — using server mode",
                    declared_mode, mode)

    if mode == "EXIT" and trade is not None:
        return _handle_exit_output(output, trade, current_price or float(trade["entry_price"]),
                                   unrealized_pl, hours_held or 0.0,
                                   run_id, latency_ms, tools_used, settings)

    return _handle_entry_output(output, run_id, latency_ms, tools_used, settings)


def _handle_entry_output(output: dict[str, Any], run_id: str, latency_ms: int,
                         tools_used: int, settings: Any) -> int:
    """Persist entry-mode strategist output: scheduled_run row + watch_triggers."""
    action = (output.get("entry_action") or "PASS").upper()
    triggers_in = output.get("entry_triggers") or []

    # Build a proposal dict compatible with persist_scheduled_run's expectations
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
            action="PASS", proposal=proposal,
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, run_id=run_id,
        )
        return 0

    # WATCH: replace prior ENTRY triggers, write new ones
    replaced = replace_active_triggers(INSTRUMENT, run_id)
    if replaced:
        log.info("marked %d prior entry trigger(s) REPLACED", replaced)

    confidence = float(output.get("entry_confidence") or 0)
    if confidence < 0.60:
        log.info("entry confidence %.2f below 0.60 floor — discarding triggers", confidence)
        persist_scheduled_run(
            action="PASS", proposal=proposal,
            placement_status="confidence_floor",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, run_id=run_id,
        )
        return 0

    written = 0
    fire_reasoning = output.get("reasoning") or ""
    for trig in triggers_in:
        if not isinstance(trig, dict):
            continue
        tid = persist_watch_trigger(
            parent_run_id=run_id,
            instrument=INSTRUMENT,
            trigger=trig,
            fire_reasoning=fire_reasoning,
        )
        if tid:
            written += 1
            log.info("wrote entry trigger %s: %s %s conf=%s setup=%s",
                     tid, trig.get("side"), trig.get("name"),
                     trig.get("confidence"), trig.get("setup_type"))

    persist_scheduled_run(
        action="WATCH", proposal=proposal,
        placement_status=f"{written} trigger(s) armed",
        latency_ms=latency_ms, tools_used=tools_used,
        model=settings.model, run_id=run_id,
    )
    return 0


# ─── Commitment-tightening logic ──────────────────────────────────────────────
# Time caps (`position_hold_hours_above`) and PL floors (`position_unrealized_pl_below`)
# are COMMITMENTS, not watch levels. Each strategist fire emitting a NEW value for
# either of these should only be allowed to TIGHTEN, never loosen. Otherwise the
# agent extends time caps indefinitely (observed 2026-06-02: a 4h cap got pushed
# to 24h across 50+ fires; trade ran to broker stop instead of closing structurally).
#
# Rules:
#   position_hold_hours_above:    new.hours < existing.hours        (shorter wait = tighter)
#   position_unrealized_pl_below: new.threshold > existing.threshold (less negative = tighter)

COMMITMENT_PRIMITIVES = {"position_hold_hours_above", "position_unrealized_pl_below"}


def _is_commitment_trigger(trig: dict[str, Any]) -> bool:
    """True iff every condition in the trigger is a commitment primitive
    (no structural levels mixed in)."""
    conds = trig.get("conditions") or []
    return bool(conds) and all(
        (c or {}).get("type") in COMMITMENT_PRIMITIVES for c in conds
    )


def _existing_active_commitments(trade_id: str) -> list[dict[str, Any]]:
    """Return active EXIT triggers for the trade whose conditions are
    commitment primitives. Each row includes parsed conditions."""
    try:
        rows = fetchall(
            "SELECT trigger_id, name, conditions_json "
            "FROM experimental_ng_watch_triggers "
            "WHERE status='ACTIVE' AND trigger_kind='EXIT' AND trade_id=? "
            "  AND expires_at > SYSUTCDATETIME()",
            (trade_id,),
        )
    except Exception as e:
        log.warning("could not load existing commitments: %s", e)
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            conds = json.loads(r["conditions_json"]) if r["conditions_json"] else []
        except Exception:
            conds = []
        if conds and all((c or {}).get("type") in COMMITMENT_PRIMITIVES for c in conds):
            out.append({**dict(r), "conditions": conds})
    return out


def _new_is_tighter(primitive_type: str, new_val: float, existing_val: float) -> bool:
    """Return True iff `new_val` is strictly tighter than `existing_val`
    for the given commitment primitive."""
    if primitive_type == "position_hold_hours_above":
        return new_val < existing_val  # shorter wait
    if primitive_type == "position_unrealized_pl_below":
        return new_val > existing_val  # less negative
    return False


def _extract_primitive_value(cond: dict[str, Any]) -> tuple[str, float] | None:
    """Return (primitive_type, value) for a commitment condition, or None."""
    t = (cond or {}).get("type")
    if t == "position_hold_hours_above":
        return t, float(cond.get("hours") or 0)
    if t == "position_unrealized_pl_below":
        return t, float(cond.get("threshold") or 0)
    return None


def _handle_exit_output(output: dict[str, Any], trade: dict[str, Any],
                        current_price: float, unrealized_pl: float | None,
                        hours_held: float, run_id: str, latency_ms: int,
                        tools_used: int, settings: Any) -> int:
    """Persist exit-mode strategist output. Three architectural rules:
      1) CLOSE_NOW closes the trade synchronously (no always_true trigger,
         no race with the watcher's expire-before-eval).
      2) Time caps and PL floors are TIGHTEN-ONLY across fires: new values
         that would loosen the existing commitment are silently rejected.
      3) Structural (non-commitment) triggers get replaced every fire as before.
    """
    decision = (output.get("exit_decision") or "HOLD").upper()
    confidence = float(output.get("exit_confidence") or 0)
    reasoning = (output.get("reasoning") or "")[:4000]
    triggers_in = output.get("exit_triggers") or []
    direction = (trade["direction"] or "").upper()

    log.info("exit decision: %s (conf %.2f) triggers=%d — held %.1fh @ %.4f P/L=%s",
             decision, confidence, len(triggers_in), hours_held, current_price,
             f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown")

    # Persist the exit review row first (we always record the agent's read,
    # even if the decision causes us to close synchronously below).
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

    # ─── RULE 1: CLOSE_NOW → close synchronously ────────────────────────────
    if decision == "CLOSE_NOW":
        log.warning("🚨 CLOSE_NOW — closing trade %s synchronously at $%.4f",
                    trade["trade_id"], current_price)
        try:
            close_open_trade(
                trade,
                exit_reason="strategist_close_now",
                reasoning=reasoning,
                exit_price=current_price,
                unrealized_pl=unrealized_pl,
                hours_held=hours_held,
            )
        except Exception as e:
            log.exception("synchronous CLOSE_NOW failed: %s — falling back to trigger emission", e)
        # Persist scheduled_run row reflecting the close attempt
        persist_scheduled_run(
            action="EXIT_REVIEW", proposal=proposal,
            placement_status=f"decision=CLOSE_NOW closed_synchronously",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model, run_id=run_id,
        )
        return 0

    # ─── Mirror the review to scheduled_runs for timeline view ──────────────
    persist_scheduled_run(
        action="EXIT_REVIEW", proposal=proposal,
        placement_status=f"decision={decision} triggers={len(triggers_in)}",
        latency_ms=latency_ms, tools_used=tools_used,
        model=settings.model, run_id=run_id,
    )

    # ─── RULE 2 + 3: separate commitment and structural triggers ────────────
    commitment_new: list[dict[str, Any]] = []
    structural_new: list[dict[str, Any]] = []
    for trig in triggers_in:
        if not isinstance(trig, dict):
            continue
        if _is_commitment_trigger(trig):
            commitment_new.append(trig)
        else:
            structural_new.append(trig)

    # Structural triggers: REPLACE all existing non-commitment EXIT triggers
    # for this trade, then write the new structural set. This preserves the
    # existing commitment triggers (they live untouched).
    try:
        replaced_struct = execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'REPLACED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND trigger_kind = 'EXIT' AND trade_id = ? "
            "  AND NOT EXISTS ("
            "    SELECT 1 FROM (VALUES "
            "      ('position_hold_hours_above'), "
            "      ('position_unrealized_pl_below')"
            "    ) AS commits(t) "
            "    WHERE CHARINDEX('\"type\": \"' + commits.t + '\"', conditions_json) > 0"
            "  )",
            (f"superseded by exit review {run_id}"[:500], trade["trade_id"]),
        )
        if replaced_struct:
            log.info("replaced %d structural exit trigger(s); commitments preserved", replaced_struct)
    except Exception as e:
        log.warning("structural-only replacement failed: %s — falling back to noop", e)

    # ─── Write structural triggers ──────────────────────────────────────────
    written = 0
    for trig in structural_new:
        tid = persist_exit_trigger(
            trade_id=trade["trade_id"],
            parent_run_id=run_id,
            instrument=INSTRUMENT,
            trigger=trig,
            fire_reasoning=reasoning,
            direction=direction,
        )
        if tid:
            written += 1
            log.info("wrote structural exit trigger %s: %s", tid, trig.get("name"))

    # ─── Write commitment triggers — TIGHTEN-ONLY ───────────────────────────
    existing_commitments = _existing_active_commitments(trade["trade_id"])

    def _find_existing_of_type(ptype: str) -> tuple[dict, float] | None:
        for e in existing_commitments:
            for c in e["conditions"]:
                pv = _extract_primitive_value(c)
                if pv and pv[0] == ptype:
                    return e, pv[1]
        return None

    for trig in commitment_new:
        conds = trig.get("conditions") or []
        if len(conds) != 1:
            # Commitment triggers should be one primitive per trigger. Skip
            # multi-condition ones to keep the tighten-only logic clean.
            log.warning("skipping commitment trigger with %d conditions: %s",
                        len(conds), trig.get("name"))
            continue
        pv = _extract_primitive_value(conds[0])
        if pv is None:
            continue
        ptype, new_val = pv

        existing = _find_existing_of_type(ptype)
        if existing is None:
            # No existing of this type; write fresh
            tid = persist_exit_trigger(
                trade_id=trade["trade_id"], parent_run_id=run_id,
                instrument=INSTRUMENT, trigger=trig,
                fire_reasoning=reasoning, direction=direction,
            )
            if tid:
                written += 1
                log.info("wrote new commitment trigger %s: %s (%s=%s)",
                         tid, trig.get("name"), ptype, new_val)
            continue

        existing_row, existing_val = existing
        if _new_is_tighter(ptype, new_val, existing_val):
            # Tighten: mark old REPLACED, write new
            try:
                execute(
                    "UPDATE experimental_ng_watch_triggers SET status='REPLACED', "
                    "cancelled_reason=? WHERE trigger_id=?",
                    (f"tightened to {new_val} (was {existing_val})"[:500],
                     existing_row["trigger_id"]),
                )
            except Exception as e:
                log.warning("could not mark old commitment REPLACED: %s", e)
            tid = persist_exit_trigger(
                trade_id=trade["trade_id"], parent_run_id=run_id,
                instrument=INSTRUMENT, trigger=trig,
                fire_reasoning=reasoning, direction=direction,
            )
            if tid:
                written += 1
                log.info("TIGHTENED %s: %s -> %s (was %s)",
                         ptype, existing_row["name"], new_val, existing_val)
        else:
            # Looser or equal — REJECT silently, log it
            log.info("rejected looser commitment %s=%s (existing %s=%s stays in place)",
                     ptype, new_val, existing_row["name"], existing_val)

    # NOTE: Target extension is now WATCHER-DRIVEN, not strategist-driven.
    # The strategist sets BOTH TPs at entry time (trade.take_profit and
    # trade.take_profit_2). When the watcher detects 80% progress to TP1,
    # it mechanically moves the broker TP to TP2 and tightens the stop —
    # no LLM call required. See watcher.maybe_apply_extension().
    log.info("exit tick complete: structural=%d commitment_changes=%d total_written=%d",
             len(structural_new), len(commitment_new), written)
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("experimental_ng_strategist tick start at %s UTC",
             datetime.now(timezone.utc).isoformat())
    try:
        return asyncio.run(run_tick())
    except Exception as e:
        log.exception("crashed: %s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
