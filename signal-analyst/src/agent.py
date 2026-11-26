"""Claude Agent SDK runner for signal review.

`review_signal()` takes a SignalReviewRequest, constructs the prompt, spawns an
Agent SDK query with the local `tradelab` SDK-MCP server (our 13 tools) plus the
project-level `.mcp.json` (Playwright), waits for the agent to output a JSON
verdict block, extracts and validates it, returns a SignalReviewResponse.

Fail policy (2026-04-23 onward): fail-CLOSED. On any exception, timeout, or
unparseable verdict, return BLOCK with fail_open=True (flag means "synthetic
fallback") so the downstream TradeLab pipeline skips the trade. The agent is
TradeLab's only qualitative guardrail — no review = no entry.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import os  # noqa: E402

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

from .config import get_settings
from .schemas import (
    SignalReviewRequest,
    SignalReviewResponse,
)
from .tools.registry import ALL_TOOL_NAMES, build_tradelab_mcp_server

log = logging.getLogger(__name__)

# The Playwright MCP needs to be launchable — it's declared in .mcp.json but
# we pass it explicitly here so the SDK (which doesn't auto-read project .mcp.json)
# can spawn it.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLAYWRIGHT_MCP = {
    "type": "stdio",
    "command": "npx",
    "args": [
        "-y", "@playwright/mcp@latest",
        "--browser", "chromium",
        "--user-data-dir", str(PROJECT_ROOT / "playwright-profile"),
    ],
}


# ─── Prompt construction ──────────────────────────────────────────────────────

def build_prompt(req: SignalReviewRequest) -> str:
    """Render the request into the user-turn prompt.

    The agent's *role* + output contract lives in CLAUDE.md (loaded automatically
    by the SDK from the project directory). This function only provides the
    per-signal context.
    """
    # Current clock context — injected so the agent doesn't have to guess the
    # weekday / session / Friday-close risk. UTC is authoritative; UTC-6 (Mexico
    # City, desk time) is shown alongside so Friday-late / session-awareness is
    # obvious without a tool call.
    now_utc = datetime.now(timezone.utc)
    desk_tz = ZoneInfo("America/Mexico_City")
    now_desk = now_utc.astimezone(desk_tz)
    weekday_name = now_utc.strftime("%A")
    friday_late_note = ""
    if now_utc.weekday() == 4 and now_utc.hour >= 17:
        friday_late_note = (
            "  - NOTE: this is Friday after 17:00 UTC. Market closes at 21:00 UTC. "
            "Unless the signal's expected holding window fits inside the remaining session, "
            "the trade may be force-closed before it plays out — treat this as a material "
            "qualitative concern.\n"
        )
    now_block = (
        "### Current time\n"
        f"  - {weekday_name}, {now_utc.strftime('%Y-%m-%d %H:%M')} UTC "
        f"({now_desk.strftime('%H:%M')} UTC-6 desk time)\n"
        f"{friday_late_note}"
    )

    body = req.model_dump(mode="json")
    return (
        "A trade signal has just fired in TradeLab-Backend. Review it and return a JSON verdict.\n\n"
        f"{now_block}\n"
        "### Signal context (JSON)\n\n"
        "```json\n"
        f"{json.dumps(body, indent=2, default=str)}\n"
        "```\n\n"
        "Use your tools to research, then return the verdict JSON per the output contract in your instructions."
    )


# ─── Verdict extraction ───────────────────────────────────────────────────────

_JSON_BLOCK_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)
_BARE_JSON_RE = re.compile(r"(\{(?:[^{}]|(?:\{[^{}]*\}))*\})", re.DOTALL)


def extract_verdict_json(text: str) -> dict[str, Any] | None:
    """Find and parse the last JSON code-fenced block in the agent's final text.

    Fallback: if no fenced block, try the last bare `{...}` that parses.
    """
    matches = _JSON_BLOCK_RE.findall(text)
    for raw in reversed(matches):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            continue
    # Fallback — last balanced-looking JSON object
    for raw in reversed(_BARE_JSON_RE.findall(text)):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and "verdict" in obj:
                return obj
        except json.JSONDecodeError:
            continue
    return None


# ─── Main entry ───────────────────────────────────────────────────────────────

def _fail_open(review_id: str, latency_ms: int, reason: str) -> SignalReviewResponse:
    settings = get_settings()
    verdict = "ALLOW" if settings.fail_open_on_analyst_error else "BLOCK"
    return SignalReviewResponse(
        verdict=verdict,
        confidence=0.0,
        reasoning=f"Analyst unable to complete review: {reason}. Defaulting to {verdict} per policy.",
        red_flags=[],
        green_flags=[],
        review_id=review_id,
        latency_ms=latency_ms,
        model=settings.model,
        tools_used=0,
        fail_open=True,
    )


def _signal_fingerprint(req: SignalReviewRequest) -> str:
    """Bucket the signal identity to the hour so re-fires of the same setup
    within ~60 min map to the same fingerprint (useful for dedup + RAG recall)."""
    import hashlib
    bucket = req.signal.triggered_at.strftime("%Y-%m-%dT%H")
    raw = f"{req.signal.strategy}|{req.signal.instrument}|{req.signal.direction}|{bucket}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _persist_review(req: SignalReviewRequest, resp: SignalReviewResponse) -> None:
    """Write the review row to analyst_reviews. Fire-and-forget — errors are
    logged but never raised; we don't want a DB hiccup to block a trade."""
    from .db import DbUnavailable, execute  # noqa: PLC0415

    # BLOCK verdicts never produce a trade, so mark their outcome immediately
    # instead of leaving it NULL until the nightly backfill. ALLOW rows stay NULL
    # and get filled either by tr_trades_outcome_to_reviews (on trade close) or
    # by the nightly safety-net batch.
    if resp.verdict == "BLOCK":
        initial_outcome: str | None = "BLOCKED"
        outcome_written: str | None = datetime.now(timezone.utc).isoformat()
    else:
        initial_outcome = None
        outcome_written = None

    try:
        sql = """
            INSERT INTO analyst_reviews (
                review_id, signal_fingerprint, strategy, instrument, direction,
                entry_price, position_size, account_id, account_label, triggered_at,
                indicator_snapshot, ml_context, filter_results,
                verdict, verdict_confidence, reasoning, red_flags, green_flags,
                latency_ms, model, tools_used, fail_open,
                trade_outcome, outcome_written_at
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?
            )
        """
        params = (
            resp.review_id,
            _signal_fingerprint(req),
            req.signal.strategy,
            req.signal.instrument,
            req.signal.direction,
            req.signal.entry_price,
            req.signal.position_size,
            req.signal.account.id,
            req.signal.account.label,
            req.signal.triggered_at,
            json.dumps(req.signal.indicators.model_dump(exclude_none=True), default=str),
            json.dumps(req.signal.ml_output.model_dump(exclude_none=True), default=str) if req.signal.ml_output else None,
            json.dumps(req.filter_results.model_dump(), default=str),
            resp.verdict,
            resp.confidence,
            (resp.reasoning or "")[:2000],
            json.dumps(resp.red_flags),
            json.dumps(resp.green_flags),
            resp.latency_ms,
            resp.model,
            resp.tools_used,
            1 if resp.fail_open else 0,
            initial_outcome,
            outcome_written,
        )
        execute(sql, params)
        log.info("persisted review %s (%s/%s %s)", resp.review_id, req.signal.strategy,
                 req.signal.instrument, resp.verdict)
    except DbUnavailable as e:
        log.warning("could not persist review %s — DB unavailable: %s", resp.review_id, e)
    except Exception as e:
        log.warning("could not persist review %s: %s: %s", resp.review_id, type(e).__name__, e)


