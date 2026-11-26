"""Live runner for the free-HTTP tools (Forex Factory, GDELT, EIA).

Exercises each tool against real endpoints and prints a compact summary. Used
to validate that the real implementations work before running the agent loop.

Usage:
    python tests/try_http_tools.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.tools.forex_factory_calendar import forex_factory_calendar
from src.tools.gdelt_news_search import gdelt_news_search
from src.tools.eia_next_release import eia_next_release
from src.tools.eia_latest_report import eia_latest_report


async def _try(label: str, coro) -> None:
    print(f"\n-- {label} " + "-" * max(0, 60 - len(label)))
    try:
        result = await coro
    except Exception as e:
        print(f"  FAILED: {type(e).__name__}: {e}")
        return
    # Short summary first
    if "error" in result:
        print(f"  ERROR: {result['error']}")
    # Pretty-print, capped
    text = json.dumps(result, indent=2, default=str)
    if len(text) > 2000:
        text = text[:2000] + "\n  ... (truncated)"
    print(text)


async def main() -> int:
    # Forex Factory — next 24h, Medium+ impact, for OIL_CRUDE (USD events)
    await _try(
        "forex_factory_calendar(OIL_CRUDE, 24h, Medium)",
        forex_factory_calendar.handler({
            "instrument": "OIL_CRUDE",
            "window_hours": 24,
            "min_impact": "Medium",
        }),
    )

    # GDELT — last 12h of crude oil news
    await _try(
        "gdelt_news_search(OIL_CRUDE, 12h, 5 results)",
        gdelt_news_search.handler({
            "instrument": "OIL_CRUDE",
            "lookback_hours": 12,
            "max_results": 5,
        }),
    )

    # EIA next release — crude and nat gas
    await _try(
        "eia_next_release(OIL_CRUDE)",
        eia_next_release.handler({"instrument": "OIL_CRUDE"}),
    )
    await _try(
        "eia_next_release(NATURALGAS)",
        eia_next_release.handler({"instrument": "NATURALGAS"}),
    )

    # EIA latest report — crude and nat gas
    await _try(
        "eia_latest_report(OIL_CRUDE)",
        eia_latest_report.handler({"instrument": "OIL_CRUDE"}),
    )
    await _try(
        "eia_latest_report(NATURALGAS)",
        eia_latest_report.handler({"instrument": "NATURALGAS"}),
    )

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
