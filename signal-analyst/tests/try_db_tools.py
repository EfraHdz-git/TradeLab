"""Live runner for the 5 DB-backed tools against the real TradeLab DB
(via SSH tunnel at 127.0.0.1,14330).

Usage:
    python tests/try_db_tools.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.tools.fetch_historical_candles import fetch_historical_candles
from src.tools.get_open_positions import get_open_positions
from src.tools.get_recent_trade_outcomes import get_recent_trade_outcomes
from src.tools.get_todays_pnl import get_todays_pnl
from src.tools.recall_similar_past_reviews import recall_similar_past_reviews


async def _try(label: str, coro) -> None:
    print(f"\n-- {label} " + "-" * max(0, 60 - len(label)))
    try:
        result = await coro
    except Exception as e:
        print(f"  FAILED: {type(e).__name__}: {e}")
        return
    text = json.dumps(result, indent=2, default=str)
    if len(text) > 2000:
        text = text[:2000] + "\n  ... (truncated)"
    print(text)


async def main() -> int:
    await _try("fetch_historical_candles(NATURALGAS, HOUR, 5)",
               fetch_historical_candles.handler(
                   {"instrument": "NATURALGAS", "resolution": "HOUR", "lookback_bars": 5}))

    await _try("get_open_positions()",
               get_open_positions.handler({}))

    await _try("get_recent_trade_outcomes(NATURALGAS, 7 days)",
               get_recent_trade_outcomes.handler(
                   {"instrument": "NATURALGAS", "days": 7}))

    await _try("get_todays_pnl()",
               get_todays_pnl.handler({}))

    await _try("recall_similar_past_reviews(NATURALGAS, BUY, Gasbert, BOS_BREAKOUT)",
               recall_similar_past_reviews.handler(
                   {"instrument": "NATURALGAS", "direction": "BUY",
                    "strategy": "Gasbert", "event_type": "BOS_BREAKOUT", "limit": 5}))

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
