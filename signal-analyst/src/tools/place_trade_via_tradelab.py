"""Tool: place_trade_via_tradelab.

Submit a trade to the TradeLab-Backend via its internal-only NatGasAgentTrading
endpoint (loopback-authorized, no JWT needed — the .NET controller validates
the caller's IP is 127.0.0.1). Reuses the same ManualTradingService backend
as human-facing trades, so position monitor + all side effects fire identically.

ONLY called AFTER the reviewer agent has returned ALLOW. The discovery agent's
service (natgas_trader.py) orchestrates the sequence:

  discovery → reviewer (/analyze-signal) → if ALLOW → place_trade_via_tradelab

The tool just posts; it doesn't re-check the reviewer or pre-flight guards.
Those are the orchestrator's responsibility.
"""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

import httpx

from ._sdk import tool


# The .NET backend is on the same host — loopback only.
TRADELAB_BASE_URL = os.environ.get("TRADELAB_BACKEND_URL", "http://127.0.0.1:5010")


@tool(
    "place_trade_via_tradelab",
    "Submit a BUY or SELL trade on NATURALGAS to the TradeLab backend via POST "
    "/api/NatGasAgentTrading/signal (loopback-only endpoint, no JWT needed). Returns the HTTP "
    "response including the generated trade_id on success. Only call this AFTER the reviewer "
    "agent has returned ALLOW. Inputs: instrument, direction (BUY|SELL), entry_price, size, "
    "entry_reason (short string identifying the setup + confidence).",
    {
        "instrument": str,
        "direction": str,
        "entry_price": float,
        "size": float,
        "entry_reason": str,
    },
)
async def place_trade_via_tradelab(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    direction = args["direction"].upper()
    entry_price = float(args["entry_price"])
    size = float(args["size"])
    entry_reason = args["entry_reason"][:200]

    if direction == "BUY":
        signal_type = "LONG"
    elif direction == "SELL":
        signal_type = "SHORT"
    else:
        return {"error": f"direction must be BUY or SELL, got {direction!r}"}

    payload = {
        "signal_type": signal_type,
        "instrument": instrument,
        "timeframe": "240",   # 4H in minutes
        "entry_price": entry_price,
        "size": size,
        "entry_reason": entry_reason,
        "trade_id": f"natgas_agent_{uuid4().hex[:16]}",
    }

    url = f"{TRADELAB_BASE_URL}/api/NatGasAgentTrading/signal"

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload, headers={"Content-Type": "application/json"})
        if resp.status_code >= 400:
            return {
                "error": f"HTTP {resp.status_code}",
                "body": resp.text[:500],
                "payload_sent": payload,
            }
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text}
        return {
            "status": "placed",
            "http_status": resp.status_code,
            "response": data,
            "client_trade_id": payload["trade_id"],
        }
    except httpx.TimeoutException:
        return {"error": "timeout posting to TradeLab", "payload_sent": payload}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}", "payload_sent": payload}


__all__ = ["place_trade_via_tradelab"]
