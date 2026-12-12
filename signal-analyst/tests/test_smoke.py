"""Smoke tests: verdict JSON parser, request schema, fail-open pathway.

These are offline — they don't invoke the Claude model. For a real end-to-end
run against the model, use `python tests/smoke_client.py` which POSTs to a
running uvicorn instance.
"""

from __future__ import annotations

import json

import pytest

from src.agent import extract_verdict_json
from src.schemas import (
    AccountInfo,
    FilterResults,
    FilterVerdict,
    Indicators,
    MLOutput,
    SignalContext,
    SignalPayload,
    SignalReviewRequest,
)


def _make_request() -> SignalReviewRequest:
    return SignalReviewRequest(
        signal=SignalPayload(
            strategy="Gasbert",
            instrument="NATURALGAS",
            direction="BUY",
            entry_price=2.8265,
            position_size=800,
            account=AccountInfo(id="299082010457069070", label="Codetrend_Gasbert"),
            triggered_at="2026-04-22T15:47:32Z",
            indicators=Indicators(ema9=2.8297, ema21=2.8253, ema50=2.8174, rsi14=55.0, atr=0.011, adx=22.0),
            ml_output=MLOutput(model="GASBERT_DualEvent_Hybrid_v0", confidence=0.72,
                               expected_mfe_usd=150.0, event_type="BOS_BREAKOUT"),
            entry_reason="Gasbert_BOS_BREAKOUT_BUY_Conf72%_MFE$150",
            expected_holding_minutes=180,
        ),
        filter_results=FilterResults(
            counter_trend=FilterVerdict(enabled_as_gate=False, would_have="FAIL",
                                        detail="event-trained model, counter-trend filter disabled"),
            ema9_distance=FilterVerdict(enabled_as_gate=False, would_have="PASS",
                                        value=0.42, threshold=1.0),
        ),
        context=SignalContext(open_positions_count=2, todays_pnl_usd=208.0, losses_today_same_direction=0),
    )


def test_request_schema_round_trip() -> None:
    req = _make_request()
    dumped = req.model_dump(mode="json")
    assert dumped["signal"]["instrument"] == "NATURALGAS"
    assert dumped["filter_results"]["counter_trend"]["enabled_as_gate"] is False
    # Should re-parse cleanly
    SignalReviewRequest.model_validate(dumped)


def test_extract_verdict_from_fenced_block() -> None:
    text = (
        "Based on my review, here is the verdict:\n\n"
        "```json\n"
        '{"verdict":"BLOCK","confidence":0.7,"reasoning":"EIA imminent","red_flags":["news"],"green_flags":[]}\n'
        "```\n"
        "That's my final answer."
    )
    v = extract_verdict_json(text)
    assert v is not None
    assert v["verdict"] == "BLOCK"
    assert v["confidence"] == pytest.approx(0.7)


def test_extract_verdict_from_bare_json() -> None:
    text = "stuff before {\"verdict\":\"ALLOW\",\"confidence\":0.5,\"reasoning\":\"x\"} stuff after"
    v = extract_verdict_json(text)
    assert v is not None
    assert v["verdict"] == "ALLOW"


def test_extract_verdict_returns_none_on_garbage() -> None:
    assert extract_verdict_json("no json here at all") is None
    assert extract_verdict_json("```json\n{not: valid}\n```") is None


def test_extract_verdict_prefers_last_block() -> None:
    text = (
        "```json\n{\"verdict\":\"ALLOW\",\"confidence\":0.3,\"reasoning\":\"first\"}\n```\n"
        "wait, revising:\n"
        "```json\n{\"verdict\":\"BLOCK\",\"confidence\":0.8,\"reasoning\":\"second\"}\n```\n"
    )
    v = extract_verdict_json(text)
    assert v is not None
    assert v["verdict"] == "BLOCK"
    assert v["reasoning"] == "second"
