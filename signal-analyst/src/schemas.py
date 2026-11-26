"""Pydantic request and response models for the analyst HTTP contract.

This is the wire format TradeLab-Backend uses to send signals in, and what the
analyst returns. Keep field names stable — any rename is a breaking change to
TradeLab-Backend.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


# ─── Incoming signal ─────────────────────────────────────────────────────────

class AccountInfo(BaseModel):
    id: str
    label: str
    # initial_capital intentionally omitted — TradeLab-Backend handles position sizing;
    # exposing a small "account capital" would make the analyst wrongly protective.


class Indicators(BaseModel):
    ema9: float | None = None
    ema21: float | None = None
    ema50: float | None = None
    rsi14: float | None = None
    atr: float | None = None
    adx: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    bb_upper: float | None = None
    bb_mid: float | None = None
    bb_lower: float | None = None
    volume: float | None = None

    # Risk-management context — populated by EventEntryStrategy + H1MfeMlStrategy at signal time.
    # The agent uses these to compute "is target reachable in the holding window?" rather than
    # treating ALLOW as binary on structural validity alone.
    volume_ratio: float | None = None  # current bar / 20-bar SMA; 1.5+ = above-avg participation
    take_profit_r: float | None = None  # PositionMonitor's fixed TP (0.5R most, 1.0R for NG)
    stop_loss_r: float | None = None  # DCA hard-stop in R (typically 1.5)
    max_holding_minutes: int | None = None  # broker auto-close cap (~120 for .NET-placed trades)


# Event type vocabulary. The TradeLab ML pipeline emits these canonical names;
# the discovery scout adds additional playbook names (TREND_PULLBACK_EMA, FVG_CONTINUATION,
# SWEEP_RECLAIM_REVERSAL, OPENING_DRIVE, GAP_FILL, FOMC_REVERSAL, etc.). Kept as a
# documentation reference; the field below accepts any string to allow both pipelines.
ML_EVENT_TYPES = (
    "EMA9_BOUNCE", "EMA21_BOUNCE", "EMA50_BOUNCE",
    "BOS_BREAKOUT",
    "SWEEP_RECLAIM",
    "RANGE_BREAKOUT",
    "MOMENTUM_EXPANSION",
    "SESSION_IMPULSE",
    "EMA_CROSSOVER",
    "RSI_REVERSAL",
)


class MLOutput(BaseModel):
    model: str = Field(..., description="Model name, e.g. GASBERT_DualEvent_Hybrid_v0")
    confidence: float = Field(..., ge=0.0, le=1.0)
    expected_mfe_usd: float | None = None
    event_type: str | None = Field(
        None,
        description="Setup/playbook identifier — one of ML_EVENT_TYPES for TradeLab pipeline "
                    "signals, OR one of the discovery scout's playbook names. The analyst loads "
                    "src/playbooks/<event_type>.md if present. Validation is lenient: any string accepted.",
    )
    predicted_log_mfe: float | None = None
    threshold_log: float | None = None


class SignalPayload(BaseModel):
    strategy: str = Field(
        ...,
        description="Strategy identifier — one of H1MfeMl, Hourly, M15, Gasbert, Usoii, Loi, Goi, Silvio, Rus, Quini, Libra, Coop, Yeni, Dus",
    )
    instrument: str = Field(..., description="e.g. NATURALGAS, OIL_CRUDE, US100, ...")
    direction: Literal["BUY", "SELL"]
    entry_price: float
    position_size: float
    account: AccountInfo
    triggered_at: datetime
    indicators: Indicators
    ml_output: MLOutput | None = None
    entry_reason: str | None = None
    expected_holding_minutes: int | None = Field(
        None,
        description="Typical time-to-exit for this strategy (e.g. 60 for H1 strategies, "
                    "120 for event strategies). Used by the analyst to decide how far ahead "
                    "in the calendar/news horizon is worth weighing.",
    )


class FilterVerdict(BaseModel):
    enabled_as_gate: bool = Field(
        ...,
        description="Whether this filter is currently configured to block trades. If false, the filter is still evaluated and the result included for the analyst as context only.",
    )
    would_have: Literal["PASS", "FAIL", "UNKNOWN"]
    detail: str | None = None
    value: float | None = None
    threshold: float | None = None


class FilterResults(BaseModel):
    counter_trend: FilterVerdict
    ema9_distance: FilterVerdict


class SignalContext(BaseModel):
    """Runtime state not part of the signal itself but useful for the analyst."""
    open_positions_count: int = 0
    todays_pnl_usd: float = 0.0
    losses_today_same_direction: int = 0
    dca_group_state: str | None = None  # e.g. "entry_1_of_3", "standalone"


class SignalReviewRequest(BaseModel):
    signal: SignalPayload
    filter_results: FilterResults
    context: SignalContext = Field(default_factory=SignalContext)


# ─── Outgoing verdict ─────────────────────────────────────────────────────────

Verdict = Literal["ALLOW", "BLOCK"]


class SignalReviewResponse(BaseModel):
    verdict: Verdict
    confidence: float = Field(..., ge=0.0, le=1.0)
    reasoning: str
    red_flags: list[str] = Field(default_factory=list)
    green_flags: list[str] = Field(default_factory=list)

    # Service-side metadata — not asked of the agent, filled in by us
    review_id: str
    latency_ms: int
    model: str
    tools_used: int = 0
    fail_open: bool = Field(
        False,
        description="True if the verdict is a fail-open default (analyst was unavailable or errored).",
    )


# ─── Personal Advisor ────────────────────────────────────────────────────────
# Different agent (different prompt, different role) for user-initiated long-term
# trade-idea reviews via the frontend. Form-based, one-shot, returns markdown.

AdvisorInstrument = Literal["NATURALGAS", "OIL_CRUDE", "US100"]
AdvisorDirection = Literal["BUY", "SELL"]


class AdvisorPositionInfo(BaseModel):
    has_position: bool = False
    side: AdvisorDirection | None = None
    entry_price: float | None = None
    opened_at: str | None = None  # ISO date or human descriptor; agent treats as context only


class AdvisorRequest(BaseModel):
    instrument: AdvisorInstrument
    direction: AdvisorDirection
    position: AdvisorPositionInfo = Field(default_factory=AdvisorPositionInfo)
    # PDF text is injected into the prompt by the endpoint — not a request field directly.


class AdvisorResponse(BaseModel):
    analysis_markdown: str
    instrument: str
    direction: str
    used_uploaded_report: bool = False
    report_date: str | None = None
    tools_used: int = 0
    latency_ms: int
    model: str


# ─── Health ─────────────────────────────────────────────────────────────────

class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    model: str
    db: Literal["connected", "down", "unknown"] = "unknown"
    version: str = "0.1.0"
