"""Experimental NG entry agent.

Hourly scan of NATURALGAS for SMC-style structural entries (HL retest with
volume / OBV confirmation, demand-zone reactions, etc.). When a clean entry
fires, places a trade DIRECTLY at Capital.com with a broker-side stop —
deliberately bypassing TradeLab-Backend's PositionMonitor + DCA so the
experiment is isolated from production trading state.

Persistence: experimental_ng_trades (this entry creates the row).
The exit agent (experimental_ng_exit.py) takes over once the position is open.

Pre-flight guards (all must pass before discovery runs):
  - One position at a time: skip if any experimental_ng_trades.status='OPEN'
  - Daily loss cap: skip if >= MAX_LOSING_TRADES_PER_DAY losses today
  - Global kill switch via EXPERIMENTAL_NG_ENABLED env var (default 1)
  - Dry-run mode via EXPERIMENTAL_NG_DRY_RUN env var (default 0)

Run as:  python -m src.agents.experimental_ng_entry
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone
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


log = logging.getLogger("experimental_ng_entry")

INSTRUMENT = "NATURALGAS"
SIZE = 100.0
STOP_PCT = 0.03                # 3% from entry — generous for NG volatility
MAX_LOSING_TRADES_PER_DAY = 2
TRADING_WINDOW_START_UTC = dtime(10, 0)
TRADING_WINDOW_END_UTC   = dtime(17, 30)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


# ─── Pre-flight guards ───────────────────────────────────────────────────────

def guard_kill_switch() -> tuple[bool, str]:
    if os.environ.get("EXPERIMENTAL_NG_ENABLED", "1") != "1":
        return False, "EXPERIMENTAL_NG_ENABLED env var is not '1' — pipeline disabled"
    return True, ""


def guard_trading_window(now: datetime) -> tuple[bool, str]:
    if now.weekday() >= 5:
        return False, f"weekend ({now.strftime('%A')})"
    t = now.time()
    if not (TRADING_WINDOW_START_UTC <= t < TRADING_WINDOW_END_UTC):
        return False, (f"outside window "
                       f"{TRADING_WINDOW_START_UTC.strftime('%H:%M')}-"
                       f"{TRADING_WINDOW_END_UTC.strftime('%H:%M')} UTC")
    return True, ""


def guard_no_open_position() -> tuple[bool, str]:
    """Only check the experimental pipeline's own DB state. Manual entries
    and positions from other models on the same Capital.com account are
    deliberately ignored — the experimental pipeline runs in isolation.

    Post-2026-06-03: table was renamed `experimental_ng_trades` → `experimental_trades`
    with an instrument column. This legacy function is kept ONLY for the
    /experimental-ng/run manual endpoint; it scopes to NATURALGAS to match
    legacy semantics. New code paths use experimental.guards.no_open_position."""
    try:
        row = fetchone(
            "SELECT COUNT(*) AS cnt FROM experimental_trades "
            "WHERE status = 'OPEN' AND instrument = 'NATURALGAS'",
        )
        cnt = int(row.get("cnt") or 0) if row else 0
        if cnt > 0:
            return False, f"{cnt} experimental_ng_trades already OPEN"
        return True, ""
    except DbUnavailable as e:
        return False, f"db_unavailable on open-position check: {e}"


def guard_daily_loss_cap(now: datetime) -> tuple[bool, str]:
    try:
        row = fetchone(
            "SELECT COUNT(*) AS cnt FROM experimental_ng_trades "
            "WHERE closed_at >= CAST(CAST(SYSUTCDATETIME() AS DATE) AS DATETIME2) "
            "AND profit_loss IS NOT NULL AND profit_loss < 0",
        )
        n_losses = int(row.get("cnt") or 0) if row else 0
        if n_losses >= MAX_LOSING_TRADES_PER_DAY:
            return False, (f"daily loss cap hit: {n_losses} losing trade(s) today "
                           f"(cap = {MAX_LOSING_TRADES_PER_DAY})")
        return True, f"{n_losses} losing trade(s) today"
    except DbUnavailable as e:
        return False, f"db_unavailable on daily-loss check: {e}"


# ─── Prompt construction ─────────────────────────────────────────────────────

DISCOVERY_PROMPT_TEMPLATE = """You are reviewing NATURALGAS for a structural / Smart Money Concepts (SMC) entry.

### Current time
{weekday}, {now_utc} UTC ({now_desk} UTC-6 desk time)

### Split-brain architecture — YOU ARE THE STRATEGIST, NOT THE EXECUTOR
You do NOT place trades. You emit `watch_triggers` describing the conditions
under which an entry should fire. A separate watcher polls those triggers every
60 seconds against LIVE M1 candles from Capital.com and executes the trade the
moment ALL conditions of a trigger evaluate true.

