"""NatGasAgent — discovery agent orchestrator for NATURALGAS on 4H.

Invoked once per 4H candle close by systemd timer. Flow:

  1. Pre-flight guards — market open? EIA in window? NG position already open?
     Daily loss cap hit?
  2. Spawn discovery agent with CLAUDE-discovery.md prompt + 18 tools.
  3. Parse agent output: action=TRADE|PASS + setup details.
  4. If action=PASS → persist to agent_signals, done.
  5. If action=TRADE → POST to reviewer (/analyze-signal) for independent gate.
  6. If reviewer BLOCK → persist + done (no trade).
  7. If reviewer ALLOW → POST to /api/ManualTrading/signal to place the trade.
  8. Persist everything to agent_signals.

Run as:  python -m src.agents.natgas_trader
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
from ..tools.get_market_session import (
    NYMEX_EARLY_CLOSE_DAYS, NYMEX_FULL_CLOSE_DAYS,
    _is_after_early_close, _is_holiday_full_close, _is_open, _weekend_close,
)


log = logging.getLogger("natgas_trader")

INSTRUMENT = "NATURALGAS"
TIMEFRAME = "4H"
POSITION_SIZE = 250.0
DAILY_LOSS_CAP_USD = 250.0
STRATEGY_TAG = "NatGasAgent"
HOLDING_WINDOW_MINUTES = 4 * 60  # 4 hours minimum expected hold

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DISCOVERY_PROMPT_PATH = PROJECT_ROOT / "CLAUDE-discovery.md"


# ─── Pre-flight guards ───────────────────────────────────────────────────────

def guard_market_open(now: datetime) -> tuple[bool, str]:
    if not _is_open(INSTRUMENT, now):
        return False, f"market closed (weekend={_weekend_close(now)})"
    return True, ""


def guard_holiday(now: datetime) -> tuple[bool, str]:
    """NYMEX full-close days and post-early-close hours. Explicit + auditable
    so the log line shows exactly why we skipped vs a generic 'market closed'."""
    closed, name = _is_holiday_full_close(now)
    if closed:
        return False, f"NYMEX full close today ({name})"
    after_early, hour = _is_after_early_close(now)
    if after_early:
        return False, f"past NYMEX early close at {hour:02d}:00 UTC today"
    return True, ""


# User-defined trading window: 5am-12pm UTC-6 = 11:00-18:00 UTC. Add a 30-min
# tail so the 18:03 UTC timer fire still qualifies.
TRADING_WINDOW_START_UTC = dtime(11, 0)
TRADING_WINDOW_END_UTC   = dtime(18, 30)


def guard_trading_window(now: datetime) -> tuple[bool, str]:
    """Restrict agent activity to the user's preferred trading hours.
    Defense-in-depth for the timer: even if systemd Persistent=true catches up
    off-window after a reboot, this will skip the tick.
    """
    t = now.time()
    if TRADING_WINDOW_START_UTC <= t < TRADING_WINDOW_END_UTC:
        return True, f"in window ({t.strftime('%H:%M')} UTC)"
    return False, (
        f"outside user trading window "
        f"({TRADING_WINDOW_START_UTC.strftime('%H:%M')}–{TRADING_WINDOW_END_UTC.strftime('%H:%M')} UTC); "
        f"current = {t.strftime('%H:%M')} UTC"
    )


def _fmt_duration(minutes: float) -> str:
    """Human-friendly duration: '45m', '2h 15m', '1d 4h', '6d 19h'."""
    m = int(abs(minutes))
    if m < 60:
        return f"{m}m"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m:02d}m" if m else f"{h}h"
    d, h = divmod(h, 24)
    return f"{d}d {h}h" if h else f"{d}d"


def guard_eia_window(now: datetime) -> tuple[bool, str]:
    """EIA Weekly Natural Gas Storage Report fires Thursdays at 14:30 UTC.
    Block: 4 hours BEFORE release (avoid entering into the event) + 30 minutes
    AFTER (ride out the initial spike). Once volatility is absorbed, trading resumes.
    """
    # Thursday = 3 in Python weekday()
    if now.weekday() == 3:
        release = now.replace(hour=14, minute=30, second=0, microsecond=0)
        delta_min = (now - release).total_seconds() / 60.0  # signed: negative = before release
        if -240 <= delta_min <= 30:  # 4h before through 30min after
            if delta_min < 0:
                return False, f"EIA NG Storage releases in {_fmt_duration(delta_min)} (pre-release block)"
            return False, f"EIA NG Storage released {_fmt_duration(delta_min)} ago (post-release block, 30m)"
    return True, ""


def guard_existing_ng_position() -> tuple[bool, str]:
    """Any open NG trade (from any strategy) → skip. One-per-instrument rule."""
    try:
        row = fetchone(
            "SELECT COUNT(*) AS cnt FROM trades WHERE instrument = ? AND status = 'OPEN'",
            (INSTRUMENT,),
        )
        cnt = int(row.get("cnt") or 0) if row else 0
        if cnt > 0:
            return False, f"{cnt} open {INSTRUMENT} position(s) already"
        return True, ""
    except DbUnavailable as e:
        return False, f"db_unavailable on position check: {e}"


def guard_daily_loss_cap(now: datetime) -> tuple[bool, str]:
    """Sum realized P&L from NatGasAgent trades closed today. If <= -250, halt."""
    try:
        row = fetchone(
            """
            SELECT ISNULL(SUM(t.profit_loss), 0) AS pnl
            FROM trades t
            INNER JOIN agent_signals ags ON ags.trade_id = t.trade_id
            WHERE t.status = 'CLOSED'
              AND t.exit_time >= CAST(CAST(SYSUTCDATETIME() AS DATE) AS DATETIME2)
            """,
        )
        pnl = float(row.get("pnl") or 0.0) if row else 0.0
        if pnl <= -DAILY_LOSS_CAP_USD:
            return False, f"daily loss cap hit: today P&L = {pnl:.2f} <= -{DAILY_LOSS_CAP_USD}"
        return True, f"today P&L = {pnl:.2f} (cap is -{DAILY_LOSS_CAP_USD})"
    except DbUnavailable as e:
        return False, f"db_unavailable on daily-pnl check: {e}"


# ─── Prompt construction ─────────────────────────────────────────────────────

def build_discovery_prompt(now: datetime) -> str:
    # Clock context so the agent can reason about session/weekend risk without
    # a tool call. The 4H holding window (240 min) means a Friday-18:00-UTC tick
    # must close by 21:00 UTC — under the expected hold — and anything still open
    # at 21:00 gets held over the NYMEX weekend gap (no restart until Sun 22 UTC).
    from zoneinfo import ZoneInfo  # local import — optional at module import time
    desk_tz = ZoneInfo("America/Mexico_City")
    now_desk = now.astimezone(desk_tz)
    weekday_name = now.strftime("%A")

    friday_note = ""
    if now.weekday() == 4:  # Friday
        # On Friday, NYMEX NG closes at 21:00 UTC and does not reopen until Sun 22:00.
        minutes_to_close = max(0, (21 * 60) - (now.hour * 60 + now.minute))
        friday_note = (
            "\nWEEKEND-CLOSE WATCH: today is Friday. NYMEX Natural Gas closes at "
            f"21:00 UTC and does NOT reopen until Sunday 22:00 UTC. Current time leaves "
            f"~{minutes_to_close} minutes before close — shorter than the {HOLDING_WINDOW_MINUTES}-minute "
            "expected holding window. Treat this as a material qualitative concern: a trade "
            "opened now will either be force-closed before target OR held over the weekend gap "
            "(exposed to Sunday-open gap risk with no stop). If you PASS on weekend-gap risk, "
            "say so explicitly in your reasoning.\n"
        )

    return (
        "### Current time\n"
        f"  - {weekday_name}, {now.strftime('%Y-%m-%d %H:%M')} UTC "
        f"({now_desk.strftime('%H:%M')} UTC-6 desk time)\n"
        f"{friday_note}\n"
        f"Instrument: {INSTRUMENT}\n"
        f"Timeframe: {TIMEFRAME}\n"
        f"Position size (fixed, do not include in output): {POSITION_SIZE}\n\n"
        "A new 4H candle just closed. Scan current price action against the 5-playbook "
        "catalog, decide TRADE or PASS, and output the JSON verdict per the contract. "
        "If you propose TRADE, use compute_risk_setup to fill in stop_price and target_price."
    )


# ─── Verdict extraction ──────────────────────────────────────────────────────

def extract_discovery_verdict(text: str) -> dict[str, Any] | None:
    """Pull the last JSON block containing 'action' from the agent's final text."""
    json_blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if not json_blocks:
        # bare JSON fallback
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

