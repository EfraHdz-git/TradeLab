"""DiscoveryTrader — multi-instrument hourly orchestrator.

Replaces the 4H NatGas-only scout (natgas_trader.py) with a generalized
hourly version covering 6 instruments: NATURALGAS, OIL_CRUDE, GOLD,
SILVER, US100, US500.

Triggered by systemd timer at the top of every hour during the trading
window (10:00–17:00 UTC weekdays). For each instrument:

  1. Pre-flight guards — already-open position? trading window? hour
     idempotency? holiday?
  2. Spawn discovery agent with CLAUDE-discovery.md system prompt + a
     per-instrument user turn (catalog of allowed playbooks + fundamentals
     workflow + hold window + full size).
  3. Parse agent output: action=TRADE|PASS + setup details.
  4. If action=PASS → persist to agent_signals.
  5. If action=TRADE → POST to /analyze-signal for reviewer gate.
  6. If reviewer ALLOW → scale size by confidence tier, POST to
     /api/NatGasAgentTrading/signal (loopback-only, generic endpoint).
  7. Persist everything to agent_signals.

Run as:  python -m src.agents.discovery_trader
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

from ..config import get_settings
from ..db import DbUnavailable, execute, fetchall, fetchone
from ..tools.registry import DISCOVERY_TOOL_NAMES, build_discovery_mcp_server


log = logging.getLogger("discovery_trader")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DISCOVERY_PROMPT_PATH = PROJECT_ROOT / "CLAUDE-discovery.md"

TIMEFRAME = "H1"
STRATEGY_TAG = "DiscoveryAgent"
HOLDING_WINDOW_MINUTES = 2 * 60   # 2-hour minimum expected hold

# Trading window in UTC (matches user's 04:00–11:00 UTC-6 = 10:00–17:00 UTC).
# Add a 30-min tail at the end so the 17:03 timer fire still qualifies.
TRADING_WINDOW_START_UTC = dtime(10, 0)
TRADING_WINDOW_END_UTC = dtime(17, 30)


# ─── Per-instrument configuration ────────────────────────────────────────────

# Universal playbooks (apply to every instrument unless explicitly overridden).
# These already exist in src/playbooks/.
UNIVERSAL_PLAYBOOKS = [
    "TREND_PULLBACK_EMA",
    "BREAKOUT_RETEST",
    "CANDLE_REVERSAL_AT_LEVEL",
    "SWEEP_RECLAIM_REVERSAL",
]


@dataclass
class InstrumentConfig:
    instrument: str
    full_size: float                     # 100% confidence size (matches tradingsettings.json EventEntry)
    timeframe_code: str                  # placement-system timeframe code; e.g., "60" for H1
    take_profit_r: float                 # default exit R for compute_risk_setup
    playbooks: list[str]                 # full list of allowed playbook names
    fundamentals_workflow: str           # human-readable workflow for the user-turn prompt
    skip_if_open_count: int = 1          # skip if N+ open positions on this instrument


INSTRUMENT_CONFIGS: dict[str, InstrumentConfig] = {
    "NATURALGAS": InstrumentConfig(
        instrument="NATURALGAS",
        full_size=1500.0,                # tradingsettings.json EventEntry/Gasbert PositionSize
        timeframe_code="60",
        take_profit_r=1.0,               # PositionMonitor InstrumentConfig.NATURALGAS.TakeProfitR
        playbooks=UNIVERSAL_PLAYBOOKS + [
            "FVG_CONTINUATION",
            "STORAGE_REPORT_RECLAIM_FADE",
        ],
        fundamentals_workflow=(
            "ALWAYS call: eia_next_release (NG storage report timing — Thu 14:30 UTC), "
            "finnhub_news_search (NG/LNG/freeze-off headlines, last 6h), "
            "get_weather_demand_forecast (HDD/CDD anomaly — supporting context only), "
            "get_tropical_outlook (Jun-Nov GoM storm threat). "
            "Hard rule: never propose 4h before through 30min after the EIA NG Storage release."
        ),
    ),
    "OIL_CRUDE": InstrumentConfig(
        instrument="OIL_CRUDE",
        full_size=20.0,
        timeframe_code="60",
        take_profit_r=0.5,
        playbooks=UNIVERSAL_PLAYBOOKS + [
            "FVG_CONTINUATION",
            "EIA_RECLAIM_FADE",
            "OPEC_HEADLINE_FADE",
        ],
        fundamentals_workflow=(
            "ALWAYS call: eia_next_release (Petroleum Status Report — Wed 14:30 UTC), "
            "finnhub_news_search (oil/OPEC/Saudi/Russia/geopolitical headlines, last 6h). "
            "Hard rule: never propose 4h before through 30min after the EIA Petroleum release. "
            "Coordinated OPEC headlines (multiple sources confirming) = trend, not fade."
        ),
    ),
    "GOLD": InstrumentConfig(
        instrument="GOLD",
        full_size=1.5,
        timeframe_code="60",
        take_profit_r=0.5,
        playbooks=UNIVERSAL_PLAYBOOKS + [
            "FVG_CONTINUATION",
            "GOLD_HTF_LEVEL_MEAN_REVERSION",
        ],
        fundamentals_workflow=(
            "ALWAYS call: forex_factory_calendar (USD events — NFP, CPI, FOMC, retail sales). "
            "finnhub_news_search (gold/USD/Fed headlines, last 6h) — coverage is reasonable. "
            "DXY direction matters: gold reversals at HTF levels need DXY at an opposing extreme. "
            "Round numbers ($1900, $1950, $2000, $50 increments) are particularly strong levels."
        ),
    ),
    "SILVER": InstrumentConfig(
        instrument="SILVER",
        full_size=60.0,
        timeframe_code="60",
        take_profit_r=0.5,
        playbooks=UNIVERSAL_PLAYBOOKS + [
            "FVG_CONTINUATION",
            "SILVER_OVERSHOOT_REVERSION",
        ],
        fundamentals_workflow=(
            "ALWAYS call: forex_factory_calendar (USD events). "
            "Silver leads/lags gold — check gold's direction first via get_higher_tf_summary('GOLD'). "
            "finnhub_news_search coverage is sparse for silver — empty results are expected, not a block reason."
        ),
    ),
    "US100": InstrumentConfig(
        instrument="US100",
        full_size=0.3,
        timeframe_code="60",
        take_profit_r=0.5,
        # FVG_CONTINUATION explicitly excluded — research showed weak edge on indices
        playbooks=UNIVERSAL_PLAYBOOKS + [
            "OPENING_DRIVE",
            "GAP_FILL",
            "OPENING_RANGE_BREAKOUT",
            "EMA_RECLAIM_AFTER_FLUSH",
            "FOMC_REVERSAL",
            "EARNINGS_REACTION_INDEX",
            "VWAP_REJECTION",
            "TREND_DAY_CONTINUATION",
            "CHOPPY_DAY_AVOIDANCE",
        ],
        fundamentals_workflow=(
            "ALWAYS call: get_market_session (cash open at 13:30 UTC — many index playbooks "
            "are session-specific), forex_factory_calendar (USD events). "
            "finnhub_news_search (megacap earnings: NVDA/MSFT/AAPL/GOOGL/META/AMZN/TSLA/AVGO; "
            "Fed commentary; tech-sector headlines, last 6h). "
            "US100 is heavily megacap-weighted — single-name news moves the index."
        ),
    ),
    "US500": InstrumentConfig(
        instrument="US500",
        full_size=1.5,
        timeframe_code="60",
        take_profit_r=0.5,
        playbooks=UNIVERSAL_PLAYBOOKS + [
            "OPENING_DRIVE",
            "GAP_FILL",
            "OPENING_RANGE_BREAKOUT",
            "EMA_RECLAIM_AFTER_FLUSH",
            "FOMC_REVERSAL",
            "VWAP_REJECTION",
            "TREND_DAY_CONTINUATION",
            "CHOPPY_DAY_AVOIDANCE",
        ],
        fundamentals_workflow=(
            "ALWAYS call: get_market_session (cash open at 13:30 UTC), "
            "forex_factory_calendar (USD events — NFP, CPI, FOMC). "
            "finnhub_news_search (broad-market headlines, last 6h). "
            "US500 is broader than US100 — single-name news has muted impact; sector rotation matters more."
        ),
    ),
}


# ─── Confidence-tiered sizing ────────────────────────────────────────────────

def confidence_tier_multiplier(confidence: float) -> float:
    """Return position-size multiplier given confidence.

    < 0.55  -> 0.0 (PASS — agent should not have proposed TRADE; safety net)
    0.55-0.65 -> 0.50 (50%)
    0.65-0.80 -> 0.75 (75%)
    >= 0.80  -> 1.00 (100%)
    """
    if confidence < 0.55:
        return 0.0
    if confidence < 0.65:
        return 0.50
    if confidence < 0.80:
        return 0.75
    return 1.00


def scaled_size(full_size: float, confidence: float) -> float:
    raw = full_size * confidence_tier_multiplier(confidence)
    # Round to a reasonable precision for fractional-size instruments (gold=1.5, US100=0.3, etc.)
    if full_size >= 100:
        return float(round(raw))
    if full_size >= 1:
        return float(round(raw, 2))
    return float(round(raw, 4))


# ─── Pre-flight guards ───────────────────────────────────────────────────────

def guard_trading_window(now: datetime) -> tuple[bool, str]:
    t = now.time()
    if TRADING_WINDOW_START_UTC <= t < TRADING_WINDOW_END_UTC:
        return True, f"in window ({t.strftime('%H:%M')} UTC)"
    return False, (
        f"outside trading window "
        f"({TRADING_WINDOW_START_UTC.strftime('%H:%M')}–{TRADING_WINDOW_END_UTC.strftime('%H:%M')} UTC); "
        f"current = {t.strftime('%H:%M')} UTC"
    )


def guard_weekday(now: datetime) -> tuple[bool, str]:
    # Mon=0 .. Fri=4; skip Sat/Sun
    if now.weekday() >= 5:
        return False, f"weekend ({now.strftime('%A')})"
    return True, ""


def guard_open_position(instrument: str, max_open: int) -> tuple[bool, str]:
    """Skip if there's already an open trade on this instrument (any strategy)."""
    try:
        row = fetchone(
            "SELECT COUNT(*) AS cnt FROM trades WHERE instrument = ? AND status = 'OPEN'",
            (instrument,),
        )
        cnt = int(row.get("cnt") or 0) if row else 0
        if cnt >= max_open:
            return False, f"{cnt} open {instrument} position(s) — skipping"
        return True, f"{cnt} open positions"
    except DbUnavailable as e:
        return False, f"db_unavailable on position check: {e}"


