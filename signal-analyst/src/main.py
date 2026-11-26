"""FastAPI entry point. Exposes /analyze-signal, /personal-advisor/*, /health."""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .agent import review_signal
from .config import get_settings
from .db import DbUnavailable, fetchall, ping as db_ping
from .personal_advisor import run_advisor
from .schemas import (
    AdvisorPositionInfo,
    AdvisorRequest,
    AdvisorResponse,
    HealthResponse,
    SignalReviewRequest,
    SignalReviewResponse,
)
from .services.natgas_pdf_parser import parse_and_save

logging.basicConfig(
    level=get_settings().log_level,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("analyst")

app = FastAPI(
    title="TradeLab Signal Analyst",
    version="0.1.0",
    description="Claude Agent SDK service that reviews trade signals pre-execution.",
)

# ─── Rate guard: protect team-plan 5h quota ────────────────────────────────────

_signal_timestamps: deque[float] = deque()
_signal_lock = Lock()


def _record_and_check_rate_limit() -> bool:
    """Return True if we're under the configured cap, False if not.

    Also prunes old entries older than 5h from the in-memory deque.
    """
    settings = get_settings()
    now = time.monotonic()
    cutoff = now - 5 * 60 * 60
    with _signal_lock:
        while _signal_timestamps and _signal_timestamps[0] < cutoff:
            _signal_timestamps.popleft()
        if len(_signal_timestamps) >= settings.max_signals_per_5h_window:
            return False
        _signal_timestamps.append(now)
        return True


# ─── Routes ───────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    settings = get_settings()
    db_state = "connected" if db_ping() else "down"
    return HealthResponse(
        status="ok" if db_state == "connected" else "degraded",
        model=settings.model,
        db=db_state,
    )


@app.post("/analyze-signal", response_model=SignalReviewResponse)
async def analyze_signal(req: SignalReviewRequest) -> SignalReviewResponse:
    if not _record_and_check_rate_limit():
        log.warning("rate_limit_hit", extra={"strategy": req.signal.strategy})
        # Fail-open at rate limit too — caller treats as analyst-unavailable
        from .agent import _fail_open
        from uuid import uuid4
        return _fail_open(f"rev_{uuid4().hex[:12]}", 0,
                          "rate limit — 5h signal cap reached, skipping analyst review")

    log.info(
        "analyze_signal",
        extra={
            "strategy": req.signal.strategy,
            "instrument": req.signal.instrument,
            "direction": req.signal.direction,
        },
    )
    try:
        response = await review_signal(req)
    except Exception as e:
        log.exception("unhandled error in analyst")
        raise HTTPException(status_code=500, detail=str(e)) from e

    log.info(
        "analyze_signal_done",
        extra={
            "review_id": response.review_id,
            "verdict": response.verdict,
            "latency_ms": response.latency_ms,
            "fail_open": response.fail_open,
        },
    )
    return response


# ─── Personal advisor (user-initiated, multi-week framing) ────────────────────

@app.post("/personal-advisor/upload-natgas-report")
async def upload_natgas_report(file: UploadFile = File(...)) -> dict:
    """Accept a NatGas Central daily PDF, parse, save to daily_fundamentals table.

    Idempotent on (instrument='NATURALGAS', report_date, source='natgas_central') —
    re-uploading the same day's report updates the row instead of duplicating.
    """
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="file must be a .pdf")
    pdf_bytes = await file.read()
    if len(pdf_bytes) == 0:
        raise HTTPException(status_code=400, detail="empty file")
    # 20MB cap — image-based PDFs from browser print are ~10MB; allow headroom
    if len(pdf_bytes) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="file > 20MB")
    try:
        # Async pipeline: regex first, vision fallback for image-based PDFs
        from .services.natgas_pdf_parser import parse_and_save_async
        result = await parse_and_save_async(
            pdf_bytes,
            instrument="NATURALGAS",
            uploaded_by="advisor_user",
        )
    except Exception as e:
        log.exception("natgas pdf parse failed")
        raise HTTPException(status_code=500, detail=f"parse_failed: {e}") from e
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return {
        "ok": True,
        "report_date": result.get("report_date"),
        "raw_text_len": result.get("raw_text_len"),
        "extracted_field_count": sum(1 for v in result.values() if v not in (None, [], {})),
    }