async def call_reviewer(proposal: dict[str, Any], now: datetime) -> dict[str, Any]:
    """POST to http://localhost:5030/analyze-signal with a constructed payload
    matching the analyst's SignalReviewRequest schema.
    """
    settings = get_settings()
    analyst_url = f"http://{settings.host}:{settings.port}/analyze-signal"
    if settings.host == "0.0.0.0":
        analyst_url = f"http://127.0.0.1:{settings.port}/analyze-signal"

    payload = {
        "signal": {
            "strategy": STRATEGY_TAG,
            "instrument": INSTRUMENT,
            "direction": proposal.get("direction", "BUY"),
            "entry_price": float(proposal.get("entry_price") or 0),
            "position_size": POSITION_SIZE,
            "account": {"id": "na", "label": STRATEGY_TAG},
            "triggered_at": now.isoformat(),
            "indicators": {},
            "ml_output": {
                "model": STRATEGY_TAG,
                "confidence": float(proposal.get("confidence") or 0.5),
                "event_type": proposal.get("setup_type"),
            },
            "entry_reason": f"{proposal.get('setup_type')}_{proposal.get('direction')}_conf{int((proposal.get('confidence') or 0) * 100)}",
            "expected_holding_minutes": HOLDING_WINDOW_MINUTES,
        },
        "filter_results": {
            "counter_trend":  {"enabled_as_gate": False, "would_have": "PASS"},
            "ema9_distance":  {"enabled_as_gate": False, "would_have": "PASS"},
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


# ─── Trade placement (via the new tool, not re-implemented here) ─────────────

async def place_trade(proposal: dict[str, Any]) -> dict[str, Any]:
    """Post to the internal /api/NatGasAgentTrading/signal endpoint (loopback-only,
    no JWT). Duplicates the tool's logic inline to avoid SDK plumbing."""
    tradelab_url = os.environ.get("TRADELAB_BACKEND_URL", "http://127.0.0.1:5010")

    direction = proposal["direction"].upper()
    signal_type = "LONG" if direction == "BUY" else "SHORT"
    payload = {
        "signal_type": signal_type,
        "instrument": INSTRUMENT,
        "timeframe": "240",
        "entry_price": float(proposal["entry_price"]),
        "size": POSITION_SIZE,
        "entry_reason": f"{proposal.get('setup_type')}_{direction}_conf{int((proposal.get('confidence') or 0) * 100)}",
        "trade_id": f"natgas_agent_{uuid4().hex[:16]}",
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
                    "client_trade_id": payload["trade_id"]}
        return {"status": "placed", "response": r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text},
                "client_trade_id": payload["trade_id"]}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}", "client_trade_id": payload["trade_id"]}