def guard_hour_idempotency(instrument: str, now: datetime) -> tuple[bool, str]:
    """Skip if we already ran discovery for this instrument within the current
    hour (e.g., systemd Persistent=true catching up after a reboot)."""
    try:
        # Look for any agent_signals row in the last 50 min for this instrument
        row = fetchone(
            """SELECT TOP 1 signal_id, generated_at
               FROM agent_signals
               WHERE instrument = ?
                 AND generated_at >= DATEADD(minute, -50, SYSUTCDATETIME())
               ORDER BY generated_at DESC""",
            (instrument,),
        )
        if row:
            return False, f"already ran for {instrument} at {row['generated_at']}"
        return True, ""
    except DbUnavailable as e:
        # Don't block on DB error — better to risk a duplicate than miss a signal
        return True, f"db_unavailable on idempotency check (proceeding): {e}"


# ─── Prompt construction ─────────────────────────────────────────────────────

def build_user_prompt(cfg: InstrumentConfig, now: datetime) -> str:
    """Build the per-instrument user turn that augments the generic system prompt."""
    from zoneinfo import ZoneInfo
    desk_tz = ZoneInfo("America/Mexico_City")
    now_desk = now.astimezone(desk_tz)
    weekday_name = now.strftime("%A")
    playbook_list = "\n".join(f"  - {p}" for p in cfg.playbooks)

    return f"""### Current time
  - {weekday_name}, {now.strftime('%Y-%m-%d %H:%M')} UTC ({now_desk.strftime('%H:%M')} UTC-6 desk time)

### This review
- Instrument: **{cfg.instrument}**
- Timeframe: **H1** (a 1-hour candle just closed)
- Hold window (typical): {HOLDING_WINDOW_MINUTES} minutes
- Take-profit R for compute_risk_setup: {cfg.take_profit_r}
- Full position size (100% confidence): {cfg.full_size}  (you do NOT output size; system scales by your confidence tier)

### Allowed playbook catalog for {cfg.instrument}
You may ONLY propose TRADE with `setup_type` matching one of these names:
{playbook_list}

If no playbook matches cleanly, PASS. Don't invent a setup_type.

### Fundamentals workflow specific to {cfg.instrument}
{cfg.fundamentals_workflow}

---

A new H1 candle just closed. Scan current price action against the {len(cfg.playbooks)}-playbook catalog, decide TRADE or PASS, and output the JSON verdict per the contract. If TRADE, use compute_risk_setup with `r_multiple={cfg.take_profit_r}` to fill in stop_price and target_price."""


