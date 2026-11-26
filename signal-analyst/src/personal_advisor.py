"""Personal advisor entry point. Builds the user-turn prompt from the form
input + (if NG) the most-recent NatGas Central report, runs Claude with the
CLAUDE-personal.md system prompt and the advisor tool subset, returns markdown.

Different from `agent.review_signal` in three ways:
- Different system prompt (CLAUDE-personal.md vs CLAUDE.md)
- Different tool subset (no playbook lookup, no recall_similar_past_reviews; adds
  get_cot_report + get_seasonal_pattern + get_key_levels)
- Returns free-form markdown, not a structured verdict
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    query,
)

from .config import get_settings
from .db import DbUnavailable, execute
from .schemas import AdvisorRequest, AdvisorResponse
from .services.natgas_pdf_parser import get_latest as get_latest_ng_report

# Reuse a curated subset of existing tools
from .tools.eia_latest_report import eia_latest_report
from .tools.eia_next_release import eia_next_release
from .tools.fetch_historical_candles import fetch_historical_candles
from .tools.finnhub_news_search import finnhub_news_search
from .tools.forex_factory_calendar import forex_factory_calendar
from .tools.get_cot_report import get_cot_report
from .tools.get_higher_tf_summary import get_higher_tf_summary
from .tools.get_indicator_series import get_indicator_series
from .tools.get_key_levels import get_key_levels
from .tools.get_seasonal_pattern import get_seasonal_pattern
from .tools.get_tropical_outlook import get_tropical_outlook
from .tools.get_weather_demand_forecast import get_weather_demand_forecast

log = logging.getLogger("advisor")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PERSONAL_PROMPT_PATH = PROJECT_ROOT / "CLAUDE-personal.md"


ADVISOR_TOOLS = [
    get_key_levels,
    get_seasonal_pattern,
    get_cot_report,
    eia_latest_report,
    eia_next_release,
    finnhub_news_search,
    forex_factory_calendar,
    get_higher_tf_summary,
    get_indicator_series,
    fetch_historical_candles,
    get_weather_demand_forecast,
    get_tropical_outlook,
]

ADVISOR_TOOL_NAMES = [
    "mcp__tradelab__get_key_levels",
    "mcp__tradelab__get_seasonal_pattern",
    "mcp__tradelab__get_cot_report",
    "mcp__tradelab__eia_latest_report",
    "mcp__tradelab__eia_next_release",
    "mcp__tradelab__finnhub_news_search",
    "mcp__tradelab__forex_factory_calendar",
    "mcp__tradelab__get_higher_tf_summary",
    "mcp__tradelab__get_indicator_series",
    "mcp__tradelab__fetch_historical_candles",
    "mcp__tradelab__get_weather_demand_forecast",
    "mcp__tradelab__get_tropical_outlook",
]


def _build_advisor_mcp_server():
    return create_sdk_mcp_server(
        name="tradelab",
        version="0.1.0",
        tools=ADVISOR_TOOLS,
    )


def _build_position_block(req: AdvisorRequest) -> str:
    if not req.position.has_position:
        return "User does not currently hold a position in this instrument."
    parts = [f"User reports they ALREADY HOLD a position:"]
    if req.position.side:
        parts.append(f"  - Side: {req.position.side}")
    if req.position.entry_price is not None:
        parts.append(f"  - Entry price: {req.position.entry_price}")
    if req.position.opened_at:
        parts.append(f"  - Opened at: {req.position.opened_at}")
    parts.append(
        "Use this for context. Compute their unrealized P/L for the user's awareness "
        "but do NOT anchor your forward-looking view on their entry price (sunk cost). "
        "Independently form a hold/add/trim/exit recommendation in the dedicated section."
    )
    return "\n".join(parts)


def _build_natgas_report_block(instrument: str) -> str:
    """If instrument is NATURALGAS and we have a recent uploaded report, format it
    into the prompt. Otherwise return empty string."""
    if instrument not in ("NATURALGAS", "NATURALG"):
        return ""
    latest = get_latest_ng_report("NATURALGAS")
    if not latest or not latest.get("raw_text"):
        return (
            "### NatGas Central Daily Report\n"
            "(no recent upload found in DB — proceed without it)"
        )
    extracted = latest.get("extracted") or {}
    raw_text = (latest.get("raw_text") or "")[:6000]  # cap length to keep token usage in check
    return (
        f"### NatGas Central Daily Report (uploaded {latest.get('uploaded_at')}, "
        f"data date {latest.get('report_date')})\n\n"
        "**Structured fields extracted by the system:**\n"
        f"```json\n"
        f"{extracted}\n"
        f"```\n\n"
        "**Full report text** (raw — read this for the Market Commentary, El Niño narrative, "
        "and any other context the structured fields don't capture; the third-party outlook "
        "verdicts are the report author's view, not yours):\n\n"
        f"```\n{raw_text}\n```"
    )


def build_advisor_prompt(req: AdvisorRequest) -> str:
    now_utc = datetime.now(timezone.utc)
    desk = now_utc.astimezone(ZoneInfo("America/Mexico_City"))
    weekday = now_utc.strftime("%A")

    parts = [
        "## User-initiated trade-idea review",
        "",
        f"**Instrument:** {req.instrument}",
        f"**Direction the user is considering:** {req.direction}",
        "",
        "### Current time",
        f"  - {weekday}, {now_utc.strftime('%Y-%m-%d %H:%M')} UTC "
        f"({desk.strftime('%H:%M')} UTC-6 desk time)",
        "",
        "### Position info",
        _build_position_block(req),
        "",
    ]

    ng_block = _build_natgas_report_block(req.instrument)
    if ng_block:
        parts.extend(["", ng_block, ""])

    parts.extend([
        "---",
        "",
        "Now produce the markdown analysis per the contract in your system prompt.",
        "Call the tools you need (typically 5–8 calls), then write the response.",
        "Remember: this is a multi-week-to-multi-month positioning question, NOT an intraday review.",
    ])
    return "\n".join(parts)


def _persist_analysis(
    req: AdvisorRequest,
    resp: AdvisorResponse,
    status: str,
    error_detail: str | None = None,
) -> None:
    """Insert one row into advisor_analyses. Fire-and-forget — errors are logged
    but never raised; a DB hiccup must not break the user-visible flow.
    """
    try:
        sql = """
            INSERT INTO advisor_analyses (
                instrument, direction, has_position, position_side, entry_price, opened_at_text,
                used_uploaded_report, pdf_report_date,
                analysis_markdown, status, error_detail,
                tools_used, latency_ms, model
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?,
                ?, ?, ?
            )
        """
        params = (
            req.instrument,
            req.direction,
            1 if req.position.has_position else 0,
            req.position.side if req.position.has_position else None,
            req.position.entry_price if req.position.has_position else None,
            req.position.opened_at if req.position.has_position else None,
            1 if resp.used_uploaded_report else 0,
            resp.report_date,
            resp.analysis_markdown if status == "ok" else None,
            status,
            error_detail,
            resp.tools_used,
            resp.latency_ms,
            resp.model,
        )
        execute(sql, params)
    except DbUnavailable as e:
        log.warning("advisor persist skipped: db_unavailable: %s", e)
    except Exception as e:
        log.warning("advisor persist failed: %s", e)


async def run_advisor(req: AdvisorRequest) -> AdvisorResponse:
    settings = get_settings()
    started = time.monotonic()

    prompt_system = PERSONAL_PROMPT_PATH.read_text(encoding="utf-8")
    prompt_user = build_advisor_prompt(req)

    advisor_mcp = _build_advisor_mcp_server()
    options = ClaudeAgentOptions(
        model=settings.model,
        max_turns=settings.max_agent_turns,
        mcp_servers={"tradelab": advisor_mcp},
        allowed_tools=list(ADVISOR_TOOL_NAMES),
        cwd=str(PROJECT_ROOT),
        system_prompt=prompt_system,
    )

    final_text = ""
    tools_used = 0
    timeout = settings.discovery_timeout_seconds  # advisor can take longer than intraday

    try:
        async with asyncio.timeout(timeout):
            async for msg in query(prompt=prompt_user, options=options):
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            final_text = block.text  # keep last assistant text
                        else:
                            tools_used += 1
                elif isinstance(msg, ResultMessage):
                    pass
    except asyncio.TimeoutError:
        latency_ms = int((time.monotonic() - started) * 1000)
        log.warning("advisor timeout after %dms", latency_ms)
        resp = AdvisorResponse(
            analysis_markdown=(
                "## Analysis incomplete\n\n"
                "The advisor agent timed out before completing the analysis. "
                "This is usually transient — please try again. If it persists, "
                "the issue is likely a slow tool call (Finnhub or CFTC API throttling)."
            ),
            instrument=req.instrument,
            direction=req.direction,
            used_uploaded_report=False,
            report_date=None,
            tools_used=tools_used,
            latency_ms=latency_ms,
            model=settings.model,
        )
        _persist_analysis(req, resp, status="timeout", error_detail=f"timed out at {timeout}s")
        return resp
    except Exception as e:
        latency_ms = int((time.monotonic() - started) * 1000)
        log.exception("advisor error")
        resp = AdvisorResponse(
            analysis_markdown=(
                "## Analysis incomplete\n\n"
                f"The advisor agent encountered an error: `{type(e).__name__}: {e}`. "
                "Please try again. If this persists, check the service logs."
            ),
            instrument=req.instrument,
            direction=req.direction,
            used_uploaded_report=False,
            report_date=None,
            tools_used=tools_used,
            latency_ms=latency_ms,
            model=settings.model,
        )
        _persist_analysis(req, resp, status="error", error_detail=f"{type(e).__name__}: {e}"[:500])
        return resp

    latency_ms = int((time.monotonic() - started) * 1000)

    # Determine if we used a NatGas report (only relevant for NATURALGAS)
    used_uploaded = False
    report_date: str | None = None
    if req.instrument in ("NATURALGAS", "NATURALG"):
        latest = get_latest_ng_report("NATURALGAS")
        if latest and latest.get("raw_text"):
            used_uploaded = True
            report_date = latest.get("report_date")

    if not final_text.strip():
        final_text = (
            "## Analysis incomplete\n\n"
            "The advisor agent did not produce a response. This is unusual — please "
            "try again. If it persists, check the service logs for the reasoning loop."
        )
        ok_status = "error"
        err = "no parseable text from agent"
    else:
        ok_status = "ok"
        err = None

    resp = AdvisorResponse(
        analysis_markdown=final_text,
        instrument=req.instrument,
        direction=req.direction,
        used_uploaded_report=used_uploaded,
        report_date=report_date,
        tools_used=tools_used,
        latency_ms=latency_ms,
        model=settings.model,
    )
    _persist_analysis(req, resp, status=ok_status, error_detail=err)
    return resp


__all__ = ["run_advisor", "build_advisor_prompt"]