@app.post("/personal-advisor/analyze", response_model=AdvisorResponse)
async def personal_advisor_analyze(
    instrument: str = Form(...),
    direction: str = Form(...),
    has_position: bool = Form(False),
    position_side: str | None = Form(None),
    entry_price: float | None = Form(None),
    opened_at: str | None = Form(None),
    pdf: UploadFile | None = File(None),
) -> AdvisorResponse:
    """Run the personal advisor for a user-supplied trade idea. Multipart form so
    the (optional) PDF can be uploaded in the same request as the form fields.

    If a PDF is included, parse + save before invoking the advisor — that way
    `get_latest_ng_report` inside the advisor pipeline picks up today's upload.
    """
    # Optional inline PDF upload (advisor will read latest from DB)
    if pdf is not None and pdf.filename:
        if not pdf.filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="pdf field must be a .pdf")
        pdf_bytes = await pdf.read()
        if pdf_bytes:
            if len(pdf_bytes) > 20 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="pdf > 20MB")
            try:
                from .services.natgas_pdf_parser import parse_and_save_async
                await parse_and_save_async(
                    pdf_bytes,
                    instrument="NATURALGAS",
                    uploaded_by="advisor_user",
                )
            except Exception as e:
                log.warning("inline PDF parse failed (continuing without): %s", e)

    # Build request model
    try:
        req = AdvisorRequest(
            instrument=instrument,  # validated by Literal
            direction=direction,
            position=AdvisorPositionInfo(
                has_position=has_position,
                side=position_side if has_position else None,
                entry_price=entry_price if has_position else None,
                opened_at=opened_at if has_position else None,
            ),
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    log.info("advisor_request",
             extra={"instrument": req.instrument, "direction": req.direction,
                    "has_position": req.position.has_position})
    try:
        response = await run_advisor(req)
    except Exception as e:
        log.exception("advisor unhandled error")
        raise HTTPException(status_code=500, detail=str(e)) from e
    log.info("advisor_done",
             extra={"instrument": req.instrument, "tools_used": response.tools_used,
                    "latency_ms": response.latency_ms,
                    "used_uploaded_report": response.used_uploaded_report})
    return response


@app.get("/personal-advisor/analyses")
async def list_advisor_analyses(
    limit: int = 100,
    instrument: str | None = None,
    direction: str | None = None,
) -> list[dict]:
    """Return saved advisor analyses, newest first. Filter by instrument/direction
    optionally. The frontend Historical page consumes this."""
    limit = max(1, min(int(limit), 500))
    where = []
    params: list = []
    if instrument:
        where.append("instrument = ?")
        params.append(instrument)
    if direction:
        where.append("direction = ?")
        params.append(direction)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    sql = f"""
        SELECT TOP ({limit})
            id, created_at, instrument, direction,
            has_position, position_side, entry_price, opened_at_text,
            used_uploaded_report, pdf_report_date,
            analysis_markdown, status, error_detail,
            tools_used, latency_ms, model
        FROM advisor_analyses
        {where_sql}
        ORDER BY created_at DESC
    """
    try:
        rows = fetchall(sql, tuple(params))
    except DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e
    out = []
    for r in rows:
        out.append({
            "id": int(r["id"]),
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "instrument": r["instrument"],
            "direction": r["direction"],
            "has_position": bool(r["has_position"]),
            "position_side": r["position_side"],
            "entry_price": float(r["entry_price"]) if r["entry_price"] is not None else None,
            "opened_at": r["opened_at_text"],
            "used_uploaded_report": bool(r["used_uploaded_report"]),
            "pdf_report_date": r["pdf_report_date"].isoformat() if r["pdf_report_date"] else None,
            "analysis_markdown": r["analysis_markdown"],
            "status": r["status"],
            "error_detail": r["error_detail"],
            "tools_used": r["tools_used"],
            "latency_ms": r["latency_ms"],
            "model": r["model"],
        })
    return out


# ─── Scout — chart data for the Structure Trainer ─────────────────────────────

# How long each TF window covers, used to bound the partial-bar build.
_TF_WINDOW = {
    "HOUR":   timedelta(hours=1),
    "HOUR_4": timedelta(hours=4),
    "DAY":    timedelta(days=1),
}


def _build_partial_tail_from_m15(
    instrument: str,
    resolution: str,
) -> dict[str, Any] | None:
    """Aggregate the M15 candles inside the current (in-progress) TF window into
    a partial bar. Returns None if M15 has no candles. Caller compares the
    returned timestamp to the last aggregated bar to decide replace vs append.

    Lets the chart show fresher prices than the cached HOUR/HOUR_4/DAY
    aggregator can produce — when the in-progress HOUR row in DB is stale
    relative to the freshest M15 row, this rebuilds the bar's close from M15.
    """
    from .tools.get_higher_tf_summary import _fourh_bucket_start, _f as _to_float

    if resolution not in _TF_WINDOW:
        return None

    m15_rows = fetchall(
        "SELECT TOP 200 timestamp, open_price, high_price, low_price, close_price, volume "
        "FROM historical_candles WHERE epic = ? AND resolution = 'MINUTE_15' "
        "ORDER BY timestamp DESC",
        (instrument,),
    )
    if not m15_rows:
        return None
    m15_rows.reverse()  # chronological
    latest_m15_ts: datetime = m15_rows[-1]["timestamp"]

    # Determine which TF window the latest M15 belongs to (bucket start)
    if resolution == "HOUR":
        bucket_start = latest_m15_ts.replace(minute=0, second=0, microsecond=0)
    elif resolution == "HOUR_4":
        bucket_start = _fourh_bucket_start(latest_m15_ts)
    else:  # DAY
        bucket_start = datetime(
            latest_m15_ts.year, latest_m15_ts.month, latest_m15_ts.day,
            tzinfo=latest_m15_ts.tzinfo,
        )

    window_end = bucket_start + _TF_WINDOW[resolution]
    window_m15 = [m for m in m15_rows if bucket_start <= m["timestamp"] < window_end]
    if not window_m15:
        return None

    return {
        "timestamp": bucket_start,
        "open":   _to_float(window_m15[0]["open_price"]),
        "high":   max(_to_float(m["high_price"]) for m in window_m15),
        "low":    min(_to_float(m["low_price"])  for m in window_m15),
        "close":  _to_float(window_m15[-1]["close_price"]),
        "volume": sum(_to_float(m.get("volume") or 0) for m in window_m15),
    }


@app.get("/scout/structure")
async def scout_structure(
    instrument: str = "NATURALGAS",
    resolution: str = "HOUR_4",
    lookback_bars: int = 120,
) -> dict:
    """Bundle bars + labeled swings + zones + trend_state into a single payload
    the frontend chart can render directly. Read-only, fast (no LLM call —
    just deterministic tool execution).
    """
    from .tools.detect_candle_patterns import _fetch_ohlc
    from .tools.detect_swings_and_trendlines import _find_swings
    from .tools.detect_support_resistance import _atr14_from_bars, _cluster_levels
    from .tools.detect_structural_sequence import _classify_state, _next_retest_zone

    resolution = resolution.upper()
    if resolution not in ("MINUTE_15", "HOUR", "HOUR_4", "DAY", "WEEK"):
        raise HTTPException(status_code=400, detail=f"unsupported resolution: {resolution}")
    lookback_bars = max(30, min(int(lookback_bars), 300))

    try:
        bars = _fetch_ohlc(instrument, resolution, lookback_bars)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"fetch_ohlc_failed: {e}") from e

    # Refresh the tail using a partial bar built directly from M15. The cached
    # HOUR row updates less often than M15, so when an HOUR bar is in progress
    # its close lags real price. Always replace the last aggregated bar with
    # the M15-derived partial if their buckets line up; append a new bar if
    # the M15 has rolled into a fresh bucket.
    if resolution in _TF_WINDOW:
        try:
            partial = _build_partial_tail_from_m15(instrument, resolution)
            if partial is not None:
                if bars and bars[-1]["timestamp"] == partial["timestamp"]:
                    bars[-1] = partial
                elif not bars or partial["timestamp"] > bars[-1]["timestamp"]:
                    bars.append(partial)
        except Exception as e:
            log.warning("partial tail build failed for %s %s: %s", instrument, resolution, e)

    if len(bars) < 20:
        return {"instrument": instrument, "resolution": resolution,
                "bars": [], "error": "insufficient_bars"}

    # Compute swings, ATR, zones, structural state
    highs, lows = _find_swings(bars, lookback=2)
    atr = _atr14_from_bars(bars, 14)
    all_swings = highs + lows
    zones = _cluster_levels(all_swings, 0.5 * atr if atr > 0 else 0.0, atr=atr)

    # Sort newest → oldest for classification
    highs_sorted = sorted(highs, key=lambda s: s["bar_index_from_latest"])
    lows_sorted = sorted(lows, key=lambda s: s["bar_index_from_latest"])
    h_prices = [s["price"] for s in highs_sorted]
    l_prices = [s["price"] for s in lows_sorted]
    trend_state = _classify_state(h_prices, l_prices)
    retest = _next_retest_zone(trend_state, highs_sorted, lows_sorted, atr)

    # Chart fallback: when the trend classifier returns UNCLEAR/RANGE we still
    # want to show *something* anchored on the most recent reaction so the
    # learner can study where price last bounced. Anchor on whichever swing is
    # most recent (lowest bar_index_from_latest). This deliberately does NOT
    # touch _next_retest_zone — the trading agents still need its strict
    # UNCLEAR=>None behavior to avoid acting on muddy structure.
    if retest is None and atr and atr > 0:
        candidates = []
        if highs_sorted:
            candidates.append(("high", highs_sorted[0]))
        if lows_sorted:
            candidates.append(("low",  lows_sorted[0]))
        if candidates:
            kind, anchor = min(candidates, key=lambda c: c[1].get("bar_index_from_latest", 9999))
            anchor_price = anchor["price"]
            if kind == "low":
                retest = {
                    "type": "structural_low_retest",
                    "anchor_price": round(anchor_price, 6),
                    "anchor_bar_idx": anchor.get("bar_index_from_latest"),
                    "zone_low":  round(anchor_price - 0.5 * atr, 6),
                    "zone_high": round(anchor_price + 0.5 * atr, 6),
                    "interpretation": (
                        f"Trend state is {trend_state.replace('_', ' ').lower()}. "
                        f"Most recent reaction was a swing low at {anchor_price:.4f} — "
                        f"watch ±0.5 ATR around this level for a defended retest if buyers "
                        f"step back in."
                    ),
                }
            else:
                retest = {
                    "type": "structural_high_retest",
                    "anchor_price": round(anchor_price, 6),
                    "anchor_bar_idx": anchor.get("bar_index_from_latest"),
                    "zone_low":  round(anchor_price - 0.5 * atr, 6),
                    "zone_high": round(anchor_price + 0.5 * atr, 6),
                    "interpretation": (
                        f"Trend state is {trend_state.replace('_', ' ').lower()}. "
                        f"Most recent reaction was a swing high at {anchor_price:.4f} — "
                        f"watch ±0.5 ATR around this level for a rejection if sellers "
                        f"step back in."
                    ),
                }

    # Label each swing as HH / HL / LH / LL by comparing to the immediately
    # preceding swing of the SAME type (older → newer).
    def _label_swings(swings_oldest_first: list[dict], kind: str) -> list[dict]:
        labels = []
        prev_price = None
        for s in swings_oldest_first:
            if prev_price is None:
                tag = "H1" if kind == "high" else "L1"
            else:
                if kind == "high":
                    tag = "HH" if s["price"] > prev_price else "LH"
                else:
                    tag = "HL" if s["price"] > prev_price else "LL"
            labels.append({**s, "label": tag, "kind": kind})
            prev_price = s["price"]
        return labels

    highs_oldest_first = list(reversed(highs_sorted))
    lows_oldest_first = list(reversed(lows_sorted))
    labeled_highs = _label_swings(highs_oldest_first, "high")
    labeled_lows = _label_swings(lows_oldest_first, "low")

    # Frontend chart needs UNIX timestamps for lightweight-charts; bars carry
    # the original timestamp object, convert here.
    def _ts(b: Any) -> int:
        t = b["timestamp"]
        if hasattr(t, "timestamp"):
            return int(t.timestamp())
        try:
            return int(t)
        except Exception:
            return 0

    bars_out = [{
        "time":  _ts(b),
        "open":  round(b["open"],  6),
        "high":  round(b["high"],  6),
        "low":   round(b["low"],   6),
        "close": round(b["close"], 6),
    } for b in bars]

    def _swing_out(s: dict) -> dict:
        bar = bars[len(bars) - 1 - s["bar_index_from_latest"]]
        return {
            "time":      _ts(bar),
            "price":     round(s["price"], 6),
            "label":     s["label"],
            "kind":      s["kind"],
            "bar_index_from_latest": s["bar_index_from_latest"],
        }

    return {
        "instrument":    instrument,
        "resolution":    resolution,
        "current_price": round(bars[-1]["close"], 6),
        "atr_14":        round(atr, 6) if atr else None,
        "trend_state":   trend_state,
        "bars":          bars_out,
        "highs":         [_swing_out(s) for s in labeled_highs],
        "lows":          [_swing_out(s) for s in labeled_lows],
        "zones":         zones,
        "next_retest_zone": retest,
    }