# ─── Verdict extraction ──────────────────────────────────────────────────────

def extract_discovery_verdict(text: str) -> dict[str, Any] | None:
    """Pull the last JSON block containing 'action' from the agent's final text."""
    json_blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if not json_blocks:
        bare = re.findall(r"\{[^{}]*\"action\"[^{}]*\}", text, re.DOTALL)
        json_blocks = bare
    for block in reversed(json_blocks):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict) and "action" in obj:
                return obj
        except json.JSONDecodeError:
            continue
    return None


# ─── Reviewer call ───────────────────────────────────────────────────────────

async def call_reviewer(cfg: InstrumentConfig, proposal: dict[str, Any], now: datetime) -> dict[str, Any]:
    """POST to /analyze-signal with a constructed payload matching SignalReviewRequest."""
    settings = get_settings()
    host = settings.host if settings.host != "0.0.0.0" else "127.0.0.1"
    analyst_url = f"http://{host}:{settings.port}/analyze-signal"

    payload = {
        "signal": {
            "strategy": STRATEGY_TAG,
            "instrument": cfg.instrument,
            "direction": proposal.get("direction", "BUY"),
            "entry_price": float(proposal.get("entry_price") or 0),
            "position_size": scaled_size(cfg.full_size, float(proposal.get("confidence") or 0.5)),
            "account": {"id": "na", "label": STRATEGY_TAG},
            "triggered_at": now.isoformat(),
            "indicators": {},
            "ml_output": {
                "model": STRATEGY_TAG,
                "confidence": float(proposal.get("confidence") or 0.5),
                "event_type": proposal.get("setup_type"),
            },
            "entry_reason": (
                f"{proposal.get('setup_type')}_{proposal.get('direction')}_"
                f"conf{int((proposal.get('confidence') or 0) * 100)}"
            ),
            "expected_holding_minutes": HOLDING_WINDOW_MINUTES,
        },
        "filter_results": {
            "counter_trend": {"enabled_as_gate": False, "would_have": "PASS"},
            "ema9_distance": {"enabled_as_gate": False, "would_have": "PASS"},
        },
        "context": {
            "open_positions_count": 0,
            "todays_pnl_usd": 0.0,
            "losses_today_same_direction": 0,
        },
    }

    async with httpx.AsyncClient(timeout=400.0) as client:
        resp = await client.post(analyst_url, json=payload)
    resp.raise_for_status()
    return resp.json()