# ─── Persistence ─────────────────────────────────────────────────────────────

def persist_signal(
    signal_id: str,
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
    if placement_result:
        if placement_result.get("status") == "placed":
            placed = 1
            resp = placement_result.get("response", {}) or {}
            trade_id = resp.get("trade_id") or resp.get("data", {}).get("trade_id")
        else:
            placement_error = (placement_result.get("error") or "")[:500]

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
        signal_id, now, INSTRUMENT, TIMEFRAME, candle_close_at,
        action, direction, setup_type, entry, stop, target,
        POSITION_SIZE if action == "TRADE" else None, confidence, reasoning, tools_used, latency_ms, 1 if fail_open else 0,
        reviewer_review_id, reviewer_verdict, reviewer_reasoning,
        placed, trade_id, placement_error,
        trade_outcome, outcome_written_at,
    )
    try:
        execute(sql, params)
        log.info("persisted signal %s action=%s setup=%s verdict=%s placed=%s",
                 signal_id, action, setup_type, reviewer_verdict, placed)
    except Exception as e:
        log.warning("could not persist signal %s: %s", signal_id, e)


# ─── Main orchestrator ───────────────────────────────────────────────────────

async def run_tick() -> int:
    """Exit code: 0 on success (PASS or TRADE handled), 1 on error."""
    now = datetime.now(timezone.utc)
    # NG 4H candles close at 02/06/10/14/18/22 UTC (DST, session-aligned).
    # The timer fires ~3 min after close; pick the most recent close boundary
    # ≤ now as candle_close_at.
    h = now.hour
    if h < 2:
        # Most recent close was 22:00 UTC yesterday
        close_date = (now - timedelta(days=1)).date()
        close_hour = 22
    else:
        close_date = now.date()
        close_hour = ((h - 2) // 4) * 4 + 2
    candle_close_at = datetime(
        close_date.year, close_date.month, close_date.day,
        close_hour, 0, 0, tzinfo=timezone.utc,
    )

    signal_id = f"sig_{uuid4().hex[:12]}"

    # 1. Pre-flight
    for label, fn, args in (
        ("trading_window", guard_trading_window,         (now,)),
        ("holiday",        guard_holiday,                (now,)),
        ("market_open",    guard_market_open,            (now,)),
        ("eia_window",     guard_eia_window,             (now,)),
        ("existing_pos",   guard_existing_ng_position,   ()),
        ("daily_cap",      guard_daily_loss_cap,         (now,)),
    ):
        ok, detail = fn(*args)
        log.info("pre-flight %s: %s (%s)", label, "OK" if ok else "BLOCK", detail)
        if not ok:
            persist_signal(
                signal_id, now, candle_close_at,
                {"action": "PASS", "reasoning": f"pre-flight {label}: {detail}"},
                latency_ms=0, tools_used=0, fail_open=False,
            )
            return 0

    # 2. Discovery agent
    settings = get_settings()
    try:
        prompt_system = DISCOVERY_PROMPT_PATH.read_text(encoding="utf-8")
    except Exception as e:
        log.error("could not read CLAUDE-discovery.md: %s", e)
        return 1

    prompt = build_discovery_prompt(now)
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
        log.warning("discovery agent timeout")
        fail_open = True
    except Exception as e:
        log.exception("discovery agent error: %s", e)
        fail_open = True

    latency_ms = int((time.monotonic() - started) * 1000)
    proposal = extract_discovery_verdict(final_text) if final_text else None
    if proposal is None:
        log.warning("no parseable verdict from discovery agent")
        persist_signal(
            signal_id, now, candle_close_at,
            {"action": "PASS", "reasoning": "discovery agent produced no parseable JSON (fail-closed)"},
            latency_ms=latency_ms, tools_used=tools_used, fail_open=True,
        )
        return 0

    action = (proposal.get("action") or "PASS").upper()
    if action != "TRADE":
        persist_signal(signal_id, now, candle_close_at, proposal,
                       latency_ms, tools_used, fail_open)
        log.info("discovery: PASS (setup=%s, reason=%s)",
                 proposal.get("setup_type"), (proposal.get("reasoning") or "")[:80])
        return 0

    # 3. TRADE proposed — validate it has all required fields
    required = ("direction", "entry_price", "stop_price", "target_price", "setup_type")
    if any(proposal.get(k) in (None, "", 0) for k in required):
        log.warning("discovery proposed TRADE but missing fields; treating as PASS. prop=%s", proposal)
        proposal["action"] = "PASS"
        proposal["reasoning"] = (proposal.get("reasoning") or "") + " | CONVERTED TO PASS: missing required fields"
        persist_signal(signal_id, now, candle_close_at, proposal,
                       latency_ms, tools_used, fail_open)
        return 0

    # 4. Reviewer
    log.info("discovery: TRADE %s %s at %.6f (setup=%s, conf=%.2f) — calling reviewer",
             proposal["direction"], INSTRUMENT, float(proposal["entry_price"]),
             proposal["setup_type"], float(proposal.get("confidence") or 0))

    try:
        reviewer_result = await call_reviewer(proposal, now)
    except Exception as e:
        log.warning("reviewer call failed: %s — treating as BLOCK (fail-closed)", e)
        reviewer_result = {
            "verdict": "BLOCK", "review_id": f"local_rev_fail_{uuid4().hex[:12]}",
            "reasoning": f"reviewer call failed: {type(e).__name__}: {e}",
        }

    if reviewer_result.get("verdict") != "ALLOW":
        persist_signal(signal_id, now, candle_close_at, proposal,
                       latency_ms, tools_used, fail_open, reviewer_result=reviewer_result)
        log.info("reviewer %s — not placing trade", reviewer_result.get("verdict"))
        return 0

    # 5. Place
    placement = await place_trade(proposal)
    persist_signal(signal_id, now, candle_close_at, proposal,
                   latency_ms, tools_used, fail_open,
                   reviewer_result=reviewer_result, placement_result=placement)
    if placement.get("status") == "placed":
        log.info("trade placed: %s", placement.get("client_trade_id"))
    else:
        log.warning("trade placement failed: %s", placement.get("error"))
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("natgas_trader tick start at %s UTC", datetime.now(timezone.utc).isoformat())
    try:
        code = asyncio.run(run_tick())
    except Exception as e:
        log.exception("natgas_trader crashed: %s", e)
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
