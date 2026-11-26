"""Per-instrument prompt assembly.

The strategist prompt is built from:
  1. shared.PROMPT_TEMPLATE — the workflow, trigger grammar, output contract
     (identical across all instruments — structural reads work the same way)
  2. {instrument}.MACRO_CONTEXT — instrument-specific calendar events
     (EIA for NG/OIL, FOMC/CPI/NFP for US500) and tool calls relevant to
     the macro driver of that market

build_prompt() interpolates the macro context into the shared template plus
the mode-specific (ENTRY vs EXIT) instruction block."""

from __future__ import annotations

import importlib
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..config import InstrumentConfig
from .shared import (
    PROMPT_TEMPLATE,
    ENTRY_INSTRUCTIONS,
    EXIT_INSTRUCTIONS,
    format_history_block,
    format_trade_context,
)


def build_prompt(
    *,
    cfg: InstrumentConfig,
    now: datetime,
    mode: str,                                    # 'ENTRY' | 'EXIT'
    open_trade: dict[str, Any] | None,
    current_price: float | None,
    unrealized_pl: float | None,
    hours_held: float | None,
    recent_runs: list[dict[str, Any]],
    recent_reviews: list[dict[str, Any]],
    recent_closes: list[dict[str, Any]],
    directional_bias: dict[str, Any] | None = None,
) -> str:
    """Compose the full prompt. All instrument-specific data is pulled from
    the loaded prompt module (cfg.prompt_module — e.g. 'naturalgas').

    `directional_bias`: the active human-set bias for this instrument (None in
    EXIT mode or when no bias is set). In ENTRY mode the bias is a HARD
    constraint — strategist must emit only triggers matching the direction."""
    instrument_mod = importlib.import_module(
        f".{cfg.prompt_module}", package=__package__,
    )

    macro_context: str = instrument_mod.MACRO_CONTEXT
    workflow_steps: str = instrument_mod.WORKFLOW_STEPS
    display_name: str = instrument_mod.DISPLAY_NAME

    if mode == "EXIT" and open_trade is not None:
        mode_context = format_trade_context(
            open_trade, current_price or 0.0, unrealized_pl, hours_held or 0.0,
        )
        mode_instructions = EXIT_INSTRUCTIONS
    else:
        mode_context = ("No position is currently open. You're looking for a new "
                        f"entry opportunity in {display_name} if structure supports it.")
        mode_instructions = ENTRY_INSTRUCTIONS

    # Bias block prepends mode_context in ENTRY mode so the agent sees it FIRST.
    # In EXIT mode the bias is irrelevant (the trade is what it is).
    bias_block = ""
    if mode == "ENTRY":
        from ..bias import format_bias_for_prompt
        bias_block = format_bias_for_prompt(directional_bias, cfg.epic) + "\n\n"

    history = format_history_block(recent_runs, recent_reviews, recent_closes)
    desk = now.astimezone(ZoneInfo("America/Mexico_City"))

    return (PROMPT_TEMPLATE
            .replace("{instrument}",         cfg.epic)
            .replace("{display_name}",       display_name)
            .replace("{weekday}",            now.strftime("%A"))
            .replace("{now_utc}",            now.strftime("%Y-%m-%d %H:%M"))
            .replace("{now_desk}",           desk.strftime("%H:%M"))
            .replace("{mode}",               mode)
            .replace("{mode_context}",       bias_block + mode_context)
            .replace("{mode_instructions}",  mode_instructions)
            .replace("{macro_context}",      macro_context)
            .replace("{workflow_steps}",     workflow_steps)
            .replace("{max_hold:.0f}",       f"{cfg.max_hold_hours:.0f}")
            .replace("{history_block}",      history))