# ─── Trade placement ─────────────────────────────────────────────────────────

async def place_trade(cfg: InstrumentConfig, proposal: dict[str, Any]) -> dict[str, Any]:
    """POST to /api/NatGasAgentTrading/signal (loopback-only generic endpoint).
    Despite the URL name, it accepts any instrument."""
    tradelab_url = os.environ.get("TRADELAB_BACKEND_URL", "http://127.0.0.1:5010")

    direction = proposal["direction"].upper()
    confidence = float(proposal.get("confidence") or 0)
    size = scaled_size(cfg.full_size, confidence)

    payload = {
        "signal_type": "LONG" if direction == "BUY" else "SHORT",
        "instrument": cfg.instrument,
        "timeframe": cfg.timeframe_code,
        "entry_price": float(proposal["entry_price"]),
        "size": size,
        "entry_reason": (
            f"{proposal.get('setup_type')}_{direction}_"
            f"conf{int(confidence * 100)}_size{int(confidence_tier_multiplier(confidence) * 100)}pct"
        ),
        "trade_id": f"discovery_{cfg.instrument.lower()}_{uuid4().hex[:12]}",
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as c:
            r = await c.post(
                f"{tradelab_url}/api/NatGasAgentTrading/signal",
                json=payload,
                headers={"Content-Type": "application/json"},
            )
        if r.status_code >= 400:
            return {"error": f"HTTP {r.status_code}", "body": r.text[:500],
                    "client_trade_id": payload["trade_id"], "size_used": size}
        return {
            "status": "placed",
            "response": r.json() if r.headers.get("content-type", "").startswith("application/json")
                else {"raw": r.text},
            "client_trade_id": payload["trade_id"],
            "size_used": size,
        }
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}",
                "client_trade_id": payload["trade_id"], "size_used": size}


