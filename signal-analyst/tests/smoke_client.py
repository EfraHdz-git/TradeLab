"""Live end-to-end smoke test — POSTs a fake signal to a running analyst service.

Usage:
  # Terminal 1 — start the service
  uvicorn src.main:app --host 127.0.0.1 --port 5030 --reload

  # Terminal 2 — run this client
  python tests/smoke_client.py

The service will spawn a real Claude Agent SDK session. Expect ~45–90s per call
(observed 56s with 8 tool calls in dev).
"""

from __future__ import annotations

import json
import sys

import httpx

BASE_URL = "http://127.0.0.1:5030"

SAMPLE_PAYLOAD = {
    "signal": {
        "strategy": "Gasbert",
        "instrument": "NATURALGAS",
        "direction": "BUY",
        "entry_price": 2.8265,
        "position_size": 800,
        "account": {"id": "299082010457069070", "label": "Codetrend_Gasbert"},
        "triggered_at": "2026-04-22T15:47:32Z",
        "indicators": {
            "ema9": 2.8297, "ema21": 2.8253, "ema50": 2.8174,
            "rsi14": 55.0, "atr": 0.011, "adx": 22.0,
        },
        "ml_output": {
            "model": "GASBERT_DualEvent_Hybrid_v0",
            "confidence": 0.72,
            "expected_mfe_usd": 150.0,
            "event_type": "BOS_BREAKOUT",
        },
        "entry_reason": "Gasbert_BOS_BREAKOUT_BUY_Conf72%_MFE$150",
        "expected_holding_minutes": 180,
    },
    "filter_results": {
        "counter_trend": {
            "enabled_as_gate": False,
            "would_have": "FAIL",
            "detail": "event-trained model; counter-trend filter disabled intentionally",
        },
        "ema9_distance": {
            "enabled_as_gate": False,
            "would_have": "PASS",
            "value": 0.42,
            "threshold": 1.0,
        },
    },
    "context": {
        "open_positions_count": 2,
        "todays_pnl_usd": 208.0,
        "losses_today_same_direction": 0,
        "dca_group_state": "entry_1_of_3",
    },
}


def main() -> int:
    print(f"POST {BASE_URL}/analyze-signal — may take 45–90s for the agent to complete...")
    with httpx.Client(timeout=200.0) as c:
        # Health first
        h = c.get(f"{BASE_URL}/health").json()
        print("health:", h)
        r = c.post(f"{BASE_URL}/analyze-signal", json=SAMPLE_PAYLOAD)
        print(f"status: {r.status_code}")
        try:
            print(json.dumps(r.json(), indent=2))
        except Exception:
            print(r.text)
        return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