This means: you should err toward NAMING triggers when structure is interesting
(even if entry isn't quite right yet) instead of returning PASS. A clear
sweep-reclaim setup that hasn't printed yet is worth a watch trigger; the
watcher will catch the actual print when it happens.

### This is an EXPERIMENTAL pipeline
Different rules than the production scout:
- You are looking for STRUCTURAL setups: HH/HL sequences, divergence-confirmed exhaustion, demand-zone reactions, sweep-reclaim at zones
- Single instrument: NATURALGAS only
- Hold window: open-ended (no fixed exit time — a separate exit agent will manage)
- Size FIXED at 100 (set by the watcher — do NOT include size in trigger.trade)
- Stop placement: RECOMMEND a structural stop in `trade.stop_price` on each trigger.
  Place it just past the swing point / zone edge that would actually invalidate the
  setup — NOT a fixed percentage. The watcher clamps your stop to **1%–5% from entry**
  for safety: if you propose tighter than 1% (spread/noise will whip you out) or wider
  than 5% (catastrophic risk per trade), the system falls back to the 3% default.
  If you don't propose one, the 3% default applies.

### Your workflow

**Step 0 — Anchor in current price.** Most of the tools you call return the most
recent H1 close as their "current price," which can be up to 60 min stale. Before
you start the structural read, get a fresh price reading from M15 (15-min stale at
worst):
- `fetch_historical_candles(NATURALGAS, MINUTE_15, 8)` — last 2 hours of M15 bars.
  Use the **latest close** as your reference "current price" throughout this review.
  If you see the H4/Daily tools reporting a slightly older price (because they read
  H1), mentally adjust — your true now-price is the most recent M15 close.

1. Read multi-TF structure:
   - `detect_structural_sequence(NATURALGAS, DAY, 60)` — is the daily trend intact?
   - `detect_structural_sequence(NATURALGAS, HOUR_4, 80)` — what's the 4H structure?
   - `get_higher_tf_summary(NATURALGAS)` — EMA stacks + ADX on 4H/1D/1W

2. Find demand/supply zones:
   - `detect_support_resistance(NATURALGAS, DAY)` — strong daily zones
   - `detect_support_resistance(NATURALGAS, HOUR_4)` — 4H zones near current price

3. Check for momentum exhaustion / accumulation:
   - `detect_volume_divergence(NATURALGAS, DAY, 60)` — returns 4 patterns: regular bearish/bullish
     (reversal signals at trend ends) AND hidden bearish/bullish (continuation signals during
     pullbacks). Hidden bullish (price HL, OBV LL) is the textbook confirmation for a BUY at a
     HL retest; hidden bearish (price LH, OBV HH) confirms a SELL at a LH retest.
   - `detect_volume_divergence(NATURALGAS, HOUR_4, 80)` — same four patterns on 4H
   - `get_indicator_series(NATURALGAS, HOUR_4, OBV, 20)` — OBV trend
   - `get_indicator_series(NATURALGAS, HOUR_4, RSI14, 20)` — RSI extremes

4. Check immediate price action:
   - `detect_candle_patterns(NATURALGAS, HOUR_4, 10)` — rejection at zone?
   - `fetch_historical_candles(NATURALGAS, HOUR, 30)` — recent bars

5. Final guards:
   - `get_open_positions` — confirm no other NG position open
   - `eia_next_release(NATURALGAS)` — block if EIA release within 4h
   - `forex_factory_calendar` — high-impact events in next 4h?

### Decision criteria — name watch triggers when structure is actionable

Emit a `WATCH` verdict (with `watch_triggers` populated) when ALL of:
- Multi-TF structure has a coherent setup direction (daily trend supports it, 4H aligned)
- A specific, namable structural condition would justify the entry (sweep-reclaim of a zone, HL retest with hidden divergence, LH retest with hidden divergence, breakout with retest, regular divergence at trend extreme)
- Price is at or approaching a real zone (>=2 touches in detect_support_resistance) — not mid-range
- No EIA / FOMC / NFP within 4h
- Confidence in the THESIS >= 0.60

If conditions for entry are ALREADY met right now, emit a trigger with a single `always_true` condition — the watcher fires on its next tick (~60s). Use this for setups that print on the current bar.

### Trigger condition grammar (closed enum — pick from these types only)

The watcher evaluates each trigger's conditions deterministically against LIVE M1 from Capital.com. ALL conditions in a trigger must be true (logical AND) for it to fire. Available primitives:

```
always_true                                   — fires next watcher tick
price_above        { level: number }          — live mid > level
price_below        { level: number }          — live mid < level
price_in_range     { low: number, high: number }
m1_close_above     { level: number }          — last closed M1 close > level
m1_close_below     { level: number }
m1_is_bullish                                 — last M1: close > open
m1_is_bearish                                 — last M1: close < open
m1_body_pct_above       { pct: 0..1 }         — body/range >= pct
m1_lower_wick_above     { pct: 0..1 }         — lower-wick/range >= pct (defended low)
m1_upper_wick_above     { pct: 0..1 }         — upper-wick/range >= pct (rejected high)
m1_wicked_below_then_reclaimed
  { level: number, window_bars: int (default 15) }
  — within last N M1 bars at least one wicked through `level`, AND most recent close back ABOVE.
    Textbook SWEEP_RECLAIM_DEMAND.
m1_wicked_above_then_reclaimed
  { level: number, window_bars: int }
  — inverse, SWEEP_RECLAIM_SUPPLY.
m1_volume_above_avg
  { ratio: float (default 1.5), lookback_bars: int (default 10) }
  — last M1 volume >= ratio × avg of prior N bars.
```

You can stack 2-4 conditions to make a precise setup. Example trigger for a sweep-reclaim BUY at $3.2935, with structural stop just below the sweep low at $3.275:

```
{
  "name": "sweep_reclaim_3.2935",
  "side": "BUY",
  "setup_type": "SWEEP_RECLAIM_DEMAND",
  "confidence": 0.70,
  "expires_in_minutes": 240,
  "conditions": [
    {"type": "m1_wicked_below_then_reclaimed", "level": 3.2935, "window_bars": 15},
    {"type": "m1_is_bullish"},
    {"type": "m1_body_pct_above", "pct": 0.50}
  ],
  "trade": {
    "stop_price": 3.275
  }
}
```

### Structural stop placement guidance

For each trigger, set `trade.stop_price` to the level that would invalidate the SETUP, not the trend. Examples:

| Setup | Where to anchor the stop |
|---|---|
| `SWEEP_RECLAIM_DEMAND` (BUY) | Just below the sweep low (the wick that hunted stops) |
| `SWEEP_RECLAIM_SUPPLY` (SELL) | Just above the sweep high |
| `STRUCTURAL_HL_RETEST` (BUY) | Just below the HL price (HL − 0.3 × 4H ATR is common) |
| `STRUCTURAL_LH_RETEST` (SELL) | Just above the LH price (LH + 0.3 × 4H ATR) |
| `BREAKOUT_RETEST` (BUY) | Just below the broken level (now turned support) |
| `DIVERGENCE_REVERSAL_TOP` (SELL) | Just above the divergence high |
| `DIVERGENCE_REVERSAL_BOTTOM` (BUY) | Just below the divergence low |

The stop should be placed such that IF it's hit, the structural thesis is genuinely broken — not somewhere arbitrary based on dollar risk. The 1%–5% clamp is a safety bound, not a guideline. Aim for the structural level first; if it falls outside [1%, 5%], either tighten the setup or use the default by omitting `stop_price`.

You can emit MULTIPLE triggers per fire (for the same direction or both directions): the watcher fires the FIRST one to match and cancels the rest. Use this for "either X or Y entry, whichever happens first."

### Output contract — return ONLY this JSON

```json
{
  "action": "WATCH" | "PASS",
  "direction": "BUY" | "SELL" | "BOTH" | null,
  "setup_type": "STRUCTURAL_HL_RETEST" | "STRUCTURAL_LH_RETEST" | "SWEEP_RECLAIM_DEMAND" | "SWEEP_RECLAIM_SUPPLY" | "DIVERGENCE_REVERSAL_TOP" | "DIVERGENCE_REVERSAL_BOTTOM" | "BREAKOUT_RETEST" | null,
  "confidence": 0.0,
  "reasoning": "One paragraph. Technical / structural. Cite specific zones, prices, divergences, EMA stacks, ADX numbers, the structural sequence. Use trading jargon — this is for an experienced reader.",
  "plain_english_summary": "Markdown, 3–6 short paragraphs. ACCESSIBLE language. Structure: (1) **Structure snapshot** — REQUIRED — bullet-list format showing trend_state, HH sequence with timestamps/ages and 'above/below prior HH' comparisons, HL sequence the same way, DEMAND zones nearby with touches/recency, SUPPLY zones nearby with touches/recency. Use the format shown below. (2) **What's happening now** — where price is + how that compares to recent action. (3) **Why I'm watching / why I'm not** — the simple reasoning. (4) **What I'm watching for** — describe the trigger(s) in plain English (e.g., 'I want to see price wick under $3.29 and reclaim on a strong-body bullish M1 — that's the sweep-reclaim'). (5) **What would change my mind** — concrete price zones + signals that would invalidate the thesis before the trigger fires.",
  "watch_triggers": [
    {
      "name": "human-readable name",
      "side": "BUY" | "SELL",
      "setup_type": "...",
      "confidence": 0.0..1.0,
      "expires_in_minutes": 60..720,
      "conditions": [ {"type": "...", ...}, ... ],
      "trade": {
        "stop_price": <structural invalidation level, clamped to 1%-5% from entry>
      }
    }
  ]
}
```

If action=PASS, omit watch_triggers (or set to []). Confidence < 0.60 → triggers will be discarded by the runtime even if emitted, so don't waste them.

### REQUIRED format for the Structure snapshot section

The plain_english_summary MUST OPEN with a markdown section formatted exactly like this (use real data from your tool calls — these are example numbers):

```
## Structure snapshot (4H)

**Trend state**: UPTREND_INTACT

**Higher highs sequence** (most recent first):
- HH at $3.29 (May 28, 18h ago) — above prior HH at $3.10
- HH at $3.10 (May 20, 9d ago) — above prior HH at $3.01
- HH at $3.01 (May 14, 15d ago)

**Higher lows sequence** (most recent first):
- HL at $3.00 (May 24, 5d ago) — above prior HL at $2.95
- HL at $2.95 (May 14, 15d ago) — above prior HL at $2.83
- HL at $2.83 (May 7, 22d ago)

**DEMAND zones nearby**:
- $2.99 – $3.01 (3 touches, last 4 bars ago) — primary HL retest target
- $2.79 – $2.83 (4 touches, last 18 bars ago) — deeper structural zone

**SUPPLY zones nearby**:
- $3.29 – $3.30 (2 touches, last 0 bars ago) — current location, just broken above
- $3.31 – $3.35 (weekly EMA50 + 1W rejection band)
```

After that section, write the rest of the plain-English narrative (What's happening now / Why I'm not or am trading / etc.). The Structure snapshot is the foundation; the narrative builds on it.

Now run the workflow and return the JSON."""


def build_prompt(now: datetime) -> str:
    """Substitute the three time placeholders into the prompt body. Uses
    str.replace (not str.format) so the prompt's JSON examples and trigger
    grammar (which contain literal `{` and `}`) don't get interpreted as
    format placeholders."""
    from zoneinfo import ZoneInfo
    desk = now.astimezone(ZoneInfo("America/Mexico_City"))
    return (DISCOVERY_PROMPT_TEMPLATE
            .replace("{weekday}",  now.strftime("%A"))
            .replace("{now_utc}",  now.strftime("%Y-%m-%d %H:%M"))
            .replace("{now_desk}", desk.strftime("%H:%M")))


# ─── Verdict extraction ──────────────────────────────────────────────────────

def _find_balanced_json_objects(text: str) -> list[str]:
    """Walk the text and return every top-level balanced {...} substring. Used
    when the agent emits JSON without a code fence OR with nested braces (the
    bare-regex fallback can't handle nested objects like watch_triggers). We
    parse each candidate as JSON; non-JSON blocks are just skipped by callers."""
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
            # Reached end without closing — give up on this candidate
            break
    return out


def extract_verdict(text: str) -> dict[str, Any] | None:
    """Extract the agent's JSON verdict from its final text. Tries, in order:
      1. Fenced ```json ... ``` blocks (cheapest, most common)
      2. Balanced-brace scan over the full text (handles bare JSON and
         JSON-with-nested-objects like our watch_triggers array)
    Returns the LATEST (most-recent) candidate that parses + has 'action'."""
    candidates: list[str] = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates.extend(_find_balanced_json_objects(text))

    # Try newest-first (agent usually puts the final answer last).
    for raw in reversed(candidates):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "action" in obj:
            return obj
    return None


# ─── Trade placement + persistence ───────────────────────────────────────────

STOP_PCT_MIN = 0.01  # 1% — tighter and spread/noise whips you out
STOP_PCT_MAX = 0.05  # 5% — wider and one trade can do real damage

# Take-profit minimum distance only (no max). The stop has a max because
# it caps per-trade RISK; the TP doesn't need a max because it's reward we
# WANT to capture. A structurally far target (a weekly zone, say) is fine —
# trade just runs longer; structural exit triggers fire earlier if the
# thesis breaks before price reaches the TP. Capping it would force the
# agent to pick a closer-than-structural target for no good reason.
TP_PCT_MIN = 0.01  # 1% — closer than this and the TP fills on spread/noise


def compute_stop_price(direction: str, entry_price: float) -> float:
    """3% stop (default fallback). BUY: stop below entry; SELL: stop above entry."""
    if direction.upper() == "BUY":
        return round(entry_price * (1.0 - STOP_PCT), 4)
    return round(entry_price * (1.0 + STOP_PCT), 4)


def resolve_stop_price(
    direction: str,
    entry_price: float,
    agent_stop: float | None,
) -> tuple[float, str]:
    """Decide which stop to actually send to the broker.

    If the agent recommended a structural stop and it's within [1%, 5%] of
    entry on the right side of the trade, use it. Otherwise fall back to the
    3% default and log why. Returns (stop_price, source_label) where source
    is 'agent' or 'default_3pct' or 'fallback_*' for audit/log clarity.
    """
    direction = direction.upper()
    default_stop = compute_stop_price(direction, entry_price)

    if agent_stop is None:
        return default_stop, "default_3pct"

    try:
        agent_stop_f = float(agent_stop)
    except (TypeError, ValueError):
        log.warning("agent stop %r not numeric — falling back to 3%%", agent_stop)
        return default_stop, "fallback_nonnumeric"

    # Side sanity: BUY stop must be BELOW entry; SELL stop must be ABOVE entry.
    if direction == "BUY" and agent_stop_f >= entry_price:
        log.warning("agent stop %.4f >= entry %.4f on a BUY — falling back to 3%%",
                    agent_stop_f, entry_price)
        return default_stop, "fallback_wrong_side"
    if direction == "SELL" and agent_stop_f <= entry_price:
        log.warning("agent stop %.4f <= entry %.4f on a SELL — falling back to 3%%",
                    agent_stop_f, entry_price)
        return default_stop, "fallback_wrong_side"

    # Distance bounds: must be in [1%, 5%] of entry.
    distance_pct = abs(entry_price - agent_stop_f) / entry_price
    if distance_pct < STOP_PCT_MIN:
        log.warning("agent stop %.4f is %.2f%% from entry — under %.0f%% floor, falling back to 3%%",
                    agent_stop_f, distance_pct * 100, STOP_PCT_MIN * 100)
        return default_stop, "fallback_too_tight"
    if distance_pct > STOP_PCT_MAX:
        log.warning("agent stop %.4f is %.2f%% from entry — over %.0f%% ceiling, falling back to 3%%",
                    agent_stop_f, distance_pct * 100, STOP_PCT_MAX * 100)
        return default_stop, "fallback_too_wide"

    log.info("using agent-recommended stop %.4f (%.2f%% from entry)",
             agent_stop_f, distance_pct * 100)
    return round(agent_stop_f, 4), "agent"


def resolve_take_profit(
    direction: str,
    entry_price: float,
    agent_tp: float | None,
) -> tuple[float | None, str]:
    """Decide which take-profit to send to the broker. Returns (tp_or_None, source).

    Source labels: 'agent' (used) | 'omitted' (none provided) | 'fallback_*' (rejected).
    Unlike the stop, the TP is *optional* — if the agent doesn't recommend one or it
    fails validation, the trade runs without a TP and exits structurally via triggers
    or the broker stop. We never invent a default TP.
    """
    direction = direction.upper()
    if agent_tp is None:
        return None, "omitted"

    try:
        tp_f = float(agent_tp)
    except (TypeError, ValueError):
        log.warning("agent TP %r not numeric — omitting", agent_tp)
        return None, "fallback_nonnumeric"

    # Side sanity: BUY TP must be ABOVE entry; SELL TP must be BELOW entry.
    if direction == "BUY" and tp_f <= entry_price:
        log.warning("agent TP %.4f <= entry %.4f on a BUY — omitting", tp_f, entry_price)
        return None, "fallback_wrong_side"
    if direction == "SELL" and tp_f >= entry_price:
        log.warning("agent TP %.4f >= entry %.4f on a SELL — omitting", tp_f, entry_price)
        return None, "fallback_wrong_side"

    # Minimum distance only — no max. Reward distance is the agent's call.
    distance_pct = abs(entry_price - tp_f) / entry_price
    if distance_pct < TP_PCT_MIN:
        log.warning("agent TP %.4f is %.2f%% from entry — under %.0f%% floor, omitting",
                    tp_f, distance_pct * 100, TP_PCT_MIN * 100)
        return None, "fallback_too_close"

    log.info("using agent-recommended TP %.4f (%.2f%% from entry)",
             tp_f, distance_pct * 100)
    return round(tp_f, 4), "agent"


def place_via_broker(proposal: dict[str, Any], dry_run: bool) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Place the trade at Capital.com directly with a broker-side stop.
    Returns (placement_result, broker_confirmation). On dry run, returns mocked
    response without hitting the broker.

    Reads optional `proposal["stop_price_override"]` for the agent's structural
    stop; falls back to the 3% default if missing, malformed, or out of bounds.
    """
    direction = proposal["direction"].upper()
    entry_price = float(proposal["entry_price"])
    stop_price, stop_source = resolve_stop_price(
        direction, entry_price, proposal.get("stop_price_override"),
    )
    take_profit, tp_source = resolve_take_profit(
        direction, entry_price, proposal.get("take_profit_override"),
    )

    if dry_run:
        log.warning("[DRY RUN] would place %s NATURALGAS size=%.1f entry≈%.4f stop=%.4f tp=%s",
                    direction, SIZE, entry_price, stop_price,
                    f"{take_profit:.4f}" if take_profit is not None else "none")
        return ({
            "status": "dry_run",
            "size": SIZE,
            "stop_price": stop_price,
            "take_profit": take_profit,
            "entry_price_target": entry_price,
        }, None)

    try:
        with CapitalComClient() as cap:
            placement = cap.create_position(
                epic=INSTRUMENT, direction=direction, size=SIZE,
                stop_level=stop_price, profit_level=take_profit,
            )
            deal_ref = placement.get("dealReference")
            confirmation = None
            if deal_ref:
                try:
                    confirmation = cap.get_deal_confirmation(deal_ref)
                except CapitalComError as e:
                    log.warning("confirmation lookup failed: %s", e)

            # Detect broker REJECTION — the working order was created but
            # not executed (e.g., concurrent-position limits, margin, etc.)
            # Without this guard, persist_trade would write a fictional
            # OPEN row with no real position behind it, and the watcher's
            # next tick would falsely "close" the phantom trade. Observed
            # 2026-06-03 — 2 of 4 trades that day were broker-rejected
            # and got fictional CLOSED records.
            deal_status = (confirmation or {}).get("dealStatus")
            if deal_status and deal_status != "ACCEPTED":
                log.warning("Capital.com REJECTED working order %s (dealStatus=%s) — not persisting trade",
                            deal_ref, deal_status)
                return ({
                    "status":    "rejected",
                    "size":      SIZE,
                    "stop_price": stop_price,
                    "take_profit": take_profit,
                    "broker_response": placement,
                    "reject_reason": (confirmation or {}).get("reason") or deal_status,
                }, confirmation)

            return ({
                "status":    "placed",
                "size":      SIZE,
                "stop_price": stop_price,
                "take_profit": take_profit,
                "broker_response": placement,
            }, confirmation)
    except CapitalComError as e:
        log.exception("Capital.com placement failed: %s", e)
        return ({
            "status":     "broker_error",
            "size":       SIZE,
            "stop_price": stop_price,
            "take_profit": take_profit,
            "error":      str(e),
        }, None)


def persist_scheduled_run(
    *,
    action: str,                      # 'WATCH' | 'PASS' | 'SKIPPED' | 'AGENT_ERROR' | (legacy 'TRADE')
    proposal: dict[str, Any] | None = None,
    skipped_at_step: str | None = None,
    skip_reason: str | None = None,
    trade_id: str | None = None,
    placement_status: str | None = None,
    latency_ms: int | None = None,
    tools_used: int | None = None,
    model: str | None = None,
    run_id: str | None = None,
) -> str:
    """Insert a row into experimental_ng_scheduled_runs. Fire-and-forget on
    persistence failure (must not break the scout's main flow). Returns the
    run_id that was used (either the one caller passed, or a freshly generated
    one) so watch triggers can be linked back to this fire."""
    run_id = run_id or f"exp_run_{uuid4().hex[:16]}"
    direction = (proposal or {}).get("direction")
    setup_type = (proposal or {}).get("setup_type")
    entry_price = (proposal or {}).get("entry_price")
    confidence = (proposal or {}).get("confidence")
    reasoning = ((proposal or {}).get("reasoning") or "")[:4000] or None
    plain = ((proposal or {}).get("plain_english_summary") or "") or None

    sql = """
        INSERT INTO experimental_ng_scheduled_runs (
            run_id, instrument, action, direction, setup_type, entry_price, confidence,
            reasoning, plain_english_summary, skipped_at_step, skip_reason,
            trade_id, placement_status, latency_ms, tools_used, model
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    try:
        execute(sql, (
            run_id, INSTRUMENT, action.upper(),
            direction, setup_type,
            float(entry_price) if entry_price is not None else None,
            float(confidence) if confidence is not None else None,
            reasoning, plain,
            skipped_at_step, (skip_reason or "")[:500] or None,
            trade_id, placement_status,
            latency_ms, tools_used, model,
        ))
    except Exception as e:
        log.warning("could not persist scheduled run: %s", e)
    return run_id


def replace_active_triggers(instrument: str, new_run_id: str) -> int:
    """Before writing this fire's triggers, mark all currently ACTIVE
    ENTRY triggers for the instrument as REPLACED. A fresh scout fire
    supersedes its prior read of the market, so the prior fire's pending
    entry triggers are stale even if not yet expired.

    CRITICAL: only replaces ENTRY triggers — EXIT triggers belong to the
    exit strategist and an entry fire must NOT wipe them. (Bug fixed
    2026-06-02 after entry agent's replace clobbered live exit triggers
    that were protecting an open position.)

    Returns count replaced.
    """
    try:
        return execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'REPLACED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'ENTRY'",
            (f"superseded by run_id={new_run_id}"[:500], instrument),
        )
    except Exception as e:
        log.warning("replace_active_triggers failed: %s", e)
        return 0


def persist_watch_trigger(
    *,
    parent_run_id: str,
    instrument: str,
    trigger: dict[str, Any],
    fire_reasoning: str | None,
) -> str | None:
    """Insert one watch trigger row. Returns trigger_id on success, None on
    failure (logged). Caller usually doesn't need to do anything on failure —
    a missing trigger row means we won't fire the trade, which is fail-safe."""
    trigger_id = f"trig_{uuid4().hex[:16]}"
    try:
        name = (trigger.get("name") or "unnamed")[:200]
        side = (trigger.get("side") or "").upper()
        if side not in ("BUY", "SELL"):
            log.warning("trigger %s rejected: invalid side %s", trigger_id, side)
            return None

        setup_type = (trigger.get("setup_type") or None)
        confidence = trigger.get("confidence")
        confidence_f = float(confidence) if confidence is not None else None

        # expires_at: either explicit ISO timestamp from agent, or relative minutes
        expires_at: datetime
        if trigger.get("expires_at"):
            expires_at = datetime.fromisoformat(str(trigger["expires_at"]).replace("Z", "+00:00"))
        else:
            mins = int(trigger.get("expires_in_minutes") or 240)
            # Floor: 1 min (for trade-now). Cap: 720 min (12 hours).
            mins = max(1, min(mins, 720))
            expires_at = datetime.now(timezone.utc) + timedelta(minutes=mins)

        conditions = trigger.get("conditions") or []
        if not isinstance(conditions, list):
            log.warning("trigger %s rejected: conditions must be a list", trigger_id)
            return None

        trade = trigger.get("trade") or {}
        trade_size = trade.get("size")
        trade_stop = trade.get("stop_price")
        trade_tp = trade.get("take_profit")
        trade_tp_2 = trade.get("take_profit_2")  # optional second target for laddered extension

        execute(
            """
            INSERT INTO experimental_ng_watch_triggers (
                trigger_id, parent_run_id, expires_at, instrument, name, side,
                setup_type, confidence, conditions_json,
                trade_size, trade_stop_price, trade_take_profit, trade_take_profit_2,
                reasoning
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trigger_id, parent_run_id, expires_at, instrument, name, side,
                setup_type, confidence_f, json.dumps(conditions),
                float(trade_size) if trade_size is not None else None,
                float(trade_stop) if trade_stop is not None else None,
                float(trade_tp) if trade_tp is not None else None,
                float(trade_tp_2) if trade_tp_2 is not None else None,
                (fire_reasoning or "")[:4000] or None,
            ),
        )
        return trigger_id
    except Exception as e:
        log.warning("could not persist trigger %s: %s", trigger_id, e)
        return None


def persist_trade(
    trade_id: str,
    proposal: dict[str, Any],
    placement: dict[str, Any],
    confirmation: dict[str, Any] | None,
    latency_ms: int,
    tools_used: int,
) -> None:
    """Insert the entry into experimental_ng_trades."""
    direction = proposal["direction"].upper()
    entry_price = float(proposal["entry_price"])
    stop_price = placement.get("stop_price") or compute_stop_price(direction, entry_price)
    take_profit = placement.get("take_profit")  # None if agent didn't recommend / was rejected
    # Second target (TP2) is purely structural — passed through the trigger and stored
    # so the watcher can mechanically extend TP1→TP2 + lock 50% profit when progress
    # to TP1 reaches 80%. ONE move per trade; see sql/012_take_profit_2.sql.
    take_profit_2 = proposal.get("take_profit_2_override")
    confidence = float(proposal.get("confidence") or 0.0)
    setup_type = proposal.get("setup_type") or "UNKNOWN"
    reasoning = (proposal.get("reasoning") or "")[:4000]

    # Position lookup REQUIRES the executed deal's dealId. Capital.com's
    # GET /confirms/{dealReference} response is confusingly inconsistent:
    # the top-level `dealId` field actually contains the WORKING ORDER ID
    # (the same as dealReference, without the "o_" prefix). The REAL
    # position dealId lives at affectedDeals[0].dealId. This was confirmed
    # on 2026-06-03 after a string of false-close trades caused by the
    # watcher fetching GET /positions/{workingOrderId} and 404-ing.
    #
    # Resolution order (FIXED for correctness):
    #   1. affectedDeals[0].dealId — the executed POSITION dealId (correct)
    #   2. top-level dealId — fallback only (often = workingOrderId, wrong)
    #   3. dealReference — absolute last resort
    deal_id = None
    if confirmation:
        affected = confirmation.get("affectedDeals") or []
        if isinstance(affected, list) and affected:
            deal_id = (affected[0] or {}).get("dealId")
        if not deal_id:
            deal_id = confirmation.get("dealId")
            if deal_id:
                log.warning("trade %s using top-level confirmation.dealId — "
                            "may be workingOrderId; watcher will auto-heal if needed", trade_id)
    if not deal_id:
        deal_id = (placement.get("broker_response") or {}).get("dealReference")
        log.warning("trade %s falling back to dealReference (no usable dealId in confirmation) — "
                    "watcher will recover via list_positions on first exit tick", trade_id)
    raw_resp = json.dumps({
        "placement": placement,
        "confirmation": confirmation,
    }, default=str)[:1990]

    # If confirmation has a real fill price, prefer that over the agent's estimate
    fill_price = (confirmation or {}).get("level") or (confirmation or {}).get("price") or entry_price

    sql = """
        INSERT INTO experimental_ng_trades (
            trade_id, direction, entry_setup_type, entry_price, size, stop_price,
            take_profit, take_profit_2, entry_confidence, entry_reasoning, entry_capital_deal_id,
            entry_capital_response, status, agent_latency_ms, agent_tools_used
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
    """
    try:
        execute(sql, (
            trade_id, direction, setup_type, float(fill_price), SIZE, stop_price,
            float(take_profit) if take_profit is not None else None,
            float(take_profit_2) if take_profit_2 is not None else None,
            confidence, reasoning, deal_id, raw_resp,
            latency_ms, tools_used,
        ))
        log.info("persisted experimental trade %s status=%s deal_id=%s stop=%.4f tp=%s tp2=%s",
                 trade_id, placement.get("status"), deal_id, stop_price,
                 f"{take_profit:.4f}" if take_profit is not None else "none",
                 f"{take_profit_2:.4f}" if take_profit_2 is not None else "none")
    except Exception as e:
        log.warning("could not persist experimental trade %s: %s", trade_id, e)


# ─── Main orchestrator ───────────────────────────────────────────────────────

async def run_tick() -> int:
    """Scheduled scout fire (every 15 min during the trading window).

    NEW MODEL (split-brain): this agent does NOT place trades. It analyzes
    structure, emits watch_triggers describing conditions that, if met on
    M1, should fire an entry. The watcher (experimental_ng_watcher.py) polls
    those triggers every 60s, fetches live M1 from Capital.com, and places
    the trade when ALL conditions of a trigger evaluate true.

    Every run is persisted to experimental_ng_scheduled_runs (timeline view).
    Active triggers from prior fires are marked REPLACED before this fire's
    triggers are written — only the most-recent thesis is live at any time.
    """
    now = datetime.now(timezone.utc)
    settings = get_settings()
    run_id = f"exp_run_{uuid4().hex[:16]}"

    # Pre-flight chain — persist skip with the failing step name
    for label, fn, args in (
        ("kill_switch",       guard_kill_switch,       ()),
        ("trading_window",    guard_trading_window,    (now,)),
        ("no_open_position",  guard_no_open_position,  ()),
        ("daily_loss_cap",    guard_daily_loss_cap,    (now,)),
    ):
        ok, detail = fn(*args)
        log.info("pre-flight %s: %s (%s)", label, "OK" if ok else "SKIP", detail)
        if not ok:
            # We don't persist kill_switch or trading_window skips — those are
            # high-volume noise (kill_switch off = no scout activity; window
            # closed = systemd timer just shouldn't have fired). All other
            # pre-flight skips ARE meaningful and worth keeping.
            if label not in ("kill_switch", "trading_window"):
                persist_scheduled_run(
                    action="SKIPPED",
                    skipped_at_step=label,
                    skip_reason=detail,
                    model=settings.model,
                    run_id=run_id,
                )
            return 0

    log.info("running discovery (run_id=%s)", run_id)

    # Spawn discovery agent
    tradelab_mcp = build_discovery_mcp_server()
    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers={"tradelab": tradelab_mcp},
        allowed_tools=list(DISCOVERY_TOOL_NAMES),
        cwd=str(PROJECT_ROOT),
    )

    prompt = build_prompt(now)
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
        log.warning("discovery agent timeout")
        persist_scheduled_run(
            action="AGENT_ERROR",
            skip_reason="agent timeout",
            latency_ms=int((time.monotonic() - started) * 1000),
            tools_used=tools_used,
            model=settings.model,
            run_id=run_id,
        )
        return 0
    except Exception as e:
        log.exception("discovery agent error: %s", e)
        persist_scheduled_run(
            action="AGENT_ERROR",
            skip_reason=f"{type(e).__name__}: {e}",
            latency_ms=int((time.monotonic() - started) * 1000),
            tools_used=tools_used,
            model=settings.model,
            run_id=run_id,
        )
        return 0

    latency_ms = int((time.monotonic() - started) * 1000)
    proposal = extract_verdict(final_text)
    if proposal is None:
        log.warning("no parseable verdict from agent (final_text len=%d)", len(final_text))
        persist_scheduled_run(
            action="AGENT_ERROR",
            skip_reason="no parseable verdict",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model,
            run_id=run_id,
        )
        return 0

    action = (proposal.get("action") or "PASS").upper()
    triggers_in = proposal.get("watch_triggers") or []
    log.info("agent verdict: action=%s triggers=%d setup=%s conf=%s reasoning=%s",
             action, len(triggers_in),
             proposal.get("setup_type"), proposal.get("confidence"),
             (proposal.get("reasoning") or "")[:200])

    # PASS: just persist the run, no triggers
    if action == "PASS" or not triggers_in:
        persist_scheduled_run(
            action="PASS", proposal=proposal,
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model,
            run_id=run_id,
        )
        return 0

    # WATCH: supersede prior triggers, then write this fire's triggers.
    # The agent's `action` should be "WATCH" but we accept anything non-PASS
    # with a non-empty triggers list (forgiving the legacy "TRADE" string).
    replaced = replace_active_triggers(INSTRUMENT, run_id)
    if replaced:
        log.info("marked %d prior trigger(s) as REPLACED", replaced)

    confidence = float(proposal.get("confidence") or 0)
    if confidence < 0.60:
        log.info("confidence %.2f below 0.60 floor — discarding triggers", confidence)
        persist_scheduled_run(
            action="PASS", proposal=proposal,
            placement_status="confidence_floor",
            latency_ms=latency_ms, tools_used=tools_used,
            model=settings.model,
            run_id=run_id,
        )
        return 0

    written = 0
    fire_reasoning = proposal.get("reasoning") or ""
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
            log.info("wrote trigger %s: %s %s conf=%s setup=%s expires_in=%s min",
                     tid, trig.get("side"), trig.get("name"),
                     trig.get("confidence"), trig.get("setup_type"),
                     trig.get("expires_in_minutes"))

    persist_scheduled_run(
        action="WATCH", proposal=proposal,
        placement_status=f"{written} trigger(s) armed",
        latency_ms=latency_ms, tools_used=tools_used,
        model=settings.model,
        run_id=run_id,
    )
    log.info("entry tick complete run_id=%s triggers_written=%d", run_id, written)
    return 0


async def run_discovery_for_api() -> dict[str, Any]:
    """Manual / on-demand discovery run — same agent flow as the scheduled tick
    but READ-ONLY. Returns the full verdict including the plain-English summary.

    Differences vs run_tick():
      - No trading-window or weekday guard (user can run any time)
      - No auto-place at the broker (user reads the verdict and decides)
      - Returns the proposal as a dict instead of side-effecting to DB / broker

    Pre-flight still checks for an existing OPEN experimental position so we
    don't return spurious "consider entering" advice while one's live.
    """
    now = datetime.now(timezone.utc)

    open_ok, open_detail = guard_no_open_position()
    if not open_ok:
        return {
            "action": "PASS",
            "direction": None,
            "entry_price": None,
            "setup_type": None,
            "confidence": 0.0,
            "reasoning": f"Pre-flight skip: {open_detail}",
            "plain_english_summary": (
                "**No new entry possible right now** — there's already an open experimental "
                "NATURALGAS trade. The exit agent is managing it. Wait for that trade to close "
                "before requesting a fresh discovery."
            ),
            "metadata": {"skipped": True, "reason": open_detail, "ran_at_utc": now.isoformat()},
        }

    settings = get_settings()
    tradelab_mcp = build_discovery_mcp_server()
    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers={"tradelab": tradelab_mcp},
        allowed_tools=list(DISCOVERY_TOOL_NAMES),
        cwd=str(PROJECT_ROOT),
    )

    prompt = build_prompt(now)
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
        return {
            "action": "PASS",
            "direction": None, "entry_price": None, "setup_type": None, "confidence": 0.0,
            "reasoning": "Agent timed out.",
            "plain_english_summary": (
                "**Agent timed out** before returning a verdict. This is usually a transient issue "
                "(slow tool call, API throttling). Please try again."
            ),
            "metadata": {"error": "timeout", "ran_at_utc": now.isoformat()},
        }
    except Exception as e:
        log.exception("manual discovery error: %s", e)
        return {
            "action": "PASS",
            "direction": None, "entry_price": None, "setup_type": None, "confidence": 0.0,
            "reasoning": f"Agent error: {type(e).__name__}: {e}",
            "plain_english_summary": (
                f"**Agent error** ({type(e).__name__}). Please try again — if the error persists, "
                "check the claude-sdk-agent service logs."
            ),
            "metadata": {"error": str(e), "ran_at_utc": now.isoformat()},
        }

    latency_ms = int((time.monotonic() - started) * 1000)
    proposal = extract_verdict(final_text)
    if proposal is None:
        return {
            "action": "PASS",
            "direction": None, "entry_price": None, "setup_type": None, "confidence": 0.0,
            "reasoning": "Agent returned unparseable output.",
            "plain_english_summary": (
                "**Agent returned no parseable verdict.** Please try again."
            ),
            "metadata": {
                "error": "no_parseable_verdict", "ran_at_utc": now.isoformat(),
                "latency_ms": latency_ms, "tools_used": tools_used,
                "raw_text_preview": (final_text or "")[:500],
            },
        }

    proposal["metadata"] = {
        "ran_at_utc":  now.isoformat(),
        "latency_ms":  latency_ms,
        "tools_used":  tools_used,
        "model":       settings.model,
    }
    # Backfill plain_english_summary if the agent forgot to include it
    if not proposal.get("plain_english_summary"):
        proposal["plain_english_summary"] = (
            "_(The agent did not produce a plain-English summary. See the technical reasoning above.)_"
        )
    return proposal


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("experimental_ng_entry tick start at %s UTC", datetime.now(timezone.utc).isoformat())
    try:
        return asyncio.run(run_tick())
    except Exception as e:
        log.exception("crashed: %s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