# ─── Persistence ─────────────────────────────────────────────────────────────

def persist_signal(
    signal_id: str,
    cfg: InstrumentConfig,
    now: datetime,
    candle_close_at: datetime,
    proposal: dict[str, Any],
    latency_ms: int,
    tools_used: int,
    fail_open: bool,
    reviewer_result: dict[str, Any] | None = None,
    placement_result: dict[str, Any] | None = None,
) -> None:
    action = (proposal.get("action") or "PASS").upper()
    direction = proposal.get("direction")
    setup_type = proposal.get("setup_type")
    entry = proposal.get("entry_price")
    stop = proposal.get("stop_price")
    target = proposal.get("target_price")
    confidence = proposal.get("confidence")
    reasoning = (proposal.get("reasoning") or "")[:4000]

    reviewer_review_id = (reviewer_result or {}).get("review_id")
    reviewer_verdict = (reviewer_result or {}).get("verdict")
    reviewer_reasoning = ((reviewer_result or {}).get("reasoning") or "")[:2000] or None

    placed = 0
    trade_id = None
    placement_error = None
    position_size_recorded = None
    if placement_result:
        if placement_result.get("status") == "placed":
            placed = 1
            position_size_recorded = placement_result.get("size_used")
            resp = placement_result.get("response", {}) or {}
            trade_id = resp.get("trade_id") or (resp.get("data", {}) or {}).get("trade_id")
        else:
            placement_error = (placement_result.get("error") or "")[:500]
            position_size_recorded = placement_result.get("size_used")

    trade_outcome = None
    outcome_written_at: str | None = None
    if action == "PASS":
        trade_outcome = "NO_TRADE"
        outcome_written_at = now.isoformat()
    elif reviewer_verdict == "BLOCK":
        trade_outcome = "BLOCKED"
        outcome_written_at = now.isoformat()
    elif placed == 0 and placement_error:
        trade_outcome = "NO_TRADE"
        outcome_written_at = now.isoformat()

    sql = """
        INSERT INTO agent_signals (
            signal_id, generated_at, instrument, timeframe, candle_close_at,
            action, direction, setup_type, entry_price, stop_price, target_price,
            position_size, confidence, reasoning, tools_used, latency_ms, fail_open,
            reviewer_review_id, reviewer_verdict, reviewer_reasoning,
            placed, trade_id, placement_error,
            trade_outcome, outcome_written_at
        ) VALUES (
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?,
            ?, ?
        )
    """
    params = (
        signal_id, now, cfg.instrument, TIMEFRAME, candle_close_at,
        action, direction, setup_type, entry, stop, target,
        position_size_recorded, confidence, reasoning, tools_used, latency_ms,
        1 if fail_open else 0,
        reviewer_review_id, reviewer_verdict, reviewer_reasoning,
        placed, trade_id, placement_error,
        trade_outcome, outcome_written_at,
    )
    try:
        execute(sql, params)
        log.info("[%s] persisted signal %s action=%s setup=%s verdict=%s placed=%s size=%s",
                 cfg.instrument, signal_id, action, setup_type,
                 reviewer_verdict, placed, position_size_recorded)
    except Exception as e:
        log.warning("[%s] could not persist signal %s: %s", cfg.instrument, signal_id, e)


