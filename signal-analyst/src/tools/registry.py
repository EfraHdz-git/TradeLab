"""Aggregate tool functions into SDK-MCP servers to expose to agents.

Two consumers:
  - Reviewer (src/agent.py) — uses ALL_TOOLS (13 tools).
  - NatGasAgent discovery (src/agents/natgas_trader.py) — uses ALL_TOOLS PLUS
    5 pattern-detection/action tools (19 total).

natgas_central_daily_digest is imported but NOT registered — Playwright stall
under the agent's concurrent event loop drags the whole session past its wall
timeout. See memory/project_natgas_playwright_stall.md for the investigation.
"""

from __future__ import annotations

from claude_agent_sdk import create_sdk_mcp_server

# Reviewer-accessible tools
from .detect_recent_chop import detect_recent_chop
from .fetch_historical_candles import fetch_historical_candles
from .get_indicator_series import get_indicator_series
from .get_higher_tf_summary import get_higher_tf_summary
from .get_key_levels import get_key_levels
from .get_market_session import get_market_session
from .get_open_positions import get_open_positions
from .get_recent_decisions import get_recent_decisions
from .get_recent_trade_outcomes import get_recent_trade_outcomes
from .get_session_move import get_session_move
from .get_todays_pnl import get_todays_pnl
from .recall_similar_past_reviews import recall_similar_past_reviews
from .forex_factory_calendar import forex_factory_calendar
from .finnhub_news_search import finnhub_news_search
from .eia_next_release import eia_next_release
from .eia_latest_report import eia_latest_report
from .natgas_central_daily_digest import natgas_central_daily_digest  # noqa: F401
from .get_event_playbook import get_event_playbook
from .get_daily_fundamentals import get_daily_fundamentals
from .get_weather_demand_forecast import get_weather_demand_forecast
from .get_tropical_outlook import get_tropical_outlook
from .get_volume_profile import get_volume_profile

# Discovery-agent-only tools (pattern detection + trade placement)
from .detect_candle_patterns import detect_candle_patterns
from .detect_structural_sequence import detect_structural_sequence
from .detect_swings_and_trendlines import detect_swings_and_trendlines
from .detect_support_resistance import detect_support_resistance
from .detect_volume_divergence import detect_volume_divergence
from .compute_risk_setup import compute_risk_setup
from .place_trade_via_tradelab import place_trade_via_tradelab


ALL_TOOLS = [
    detect_recent_chop,
    fetch_historical_candles,
    get_indicator_series,
    get_higher_tf_summary,
    get_key_levels,
    get_market_session,
    get_open_positions,
    get_recent_decisions,
    get_recent_trade_outcomes,
    get_session_move,
    get_todays_pnl,
    recall_similar_past_reviews,
    forex_factory_calendar,
    finnhub_news_search,
    eia_next_release,
    eia_latest_report,
    get_event_playbook,
    get_daily_fundamentals,
    get_weather_demand_forecast,
    get_tropical_outlook,
    get_volume_profile,
]

ALL_TOOL_NAMES = [
    "mcp__tradelab__detect_recent_chop",
    "mcp__tradelab__fetch_historical_candles",
    "mcp__tradelab__get_indicator_series",
    "mcp__tradelab__get_higher_tf_summary",
    "mcp__tradelab__get_key_levels",
    "mcp__tradelab__get_market_session",
    "mcp__tradelab__get_open_positions",
    "mcp__tradelab__get_recent_decisions",
    "mcp__tradelab__get_recent_trade_outcomes",
    "mcp__tradelab__get_session_move",
    "mcp__tradelab__get_todays_pnl",
    "mcp__tradelab__recall_similar_past_reviews",
    "mcp__tradelab__forex_factory_calendar",
    "mcp__tradelab__finnhub_news_search",
    "mcp__tradelab__eia_next_release",
    "mcp__tradelab__eia_latest_report",
    "mcp__tradelab__get_event_playbook",
    "mcp__tradelab__get_daily_fundamentals",
    "mcp__tradelab__get_weather_demand_forecast",
    "mcp__tradelab__get_tropical_outlook",
    "mcp__tradelab__get_volume_profile",
]

# Discovery agent sees all reviewer tools PLUS the structural / pattern-detection
# / action set. Includes the SMC-style sequence + divergence detectors used by
# the experimental NG pipeline.
DISCOVERY_TOOLS = ALL_TOOLS + [
    detect_candle_patterns,
    detect_structural_sequence,
    detect_swings_and_trendlines,
    detect_support_resistance,
    detect_volume_divergence,
    compute_risk_setup,
    place_trade_via_tradelab,
]

DISCOVERY_TOOL_NAMES = ALL_TOOL_NAMES + [
    "mcp__tradelab__detect_candle_patterns",
    "mcp__tradelab__detect_structural_sequence",
    "mcp__tradelab__detect_swings_and_trendlines",
    "mcp__tradelab__detect_support_resistance",
    "mcp__tradelab__detect_volume_divergence",
    "mcp__tradelab__compute_risk_setup",
    "mcp__tradelab__place_trade_via_tradelab",
]


def build_tradelab_mcp_server():
    """Return a single SDK-MCP server config with the 14 reviewer tools."""
    return create_sdk_mcp_server(
        name="tradelab",
        version="0.1.0",
        tools=ALL_TOOLS,
    )


def build_discovery_mcp_server():
    """Return a single SDK-MCP server config with all 19 tools for the NatGasAgent."""
    return create_sdk_mcp_server(
        name="tradelab",
        version="0.1.0",
        tools=DISCOVERY_TOOLS,
    )