async def review_signal(req: SignalReviewRequest) -> SignalReviewResponse:
    """Run the Claude agent loop and return a verdict."""
    settings = get_settings()
    review_id = f"rev_{uuid4().hex[:12]}"
    started = time.monotonic()

    # Hard rule: block all signals after 19:00 UTC (1pm UTC-6). After this hour
    # the low-volatility afternoon tape produces poor entries (empirical: trades
    # placed in this window routinely underperform or stop out on noise).
    # Deterministic gate — cheaper than invoking Claude just to have it say BLOCK.
    now_utc = datetime.now(timezone.utc)
    if now_utc.hour >= 19:
        latency_ms = int((time.monotonic() - started) * 1000)
        resp = SignalReviewResponse(
            verdict="BLOCK",
            confidence=1.0,
            reasoning=(
                f"Hard rule: no new trades after 19:00 UTC (1pm UTC-6). "
                f"Current time is {now_utc.strftime('%H:%M UTC')}. "
                "Low-volatility afternoon window produces poor entries."
            ),
            red_flags=["post_1pm_utc6_no_trade_window"],
            green_flags=[],
            review_id=review_id,
            latency_ms=latency_ms,
            model=settings.model,
            tools_used=0,
            fail_open=False,
        )
        log.info("post-19UTC rule → BLOCK %s/%s %s",
                 req.signal.strategy, req.signal.instrument, req.signal.direction)
        _persist_review(req, resp)
        return resp

    prompt = build_prompt(req)

    # Build the SDK-MCP server in-process for our 13 tools
    tradelab_mcp = build_tradelab_mcp_server()

    mcp_servers: dict[str, Any] = {"tradelab": tradelab_mcp}
    allowed_tools: list[str] = list(ALL_TOOL_NAMES)

    if settings.enable_playwright_chart_tools:
        mcp_servers["playwright"] = PLAYWRIGHT_MCP
        allowed_tools.extend([
            "mcp__playwright__browser_navigate",
            "mcp__playwright__browser_take_screenshot",
            "mcp__playwright__browser_snapshot",
            "mcp__playwright__browser_wait_for",
            "mcp__playwright__browser_evaluate",
        ])

    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers=mcp_servers,
        allowed_tools=allowed_tools,
        # CLAUDE.md in the workspace provides the role; agent SDK reads it automatically.
        cwd=str(PROJECT_ROOT),
    )

    debug = os.environ.get("AGENT_DEBUG", "").lower() in ("1", "true", "yes")
    try:
        final_text = ""
        tools_used = 0
        async with asyncio.timeout(settings.analyst_timeout_seconds):
            async for msg in query(prompt=prompt, options=options):
                if debug:
                    log.info("stream msg: %s", type(msg).__name__)
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        block_cls = type(block).__name__
                        if isinstance(block, TextBlock):
                            final_text = block.text  # keep the LAST assistant text
                            if debug:
                                log.info("  text block (%d chars)", len(block.text))
                        else:
                            tools_used += 1
                            if debug:
                                # Surface tool name + arg preview when present
                                name = getattr(block, "name", "?")
                                input_ = getattr(block, "input", None)
                                preview = repr(input_)[:120] if input_ else ""
                                log.info("  tool_use: %s %s", name, preview)
                elif debug and msg.__class__.__name__ == "UserMessage":
                    # Tool results come back as UserMessage with tool_result content blocks
                    content = getattr(msg, "content", None)
                    if isinstance(content, list):
                        for b in content:
                            cname = type(b).__name__
                            raw = getattr(b, "content", None) or getattr(b, "output", None)
                            preview = (str(raw)[:200] if raw else "(empty)")
                            log.info("  tool_result(%s): %s", cname, preview.replace("\n", " "))
                elif isinstance(msg, ResultMessage):
                    if debug:
                        log.info("result: success=%s turns=%s", not msg.is_error, msg.num_turns)
    except asyncio.TimeoutError:
        latency_ms = int((time.monotonic() - started) * 1000)
        log.warning("analyst timeout", extra={"review_id": review_id, "latency_ms": latency_ms})
        resp = _fail_open(review_id, latency_ms, "timeout")
        _persist_review(req, resp)
        return resp
    except Exception as e:  # pragma: no cover
        latency_ms = int((time.monotonic() - started) * 1000)
        log.exception("analyst error", extra={"review_id": review_id})
        resp = _fail_open(review_id, latency_ms, f"{type(e).__name__}: {e}")
        _persist_review(req, resp)
        return resp

    latency_ms = int((time.monotonic() - started) * 1000)

    verdict_json = extract_verdict_json(final_text) if final_text else None
    if verdict_json is None:
        resp = _fail_open(review_id, latency_ms, "no parseable JSON verdict in final response")
        _persist_review(req, resp)
        return resp

    try:
        resp = SignalReviewResponse(
            verdict=verdict_json.get("verdict", "ALLOW"),
            confidence=float(verdict_json.get("confidence", 0.0)),
            reasoning=str(verdict_json.get("reasoning", "")),
            red_flags=list(verdict_json.get("red_flags", [])),
            green_flags=list(verdict_json.get("green_flags", [])),
            review_id=review_id,
            latency_ms=latency_ms,
            model=settings.model,
            tools_used=tools_used,
            fail_open=False,
        )
        _persist_review(req, resp)
        return resp
    except Exception as e:
        resp = _fail_open(review_id, latency_ms, f"verdict validation failed: {e}")
        _persist_review(req, resp)
        return resp