# ─── Per-instrument tick ─────────────────────────────────────────────────────

async def run_instrument_tick(cfg: InstrumentConfig, now: datetime) -> None:
    """Run discovery for a single instrument. Errors are logged but don't propagate
    so one instrument's failure doesn't stop the others."""
    candle_close_at = now.replace(minute=0, second=0, microsecond=0)
    if now.minute < 5:
        # Tick fires at HH:03; the just-closed bar is HH:00 → close was at HH:00.
        pass
    signal_id = f"sig_{uuid4().hex[:12]}"

    try:
        # Pre-flight
        for label, fn, args in (
            ("open_position",   guard_open_position,    (cfg.instrument, cfg.skip_if_open_count)),
            ("hour_idempotent", guard_hour_idempotency, (cfg.instrument, now)),
        ):
            ok, detail = fn(*args)
            log.info("[%s] pre-flight %s: %s (%s)", cfg.instrument, label, "OK" if ok else "SKIP", detail)
            if not ok:
                # Don't persist a row for skipped pre-flight conditions — keeps the table clean
                return

        # Build prompt
        try:
            prompt_system = DISCOVERY_PROMPT_PATH.read_text(encoding="utf-8")
        except Exception as e:
            log.error("[%s] could not read CLAUDE-discovery.md: %s", cfg.instrument, e)
            return

        prompt = build_user_prompt(cfg, now)
        settings = get_settings()
        tradelab_mcp = build_discovery_mcp_server()
        options = ClaudeAgentOptions(
            model=settings.model,
            max_turns=settings.max_agent_turns,
            mcp_servers={"tradelab": tradelab_mcp},
            allowed_tools=list(DISCOVERY_TOOL_NAMES),
            cwd=str(PROJECT_ROOT),
            system_prompt=prompt_system,
        )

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
            log.warning("[%s] discovery agent timeout", cfg.instrument)
            fail_open = True
        except Exception as e:
            log.exception("[%s] discovery agent error: %s", cfg.instrument, e)
            fail_open = True

        latency_ms = int((time.monotonic() - started) * 1000)
        proposal = extract_discovery_verdict(final_text) if final_text else None

        if proposal is None:
            log.warning("[%s] no parseable verdict from discovery agent", cfg.instrument)
            persist_signal(
                signal_id, cfg, now, candle_close_at,
                {"action": "PASS", "reasoning": "discovery agent produced no parseable JSON (fail-closed)"},
                latency_ms=latency_ms, tools_used=tools_used, fail_open=True,
            )
            return

        action = (proposal.get("action") or "PASS").upper()
        if action != "TRADE":
            persist_signal(signal_id, cfg, now, candle_close_at, proposal,
                           latency_ms, tools_used, fail_open)
            log.info("[%s] PASS (setup=%s): %s",
                     cfg.instrument, proposal.get("setup_type"),
                     (proposal.get("reasoning") or "")[:120])
            return

        # TRADE proposed — validate fields
        required = ("direction", "entry_price", "stop_price", "target_price", "setup_type")
        if any(proposal.get(k) in (None, "", 0) for k in required):
            log.warning("[%s] TRADE proposal missing fields; treating as PASS. prop=%s",
                        cfg.instrument, proposal)
            proposal["action"] = "PASS"
            proposal["reasoning"] = (proposal.get("reasoning") or "") + \
                " | CONVERTED TO PASS: missing required fields"
            persist_signal(signal_id, cfg, now, candle_close_at, proposal,
                           latency_ms, tools_used, fail_open)
            return

        # Confidence floor — agent shouldn't propose < 0.55, but defensive
        confidence = float(proposal.get("confidence") or 0)
        if confidence < 0.55:
            log.info("[%s] TRADE proposal at conf %.2f below floor; converting to PASS",
                     cfg.instrument, confidence)
            proposal["action"] = "PASS"
            proposal["reasoning"] = (proposal.get("reasoning") or "") + \
                f" | CONVERTED TO PASS: confidence {confidence:.2f} below 0.55 floor"
            persist_signal(signal_id, cfg, now, candle_close_at, proposal,
                           latency_ms, tools_used, fail_open)
            return

        log.info("[%s] TRADE proposed: %s @ %.6f (setup=%s, conf=%.2f) → reviewer",
                 cfg.instrument, proposal["direction"], float(proposal["entry_price"]),
                 proposal["setup_type"], confidence)

        # Reviewer
        try:
            reviewer_result = await call_reviewer(cfg, proposal, now)
        except Exception as e:
            log.warning("[%s] reviewer call failed: %s — treating as BLOCK", cfg.instrument, e)
            reviewer_result = {
                "verdict": "BLOCK",
                "review_id": f"local_rev_fail_{uuid4().hex[:12]}",
                "reasoning": f"reviewer call failed: {type(e).__name__}: {e}",
            }

        if reviewer_result.get("verdict") != "ALLOW":
            persist_signal(signal_id, cfg, now, candle_close_at, proposal,
                           latency_ms, tools_used, fail_open, reviewer_result=reviewer_result)
            log.info("[%s] reviewer %s — not placing trade",
                     cfg.instrument, reviewer_result.get("verdict"))
            return

        # Place
        log.info("[%s] reviewer ALLOWed — placing trade with confidence-tiered size",
                 cfg.instrument)
        placement = await place_trade(cfg, proposal)
        persist_signal(signal_id, cfg, now, candle_close_at, proposal,
                       latency_ms, tools_used, fail_open,
                       reviewer_result=reviewer_result, placement_result=placement)
        if placement.get("status") == "placed":
            log.info("[%s] trade placed: %s (size=%s)",
                     cfg.instrument, placement.get("client_trade_id"),
                     placement.get("size_used"))
        else:
            log.warning("[%s] trade placement failed: %s",
                        cfg.instrument, placement.get("error"))

    except Exception as e:
        log.exception("[%s] unhandled error in run_instrument_tick: %s", cfg.instrument, e)