# ─── Scout — scheduled-run history (read-only) ────────────────────────────────

@app.get("/scout/scheduled-runs")
async def scout_scheduled_runs(limit: int = 100, instrument: str | None = None) -> list[dict]:
    """Return the most recent scheduled scout runs (auto-fires by the systemd
    timer). Excludes manual /experimental-ng/run invocations entirely.

    Optional `instrument` filter: pass NATURALGAS / OIL_CRUDE / US500 to scope
    to a single market. Omit (or pass 'ALL') to return all instruments mixed.
    """
    from .db import fetchall as _fetchall, DbUnavailable as _DbUnavailable
    limit = max(1, min(int(limit), 500))
    instrument_filter = (instrument or "").upper().strip()
    if instrument_filter and instrument_filter != "ALL":
        where = "WHERE instrument = ?"
        params: tuple = (limit, instrument_filter)
    else:
        where = ""
        params = (limit,)
    try:
        rows = _fetchall(
            f"""
            SELECT TOP (?)
                run_id, ran_at, instrument, action, direction, setup_type,
                entry_price, confidence, reasoning, plain_english_summary,
                skipped_at_step, skip_reason,
                trade_id, placement_status,
                latency_ms, tools_used, model
            FROM experimental_scheduled_runs
            {where}
            ORDER BY ran_at DESC
            """,
            params,
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    out = []
    for r in rows:
        out.append({
            "run_id":      r["run_id"],
            "ran_at":      r["ran_at"].isoformat() if r["ran_at"] else None,
            "instrument":  r["instrument"],
            "action":      r["action"],
            "direction":   r["direction"],
            "setup_type":  r["setup_type"],
            "entry_price": float(r["entry_price"]) if r["entry_price"] is not None else None,
            "confidence":  float(r["confidence"]) if r["confidence"] is not None else None,
            "reasoning":   r["reasoning"],
            "plain_english_summary": r["plain_english_summary"],
            "skipped_at_step": r["skipped_at_step"],
            "skip_reason":     r["skip_reason"],
            "trade_id":        r["trade_id"],
            "placement_status": r["placement_status"],
            "latency_ms":  r["latency_ms"],
            "tools_used":  r["tools_used"],
            "model":       r["model"],
        })
    return out


# ─── Scout — latest entry review per instrument ───────────────────────────────

@app.get("/scout/latest-entry-reviews")
async def scout_latest_entry_reviews() -> list[dict]:
    """Return the LATEST entry-mode strategist fire per instrument (≤3 rows).
    "Entry-mode" = excludes EXIT_REVIEW, SKIPPED, and AGENT_ERROR — those aren't
    a fresh structural read of the market.

    Used by the frontend's Entry Reviews tab: one card per instrument
    showing "what does each strategist think right now?"
    """
    from .db import fetchall as _fetchall, DbUnavailable as _DbUnavailable
    try:
        rows = _fetchall(
            """
            WITH ranked AS (
                SELECT run_id, ran_at, instrument, action, direction, setup_type,
                       entry_price, confidence, reasoning, plain_english_summary,
                       skipped_at_step, skip_reason, trade_id, placement_status,
                       latency_ms, tools_used, model,
                       ROW_NUMBER() OVER (PARTITION BY instrument ORDER BY ran_at DESC) AS rn
                FROM experimental_scheduled_runs
                WHERE action NOT IN ('EXIT_REVIEW', 'SKIPPED', 'AGENT_ERROR')
            )
            SELECT run_id, ran_at, instrument, action, direction, setup_type,
                   entry_price, confidence, reasoning, plain_english_summary,
                   skipped_at_step, skip_reason, trade_id, placement_status,
                   latency_ms, tools_used, model
            FROM ranked WHERE rn = 1
            ORDER BY instrument
            """,
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    return [{
        "run_id":      r["run_id"],
        "ran_at":      r["ran_at"].isoformat() if r["ran_at"] else None,
        "instrument":  r["instrument"],
        "action":      r["action"],
        "direction":   r["direction"],
        "setup_type":  r["setup_type"],
        "entry_price": float(r["entry_price"]) if r["entry_price"] is not None else None,
        "confidence":  float(r["confidence"]) if r["confidence"] is not None else None,
        "reasoning":   r["reasoning"],
        "plain_english_summary": r["plain_english_summary"],
        "skipped_at_step":  r["skipped_at_step"],
        "skip_reason":      r["skip_reason"],
        "trade_id":         r["trade_id"],
        "placement_status": r["placement_status"],
        "latency_ms":  r["latency_ms"],
        "tools_used":  r["tools_used"],
        "model":       r["model"],
    } for r in rows]


# ─── Scout — latest ACTIVE trigger per (instrument, kind) ─────────────────────

@app.get("/scout/active-triggers-latest")
async def scout_active_triggers_latest() -> list[dict]:
    """Return the LATEST ACTIVE trigger per (instrument, trigger_kind) — at
    most 6 rows (3 instruments × ENTRY/EXIT). What the watcher is currently
    watching, in compact form for the Triggers tab.

    Includes parsed conditions JSON so the frontend can render plain English.
    """
    from .db import fetchall as _fetchall, DbUnavailable as _DbUnavailable
    try:
        rows = _fetchall(
            """
            WITH ranked AS (
                SELECT trigger_id, parent_run_id, created_at, expires_at,
                       instrument, name, side, setup_type, confidence,
                       conditions_json, trade_size, trade_stop_price, trade_take_profit,
                       reasoning, status, trigger_kind, trade_id, close_reason,
                       last_eval_at, last_eval_result,
                       ROW_NUMBER() OVER (PARTITION BY instrument, trigger_kind ORDER BY created_at DESC) AS rn
                FROM experimental_watch_triggers
                WHERE status = 'ACTIVE' AND expires_at > SYSUTCDATETIME()
            )
            SELECT trigger_id, parent_run_id, created_at, expires_at,
                   instrument, name, side, setup_type, confidence,
                   conditions_json, trade_size, trade_stop_price, trade_take_profit,
                   reasoning, status, trigger_kind, trade_id, close_reason,
                   last_eval_at, last_eval_result
            FROM ranked WHERE rn = 1
            ORDER BY instrument, trigger_kind
            """,
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    out = []
    for r in rows:
        try:
            conditions = json.loads(r["conditions_json"]) if r["conditions_json"] else []
        except Exception:
            conditions = []
        try:
            last_eval = json.loads(r["last_eval_result"]) if r.get("last_eval_result") else None
        except Exception:
            last_eval = None
        out.append({
            "trigger_id":     r["trigger_id"],
            "parent_run_id":  r["parent_run_id"],
            "created_at":     r["created_at"].isoformat() if r["created_at"] else None,
            "expires_at":     r["expires_at"].isoformat() if r["expires_at"] else None,
            "instrument":     r["instrument"],
            "name":           r["name"],
            "side":           r["side"],
            "setup_type":     r["setup_type"],
            "confidence":     float(r["confidence"]) if r["confidence"] is not None else None,
            "conditions":     conditions,
            "trade_size":     float(r["trade_size"]) if r["trade_size"] is not None else None,
            "trade_stop_price": float(r["trade_stop_price"]) if r["trade_stop_price"] is not None else None,
            "trade_take_profit": float(r["trade_take_profit"]) if r["trade_take_profit"] is not None else None,
            "reasoning":      r["reasoning"],
            "status":         r["status"],
            "trigger_kind":   r["trigger_kind"] or "ENTRY",
            "trade_id":       r["trade_id"],
            "close_reason":   r["close_reason"],
            "last_eval_at":   r["last_eval_at"].isoformat() if r["last_eval_at"] else None,
            "last_eval_result": last_eval,
        })
    return out


# ─── Scout — watch triggers (read-only) ───────────────────────────────────────

@app.get("/scout/watch-triggers")
async def scout_watch_triggers(
    status: str = "all",
    kind: str = "all",
    limit: int = 100,
    instrument: str | None = None,
) -> list[dict]:
    """Return watch triggers — what the strategist is currently waiting for
    + a history of how prior triggers resolved (matched/expired/cancelled).

    Query params:
      status:     'active' / 'matched' / 'expired' / 'cancelled' / 'replaced' / 'all'
      kind:       'entry' / 'exit' / 'all'
      limit:      max rows (1..500, default 100)
      instrument: NATURALGAS / OIL_CRUDE / US500 / ALL (default ALL)
    """
    from .db import fetchall as _fetchall, DbUnavailable as _DbUnavailable
    limit = max(1, min(int(limit), 500))
    status = (status or "all").upper()
    kind = (kind or "all").upper()
    instrument_filter = (instrument or "").upper().strip()

    filters: list[str] = []
    params_list: list = [limit]
    if status in ("ACTIVE", "MATCHED", "EXPIRED", "CANCELLED", "REPLACED"):
        filters.append("status = ?")
        params_list.append(status)
    if kind in ("ENTRY", "EXIT"):
        filters.append("trigger_kind = ?")
        params_list.append(kind)
    if instrument_filter and instrument_filter != "ALL":
        filters.append("instrument = ?")
        params_list.append(instrument_filter)
    where = " AND ".join(filters) if filters else "1=1"
    params: tuple = tuple(params_list)

    try:
        rows = _fetchall(
            f"""
            SELECT TOP (?)
                trigger_id, parent_run_id, created_at, expires_at,
                instrument, name, side, setup_type, confidence,
                conditions_json, trade_size, trade_stop_price, trade_take_profit,
                reasoning, status, matched_at, matched_trade_id, cancelled_reason,
                last_eval_at, last_eval_result,
                trigger_kind, trade_id, close_reason
            FROM experimental_watch_triggers
            WHERE {where}
            ORDER BY created_at DESC
            """,
            params,
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    out = []
    for r in rows:
        # Parse JSON columns
        try:
            conditions = json.loads(r["conditions_json"]) if r["conditions_json"] else []
        except Exception:
            conditions = []
        try:
            last_eval = json.loads(r["last_eval_result"]) if r.get("last_eval_result") else None
        except Exception:
            last_eval = None

        out.append({
            "trigger_id":     r["trigger_id"],
            "parent_run_id":  r["parent_run_id"],
            "created_at":     r["created_at"].isoformat() if r["created_at"] else None,
            "expires_at":     r["expires_at"].isoformat() if r["expires_at"] else None,
            "instrument":     r["instrument"],
            "name":           r["name"],
            "side":           r["side"],
            "setup_type":     r["setup_type"],
            "confidence":     float(r["confidence"]) if r["confidence"] is not None else None,
            "conditions":     conditions,
            "trade_size":     float(r["trade_size"]) if r["trade_size"] is not None else None,
            "trade_stop_price": float(r["trade_stop_price"]) if r["trade_stop_price"] is not None else None,
            "trade_take_profit": float(r["trade_take_profit"]) if r["trade_take_profit"] is not None else None,
            "reasoning":      r["reasoning"],
            "status":         r["status"],
            "matched_at":     r["matched_at"].isoformat() if r["matched_at"] else None,
            "matched_trade_id": r["matched_trade_id"],
            "cancelled_reason": r["cancelled_reason"],
            "last_eval_at":   r["last_eval_at"].isoformat() if r["last_eval_at"] else None,
            "last_eval_result": last_eval,
            "trigger_kind":   r.get("trigger_kind") or "ENTRY",
            "trade_id":       r.get("trade_id"),
            "close_reason":   r.get("close_reason"),
        })
    return out


# ─── Scout — exit-strategist reviews (read-only) ──────────────────────────────

@app.get("/scout/exit-reviews")
async def scout_exit_reviews(
    limit: int = 100,
    latest_per_trade: bool = False,
    instrument: str | None = None,
    scope: str = "today",
) -> list[dict]:
    """Return exit-strategist reviews. With `latest_per_trade=true`, only the
    most recent review per distinct trade_id is returned.

    Filters (all optional):
      instrument: NATURALGAS / OIL_CRUDE / US500 / ALL (default ALL)
      scope:      'today' (default) / 'week' / 'all' — filters by the
                  underlying TRADE's created_at, so old historical reviews
                  for closed-yesterday trades don't pollute the 'today' view
    """
    from .db import fetchall as _fetchall, DbUnavailable as _DbUnavailable
    limit = max(1, min(int(limit), 500))
    instrument_filter = (instrument or "").upper().strip()
    scope = (scope or "today").lower()

    # WHERE clauses (applied to the trade row, so they work in both paths)
    filter_clauses: list[str] = []
    filter_params: list = []
    if instrument_filter and instrument_filter != "ALL":
        filter_clauses.append("t.instrument = ?")
        filter_params.append(instrument_filter)
    if scope == "today":
        filter_clauses.append("CAST(t.created_at AS DATE) = CAST(SYSUTCDATETIME() AS DATE)")
    elif scope == "week":
        filter_clauses.append("t.created_at >= DATEADD(day, -7, SYSUTCDATETIME())")
    # scope='all' adds no filter
    where_sql = ("WHERE " + " AND ".join(filter_clauses)) if filter_clauses else ""

    # Param order MUST match the order of `?` placeholders in the final SQL.
    # CTE path: WHERE-inside-CTE first, then TOP. Non-CTE path: TOP first, then WHERE.
    if latest_per_trade:
        sql = (
            f"WITH ranked AS ("
            f"  SELECT r.review_id, r.trade_id, r.reviewed_at, r.current_price, r.unrealized_pl, "
            f"         r.bars_held, r.decision, r.decision_confidence, r.reasoning, "
            f"         r.plain_english_summary, r.latency_ms, r.tools_used, r.fail_open, "
            f"         t.instrument, t.direction, "
            f"         ROW_NUMBER() OVER (PARTITION BY r.trade_id ORDER BY r.reviewed_at DESC) AS rn "
            f"  FROM experimental_exit_reviews r "
            f"  INNER JOIN experimental_trades t ON t.trade_id = r.trade_id "
            f"  {where_sql}"
            f") "
            f"SELECT TOP (?) review_id, trade_id, reviewed_at, current_price, unrealized_pl, "
            f"       bars_held, decision, decision_confidence, reasoning, "
            f"       plain_english_summary, latency_ms, tools_used, fail_open, instrument, direction "
            f"FROM ranked WHERE rn = 1 "
            f"ORDER BY reviewed_at DESC"
        )
        params: tuple = tuple(filter_params + [limit])
    else:
        sql = (
            f"SELECT TOP (?) r.review_id, r.trade_id, r.reviewed_at, r.current_price, "
            f"    r.unrealized_pl, r.bars_held, r.decision, r.decision_confidence, "
            f"    r.reasoning, r.plain_english_summary, r.latency_ms, r.tools_used, r.fail_open, "
            f"    t.instrument, t.direction "
            f"FROM experimental_exit_reviews r "
            f"INNER JOIN experimental_trades t ON t.trade_id = r.trade_id "
            f"{where_sql} "
            f"ORDER BY reviewed_at DESC"
        )
        params = tuple([limit] + filter_params)

    try:
        rows = _fetchall(sql, params)
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    out = []
    for r in rows:
        out.append({
            "review_id":          r["review_id"],
            "trade_id":           r["trade_id"],
            "instrument":         r.get("instrument"),
            "direction":          r.get("direction"),
            "reviewed_at":        r["reviewed_at"].isoformat() if r["reviewed_at"] else None,
            "current_price":      float(r["current_price"]) if r["current_price"] is not None else None,
            "unrealized_pl":      float(r["unrealized_pl"]) if r["unrealized_pl"] is not None else None,
            "bars_held":          r["bars_held"],
            "decision":           r["decision"],
            "decision_confidence": float(r["decision_confidence"]) if r["decision_confidence"] is not None else None,
            "reasoning":          r["reasoning"],
            "plain_english_summary": r["plain_english_summary"],
            "latency_ms":         r["latency_ms"],
            "tools_used":         r["tools_used"],
            "fail_open":          bool(r["fail_open"]) if r["fail_open"] is not None else False,
        })
    return out


# ─── Scout — trade KPI stats ──────────────────────────────────────────────────

@app.get("/scout/trade-stats")
async def scout_trade_stats(scope: str = "today", instrument: str | None = None) -> dict:
    """Aggregate stats over experimental trades for the Exit Reviews KPI cards.
    Scope: 'today' (default), 'week', 'all'.

    Optional `instrument` filter: NATURALGAS / OIL_CRUDE / US500 / ALL.
    Also returns a `per_instrument` breakdown so the frontend can show all-up
    KPIs plus a small per-market summary without a second API call.
    """
    from .db import fetchall as _fetchall, fetchone as _fetchone, DbUnavailable as _DbUnavailable
    scope = (scope or "today").lower()
    instrument_filter = (instrument or "").upper().strip()

    if scope == "today":
        where = "CAST(created_at AS DATE) = CAST(SYSUTCDATETIME() AS DATE)"
    elif scope == "week":
        where = "created_at >= DATEADD(day, -7, SYSUTCDATETIME())"
    else:
        where = "1=1"

    params_list: list = []
    if instrument_filter and instrument_filter != "ALL":
        where += " AND instrument = ?"
        params_list.append(instrument_filter)
    params: tuple = tuple(params_list)

    # Aggregate (filtered). REJECTED excluded from total_trades — those orders
    # never opened a real position. Tracked separately as rejected_count.
    base_select = """
        SELECT
            SUM(CASE WHEN status != 'REJECTED' THEN 1 ELSE 0 END) AS total_trades,
            SUM(CASE WHEN status='OPEN'     THEN 1 ELSE 0 END) AS open_count,
            SUM(CASE WHEN status='CLOSED'   THEN 1 ELSE 0 END) AS closed_count,
            SUM(CASE WHEN status='REJECTED' THEN 1 ELSE 0 END) AS rejected_count,
            SUM(CASE WHEN status='CLOSED' AND profit_loss > 0 THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN status='CLOSED' AND profit_loss < 0 THEN 1 ELSE 0 END) AS losses,
            SUM(CASE WHEN status='CLOSED' THEN profit_loss ELSE 0 END) AS realized_pl,
            AVG(CASE WHEN status='CLOSED' THEN profit_loss END) AS avg_pl,
            MAX(CASE WHEN status='CLOSED' THEN profit_loss END) AS best_pl,
            MIN(CASE WHEN status='CLOSED' THEN profit_loss END) AS worst_pl
    """
    try:
        row = _fetchone(
            f"{base_select} FROM experimental_trades WHERE {where}",
            params,
        ) or {}
        # Per-instrument breakdown ignores the instrument filter — always
        # returns all 3 so the frontend can render the side panel.
        if scope == "today":
            br_where = "CAST(created_at AS DATE) = CAST(SYSUTCDATETIME() AS DATE)"
        elif scope == "week":
            br_where = "created_at >= DATEADD(day, -7, SYSUTCDATETIME())"
        else:
            br_where = "1=1"
        per_rows = _fetchall(
            f"{base_select}, instrument FROM experimental_trades "
            f"WHERE {br_where} GROUP BY instrument",
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    def _shape(r: dict) -> dict:
        closed = int(r.get("closed_count") or 0)
        wins = int(r.get("wins") or 0)
        losses = int(r.get("losses") or 0)
        win_rate = (wins / closed * 100.0) if closed > 0 else None
        return {
            "total_trades":   int(r.get("total_trades") or 0),
            "open_count":     int(r.get("open_count") or 0),
            "closed_count":   closed,
            "rejected_count": int(r.get("rejected_count") or 0),
            "wins":           wins,
            "losses":         losses,
            "win_rate_pct":   round(win_rate, 1) if win_rate is not None else None,
            "realized_pl":    float(r["realized_pl"]) if r.get("realized_pl") is not None else 0.0,
            "avg_pl":         float(r["avg_pl"])     if r.get("avg_pl")     is not None else None,
            "best_pl":        float(r["best_pl"])    if r.get("best_pl")    is not None else None,
            "worst_pl":       float(r["worst_pl"])   if r.get("worst_pl")   is not None else None,
        }

    aggregate = _shape(row)
    per_instrument = {p["instrument"]: _shape(p) for p in per_rows if p.get("instrument")}

    return {
        "scope":          scope,
        "instrument":     instrument_filter or "ALL",
        **aggregate,
        "per_instrument": per_instrument,
    }


# ─── Scout — directional bias (human-in-the-loop) ─────────────────────────────

@app.get("/scout/bias")
async def scout_get_bias() -> dict:
    """Current directional bias for each of the 3 experimental instruments.
    Returns one entry per instrument: {direction, set_at, expires_at, hours_ago, set_by, notes}.
    If no active bias for an instrument, that key has direction='NONE'."""
    from .agents.experimental.bias import get_all_current_biases
    from .agents.experimental.config import INSTRUMENTS as _INSTRUMENTS
    from datetime import datetime as _dt, timezone as _tz
    biases = get_all_current_biases()
    out: dict[str, dict] = {}
    now = _dt.now(_tz.utc)
    for inst in _INSTRUMENTS:
        b = biases.get(inst)
        if not b:
            out[inst] = {"direction": "NONE", "set_at": None, "expires_at": None,
                         "hours_ago": None, "set_by": None, "notes": None}
            continue
        set_at = b.get("set_at")
        if isinstance(set_at, _dt) and set_at.tzinfo is None:
            set_at = set_at.replace(tzinfo=_tz.utc)
        expires_at = b.get("expires_at")
        if isinstance(expires_at, _dt) and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=_tz.utc)
        hours_ago = (now - set_at).total_seconds() / 3600.0 if isinstance(set_at, _dt) else None
        out[inst] = {
            "direction":  b["direction"],
            "set_at":     set_at.isoformat() if isinstance(set_at, _dt) else None,
            "expires_at": expires_at.isoformat() if isinstance(expires_at, _dt) else None,
            "hours_ago":  round(hours_ago, 2) if hours_ago is not None else None,
            "set_by":     b.get("set_by"),
            "notes":      b.get("notes"),
        }
    return out


class BiasSetRequest(BaseModel):
    """POST /scout/bias body. `instrument` must match one of the 3 active
    instruments; `direction` is BUY / SELL / NONE."""
    instrument: str
    direction: str
    set_by: str | None = None
    notes: str | None = None
    validity_hours: int = 24


@app.post("/scout/bias")
async def scout_set_bias(req: BiasSetRequest) -> dict:
    """Set the daily directional bias for an instrument. Inserts a new history
    row (never updates). When the direction differs from the previous bias,
    also cancels any in-flight ACTIVE ENTRY triggers in the old direction so
    the watcher doesn't fire a stale trigger after the human flipped.

    Returns the inserted row plus the count of triggers cancelled."""
    from .agents.experimental.bias import (
        cancel_stale_entry_triggers, get_current_bias, set_bias,
    )
    from .agents.experimental.config import INSTRUMENTS as _INSTRUMENTS

    inst = (req.instrument or "").upper().strip()
    if inst not in _INSTRUMENTS:
        raise HTTPException(
            status_code=400,
            detail=f"unknown instrument {inst!r}; must be one of {sorted(_INSTRUMENTS)}",
        )

    direction = (req.direction or "").upper().strip()
    if direction not in ("BUY", "SELL", "NONE"):
        raise HTTPException(
            status_code=400,
            detail=f"direction must be BUY, SELL, or NONE; got {direction!r}",
        )

    prior = get_current_bias(inst)
    prior_dir = (prior or {}).get("direction") or "NONE"

    try:
        new_row = set_bias(
            instrument=inst, direction=direction,
            set_by=req.set_by, notes=req.notes,
            validity_hours=req.validity_hours,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        log.exception("set_bias failed")
        raise HTTPException(status_code=500, detail=f"set_bias failed: {e}") from e

    cancelled = 0
    if prior_dir != direction:
        cancelled = cancel_stale_entry_triggers(inst, direction)
        log.info("bias flipped %s -> %s for %s; cancelled %d stale ENTRY trigger(s)",
                 prior_dir, direction, inst, cancelled)

    return {
        "bias": new_row,
        "prior_direction": prior_dir,
        "cancelled_stale_triggers": cancelled,
    }


# ─── Scout — open positions + manual close (user-managed mode) ───────────────

@app.get("/scout/open-trades")
async def scout_open_trades() -> list[dict]:
    """All currently OPEN experimental trades with broker-side context.
    Used by the LLM page's Open Positions panel — the user reads this to
    decide whether to manually close (POST /scout/trades/{id}/close)."""
    from .db import fetchall as _fetchall, DbUnavailable as _DbUnavailable
    from .agents.experimental import broker as _broker
    try:
        rows = _fetchall(
            "SELECT trade_id, instrument, direction, entry_price, size, stop_price, "
            "  take_profit, take_profit_2, entry_setup_type, entry_confidence, "
            "  entry_capital_deal_id, created_at "
            "FROM experimental_trades WHERE status = 'OPEN' "
            "ORDER BY created_at DESC",
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    out: list[dict] = []
    for r in rows:
        deal_id = r.get("entry_capital_deal_id")
        cur_px: float | None = None
        upl: float | None = None
        broker_status: str = "unknown"
        try:
            pos, broker_status = _broker.fetch_position_state(
                deal_id, r["instrument"], r["trade_id"],
            )
            if pos:
                details = (pos or {}).get("position", {}) or {}
                cur_px = float(details.get("level")) if details.get("level") is not None else None
                if details.get("upl") is not None:
                    upl = float(details["upl"])
        except Exception as e:
            log.warning("broker fetch failed for %s: %s", r["trade_id"], e)
        created_at = r["created_at"]
        from datetime import datetime as _dt, timezone as _tz
        if isinstance(created_at, _dt) and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=_tz.utc)
        hours_held = ((_dt.now(_tz.utc) - created_at).total_seconds() / 3600.0
                      if isinstance(created_at, _dt) else None)
        out.append({
            "trade_id":          r["trade_id"],
            "instrument":        r["instrument"],
            "direction":         r["direction"],
            "size":              float(r["size"]) if r["size"] is not None else None,
            "entry_price":       float(r["entry_price"]),
            "stop_price":        float(r["stop_price"]) if r["stop_price"] is not None else None,
            "take_profit":       float(r["take_profit"]) if r["take_profit"] is not None else None,
            "take_profit_2":     float(r["take_profit_2"]) if r["take_profit_2"] is not None else None,
            "entry_setup_type":  r.get("entry_setup_type"),
            "entry_confidence":  float(r["entry_confidence"]) if r.get("entry_confidence") is not None else None,
            "created_at":        created_at.isoformat() if isinstance(created_at, _dt) else None,
            "hours_held":        round(hours_held, 2) if hours_held is not None else None,
            "current_price":     cur_px,
            "unrealized_pl":     upl,
            "broker_status":     broker_status,
            "deal_id":           deal_id,
        })
    return out


@app.post("/scout/trades/{trade_id}/close")
async def scout_close_trade(trade_id: str, reason: str | None = None) -> dict:
    """Manual close: hits Capital.com to close the position, then marks the
    DB row CLOSED with reason 'manual_close_user' + optional user note.
    Returns the realized P/L from the broker if available."""
    from .db import fetchone as _fetchone, DbUnavailable as _DbUnavailable
    from .agents.experimental import broker as _broker
    from .agents.experimental.persistence import mark_trade_closed
    from .agents.experimental.triggers import cancel_exit_triggers_for_closed_trade
    from datetime import datetime as _dt, timezone as _tz

    try:
        row = _fetchone(
            "SELECT trade_id, instrument, direction, entry_price, stop_price, "
            "  entry_capital_deal_id, created_at, status "
            "FROM experimental_trades WHERE trade_id = ?",
            (trade_id,),
        )
    except _DbUnavailable as e:
        raise HTTPException(status_code=503, detail=f"db_unavailable: {e}") from e

    if not row:
        raise HTTPException(status_code=404, detail=f"trade {trade_id} not found")
    if row["status"] != "OPEN":
        raise HTTPException(
            status_code=409,
            detail=f"trade is {row['status']}, not OPEN — nothing to close",
        )

    deal_id = row["entry_capital_deal_id"]
    if not deal_id:
        raise HTTPException(status_code=500, detail="trade has no broker deal_id")

    # 1. Close at broker
    try:
        close_result = _broker.close(deal_id, dry_run=False)
    except Exception as e:
        log.exception("broker close failed for %s", trade_id)
        raise HTTPException(status_code=502, detail=f"broker close failed: {e}") from e

    if close_result.get("status") not in ("closed", "dry_run"):
        raise HTTPException(
            status_code=502,
            detail=f"broker close non-success: {close_result}",
        )

    # 2. Try to get realized P/L from transaction history (may take a moment to settle)
    created_at = row["created_at"]
    if isinstance(created_at, _dt) and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=_tz.utc)
    realized_pnl: float | None = None
    tx_ref: str | None = None
    try:
        realized_pnl, tx_ref = _broker.query_realized_pnl(deal_id, created_at)
    except Exception as e:
        log.warning("query_realized_pnl failed (will mark closed without P/L): %s", e)

    note = (reason or "User-initiated close via LLM page UI.")[:500]
    reasoning = (
        f"Manual close by user. "
        f"{('Realized P/L from Capital.com tx ' + str(tx_ref) + ': ' + str(realized_pnl) + '.') if realized_pnl is not None else 'Realized P/L not yet available from transaction history.'} "
        f"Note: {note}"
    )

    # Exit price: prefer to use current broker mid if we can — but `close`
    # returned dealReference, not fill price. Conservative: use entry_price
    # as placeholder; realized_pnl is the source of truth on P/L anyway.
    exit_price = float(row["entry_price"])  # placeholder
    mark_trade_closed(
        trade_id, exit_price,
        exit_reason="manual_close_user",
        reasoning=reasoning,
        profit_loss=realized_pnl,
    )

    # Clean up any stale exit triggers (there shouldn't be any in user-managed
    # mode, but be defensive)
    cancel_exit_triggers_for_closed_trade(trade_id, "manual_close_user")

    return {
        "trade_id": trade_id,
        "broker_status": close_result.get("status"),
        "broker_response": close_result.get("broker_response"),
        "realized_pnl_mxn": realized_pnl,
        "tx_ref": tx_ref,
        "reason": note,
    }


# ─── Experimental NG scout — manual invocation ────────────────────────────────

@app.post("/experimental-ng/run")
async def experimental_ng_run_now() -> dict:
    """On-demand run of the experimental scout's discovery agent. READ-ONLY:
    returns the verdict but does NOT place a trade. The scheduled timer is the
    only path that actually places trades — this endpoint is purely for the
    user to ask "what do you see right now?" from the frontend.
    """
    from .agents.experimental_ng_entry import run_discovery_for_api
    try:
        result = await run_discovery_for_api()
        return result
    except Exception as e:
        log.exception("experimental NG manual run failed")
        raise HTTPException(status_code=500, detail=f"scout_run_failed: {e}") from e


@app.exception_handler(Exception)
async def _unhandled(_request, exc: Exception):  # pragma: no cover
    log.exception("unhandled")
    return JSONResponse(status_code=500, content={"detail": str(exc)})