# ─── Main orchestrator ───────────────────────────────────────────────────────

async def run_tick() -> int:
    """Loop over all instruments at this tick. Each instrument's failure is
    isolated so one bad instrument doesn't block the others."""
    now = datetime.now(timezone.utc)

    # Top-level guards
    ok, detail = guard_weekday(now)
    if not ok:
        log.info("skipping all instruments: %s", detail)
        return 0
    ok, detail = guard_trading_window(now)
    if not ok:
        log.info("skipping all instruments: %s", detail)
        return 0

    log.info("Discovery tick start at %s UTC — %d instruments", now.isoformat(), len(INSTRUMENT_CONFIGS))

    # Run instruments serially so we don't hammer the same Claude API quota in
    # parallel; total wall time is bounded by per-instrument timeout × N. With
    # 6 instruments × ~120s each and ~30s slack = ~15 min worst case, well under
    # the systemd timer's 60-min cadence.
    for instrument, cfg in INSTRUMENT_CONFIGS.items():
        try:
            await run_instrument_tick(cfg, now)
        except Exception as e:
            log.exception("instrument %s crashed: %s", instrument, e)

    log.info("Discovery tick complete at %s UTC", datetime.now(timezone.utc).isoformat())
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("discovery_trader tick start at %s UTC", datetime.now(timezone.utc).isoformat())
    try:
        code = asyncio.run(run_tick())
    except Exception as e:
        log.exception("discovery_trader crashed: %s", e)
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
