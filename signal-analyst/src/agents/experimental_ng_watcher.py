"""Experimental NG watcher.

Long-running daemon that ticks every 60 seconds. Polls
experimental_ng_watch_triggers for ACTIVE triggers, fetches the latest M1
candles from Capital.com directly, evaluates each trigger's conditions, and
places a trade when ALL conditions of a trigger evaluate true.

This is the *execution* half of the split-brain scout architecture:
  - experimental_ng_entry: the *strategist* (LLM agent). Runs every 15 min,
    reads structure, emits triggers describing what conditions to watch for.
    Does NOT auto-trade.
  - experimental_ng_watcher (this file): the *executor*. Cheap deterministic
    Python, ticks every 60s, fires the trade the moment conditions match.

A SINGLE CapitalComClient is held across ticks (lazy auth, re-auth on 401).
That cuts authentication calls from ~900/day (auth-per-tick) to ~50/day
(one per session refresh) and stays well under the 1-req/sec /session limit.

Pre-flight on every tick (same chain as the scout — guard at execution time
because conditions may have changed since the trigger was written):
  - Kill switch via EXPERIMENTAL_NG_ENABLED
  - Trading window (no entries outside hours)
  - No existing open position
  - Daily loss cap

On a match: place the trade, mark the trigger MATCHED, cancel all sibling
triggers for the same parent_run_id (one fire per scout run).

Run as: python -m src.agents.experimental_ng_watcher
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..db import DbUnavailable, execute, fetchall, fetchone
from ..services.capital_com_client import CapitalComClient, CapitalComError
from .watcher_primitives import evaluate_trigger
from .experimental_ng_entry import (
    INSTRUMENT,
    SIZE,
    STOP_PCT,
    TRADING_WINDOW_START_UTC,
    TRADING_WINDOW_END_UTC,
    MAX_LOSING_TRADES_PER_DAY,
    guard_kill_switch,
    guard_no_open_position,
    guard_daily_loss_cap,
    place_via_broker,
    persist_trade,
)
from .experimental_ng_exit import (
    MAX_HOLD_HOURS,
    get_open_trade,
    close_via_broker,
    mark_trade_closed,
    persist_exit_review,
)


log = logging.getLogger("experimental_ng_watcher")

# How long to sleep between ticks. The deterministic eval inside a tick is
# cheap (one Capital.com REST call + a few DB queries + condition evaluation),
# so 60s gives us watcher-grade fidelity without hammering anything.
TICK_INTERVAL_SECONDS = 60

# ─── Extremes guard (entry-only) ─────────────────────────────────────────────
# Don't enter at the 20-bar M15 extreme on the wrong side: it's where false
# breakouts and liquidity sweeps concentrate. The "sell the bottom" trade on
# 2026-06-02 is the canonical example — breakdown trigger fired at $3.13,
# market reversed to $3.22 within hours. This guard would have blocked it.
#
# Rule:
#   For a SELL trigger: must be > 0.5 × ATR(14) ABOVE the 20-bar M15 low
#   For a BUY trigger:  must be > 0.5 × ATR(14) BELOW the 20-bar M15 high
# If we're closer than that, the trigger is blocked; we wait for either a
# meaningful bounce (giving us room for the SELL to go) or a meaningful
# pullback (giving us room for the BUY to go).
EXTREMES_LOOKBACK_BARS = 20
EXTREMES_ATR_BUFFER = 0.5


# ─── Capital.com singleton ───────────────────────────────────────────────────
# Held across ticks so we don't re-authenticate every minute. The client itself
# re-auths lazily (in _request_with_retry on 401), so as long as the session
# stays valid we just keep reusing the same CST + X-SECURITY-TOKEN.

_cap_client: CapitalComClient | None = None


def get_capital_client() -> CapitalComClient:
    """Return the process-wide CapitalComClient, creating it on first use.
    Subsequent calls reuse the same client + session tokens. The client's
    internal _request_with_retry handles 401 → re-auth transparently, so
    callers don't need to worry about expired sessions."""
    global _cap_client
    if _cap_client is None:
        log.info("creating new Capital.com client (singleton)")
        _cap_client = CapitalComClient()
    return _cap_client


def reset_capital_client() -> None:
    """Tear down the singleton client (e.g., on hard error or shutdown).
    The next call to get_capital_client() will create a fresh one."""
    global _cap_client
    if _cap_client is not None:
        try:
            _cap_client.close()
        except Exception:
            pass
        _cap_client = None


# ─── Immediate strategist fires ─────────────────────────────────────────────
# After a position opens (entry trigger match), we want EXIT triggers to exist
# within ~5 min — not the 0–15 min gap until the next scheduled exit-strategist
# fire. Symmetrically, after a position closes, we want a fresh ENTRY read
# instead of waiting up to 15 min for the next scheduled entry fire.
#
# Approach: spawn the agent as a detached child process. Doesn't need sudo
# (we're not invoking systemd), inherits the daemon's env (including
# ANTHROPIC_API_KEY, EXPERIMENTAL_NG_ENABLED, EXPERIMENTAL_NG_DRY_RUN). The
# child's stdout/stderr go to DEVNULL — DB persistence (scheduled_runs,
# watch_triggers, exit_reviews) gives us full audit.

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def fire_strategist_now(module: str) -> None:
    """Spawn the entry or exit strategist immediately as a detached child.
    `module` is 'src.agents.experimental_ng_entry' or
    'src.agents.experimental_ng_exit'. Fire-and-forget — any failure to spawn
    is logged but doesn't break the caller (the scheduled timer will pick up
    the slack on the next 15-min mark)."""
    try:
        subprocess.Popen(
            [sys.executable, "-m", module],
            cwd=str(_PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.info("spawned strategist: %s", module)
    except Exception as e:
        log.warning("could not spawn strategist %s: %s — scheduled timer will catch up", module, e)


# ─── Pre-flight (re-uses scout's guards, but the trading-window check is
# slightly different — we allow firing up until window-end since the trigger
# itself carries its own expires_at) ─────────────────────────────────────────

def guard_trading_window_for_watcher(now: datetime) -> tuple[bool, str]:
    """Allow execution within trading window. Triggers that survive past
    window-end will get marked EXPIRED in the same tick's cleanup pass."""
    if now.weekday() >= 5:
        return False, f"weekend ({now.strftime('%A')})"
    t = now.time()
    if not (TRADING_WINDOW_START_UTC <= t < TRADING_WINDOW_END_UTC):
        return False, (f"outside window "
                       f"{TRADING_WINDOW_START_UTC.strftime('%H:%M')}-"
                       f"{TRADING_WINDOW_END_UTC.strftime('%H:%M')} UTC")
    return True, ""


# ─── Trigger lifecycle ───────────────────────────────────────────────────────

def expire_stale_triggers(now: datetime) -> int:
    """Mark any ACTIVE trigger whose expires_at < now as EXPIRED. Returns count."""
    try:
        return execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'EXPIRED' "
            "WHERE status = 'ACTIVE' AND expires_at < ?",
            (now,),
        )
    except Exception as e:
        log.warning("expire_stale_triggers failed: %s", e)
        return 0


def load_active_triggers(
    instrument: str,
    kind: str = "ENTRY",
    trade_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return ACTIVE, non-expired triggers for the instrument matching `kind`
    ('ENTRY' or 'EXIT'). For EXIT, also filters by trade_id so we only see
    triggers tied to the currently-open trade. Ordered by created_at (oldest
    first) so the oldest-still-pending trigger is evaluated first."""
    if kind == "EXIT" and trade_id:
        rows = fetchall(
            "SELECT trigger_id, parent_run_id, expires_at, name, side, setup_type, "
            "       confidence, conditions_json, trade_size, trade_stop_price, "
            "       trade_take_profit, reasoning, trigger_kind, trade_id, close_reason "
            "FROM experimental_ng_watch_triggers "
            "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'EXIT' "
            "  AND trade_id = ? AND expires_at > SYSUTCDATETIME() "
            "ORDER BY created_at ASC",
            (instrument, trade_id),
        )
    else:
        rows = fetchall(
            "SELECT trigger_id, parent_run_id, expires_at, name, side, setup_type, "
            "       confidence, conditions_json, trade_size, trade_stop_price, "
            "       trade_take_profit, reasoning, trigger_kind, trade_id, close_reason "
            "FROM experimental_ng_watch_triggers "
            "WHERE status = 'ACTIVE' AND instrument = ? AND trigger_kind = 'ENTRY' "
            "  AND expires_at > SYSUTCDATETIME() "
            "ORDER BY confidence DESC, created_at ASC",
            (instrument,),
        )
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            conds = json.loads(r["conditions_json"]) if r["conditions_json"] else []
        except Exception as e:
            log.warning("trigger %s has malformed conditions_json: %s", r["trigger_id"], e)
            conds = []
        out.append({**r, "conditions": conds})
    return out


def record_eval(trigger_id: str, results: list[dict[str, Any]]) -> None:
    """Persist the per-condition eval debug to the trigger row for auditability."""
    try:
        execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET last_eval_at = SYSUTCDATETIME(), last_eval_result = ? "
            "WHERE trigger_id = ?",
            (json.dumps(results)[:3500], trigger_id),
        )
    except Exception as e:
        log.warning("record_eval failed for %s: %s", trigger_id, e)


def mark_matched(trigger_id: str, matched_trade_id: str) -> None:
    try:
        execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'MATCHED', matched_at = SYSUTCDATETIME(), matched_trade_id = ? "
            "WHERE trigger_id = ?",
            (matched_trade_id, trigger_id),
        )
    except Exception as e:
        log.warning("mark_matched failed for %s: %s", trigger_id, e)


def cancel_siblings(parent_run_id: str, except_trigger_id: str, reason: str) -> int:
    """When one trigger fires, cancel all other ACTIVE triggers from the same
    scout fire (we only want ONE entry per fire). Returns count cancelled."""
    try:
        return execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'CANCELLED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND parent_run_id = ? AND trigger_id <> ?",
            (reason[:500], parent_run_id, except_trigger_id),
        )
    except Exception as e:
        log.warning("cancel_siblings failed: %s", e)
        return 0


# ─── Market data fetch ───────────────────────────────────────────────────────

def fetch_m1_from_capital(epic: str, n_bars: int = 15) -> tuple[list[dict[str, Any]], float | None]:
    """Fetch the latest n_bars M1 candles directly from Capital.com using the
    singleton client. Returns (bars_chronological, latest_price). On error
    returns ([], None) and the caller skips this tick. On hard auth/network
    failure, resets the client so the NEXT tick gets a fresh session."""
    try:
        cap = get_capital_client()
        bars = cap.get_prices(epic=epic, resolution="MINUTE", max_bars=n_bars)
    except CapitalComError as e:
        log.warning("capital.com M1 fetch failed for %s: %s — resetting client", epic, e)
        reset_capital_client()
        return [], None
    except Exception as e:
        log.warning("capital.com M1 fetch crashed for %s: %s — resetting client", epic, e)
        reset_capital_client()
        return [], None

    # Capital.com returns oldest → newest, but be defensive.
    bars = [b for b in bars if b.get("close") is not None]
    if not bars:
        return [], None

    # Ensure chronological order (oldest first)
    bars.sort(key=lambda b: b.get("snapshot_time_utc") or b.get("snapshot_time") or "")

    latest = bars[-1]
    return bars, float(latest["close"])


# ─── Trade placement (re-uses scout's broker integration) ────────────────────

def place_from_trigger(trig: dict[str, Any], latest_price: float) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    """Place the trade using the trigger's parameters at the live mid price.
    Returns (placement, confirmation, trade_id). Size uses module constant
    SIZE for v1 — per-trigger sizing can come later.

    Passes the agent's structural stop (trade_stop_price) through to
    place_via_broker, which clamps to [1%, 5%] of entry and falls back to
    the 3% default if missing or out of bounds.
    """
    proposal = {
        "direction":   trig["side"].upper(),
        "entry_price": latest_price,
        "setup_type":  trig.get("setup_type") or "UNKNOWN",
        "confidence":  float(trig.get("confidence") or 0.0),
        "reasoning":   (trig.get("reasoning") or "")[:4000],
        # Agent-recommended structural stop (optional). place_via_broker
        # validates side + clamps distance + falls back if out of bounds.
        "stop_price_override": trig.get("trade_stop_price"),
        # Agent-recommended take-profit (optional, no max bound — the
        # structural target IS the target). place_via_broker validates side
        # + min distance + omits TP if invalid (trade runs without a TP).
        "take_profit_override":   trig.get("trade_take_profit"),
        # Agent-recommended TP2 (optional). Stored on the trade row; watcher
        # uses it to extend mechanically at 80% of TP1.
        "take_profit_2_override": trig.get("trade_take_profit_2"),
    }

    dry_run = os.environ.get("EXPERIMENTAL_NG_DRY_RUN", "0") == "1"
    placement, confirmation = place_via_broker(proposal, dry_run=dry_run)

    trade_id = f"exp_ng_{uuid4().hex[:16]}"
    status = placement.get("status")
    if status in ("placed", "dry_run"):
        persist_trade(trade_id, proposal, placement, confirmation, latency_ms=0, tools_used=0)
    elif status == "rejected":
        # Broker rejected the order (typically concurrent-position limit, margin,
        # or market closed). Don't persist a phantom trade row — that just confuses
        # the watcher into reporting fake closes. The matched trigger gets MATCHED
        # below (we still consumed the signal), so it doesn't fire again next tick.
        log.warning("broker rejected trigger %s — no trade row persisted (reason: %s)",
                    placement.get("broker_response", {}).get("dealReference"),
                    placement.get("reject_reason"))

    return placement, confirmation, trade_id


# ─── Main tick ───────────────────────────────────────────────────────────────

def tick_entry_path(now: datetime) -> int:
    """Watcher entry path: no open position → evaluate ENTRY triggers,
    place trade on first match.
    """
    triggers = load_active_triggers(INSTRUMENT, kind="ENTRY")
    if not triggers:
        log.info("no active entry triggers — idle tick")
        return 0
    log.info("evaluating %d active entry trigger(s)", len(triggers))

    # Daily-loss-cap check still gates entries.
    ok, detail = guard_daily_loss_cap(now)
    if not ok:
        log.info("pre-flight daily_loss_cap: SKIP (%s)", detail)
        return 0

    m1_bars, latest_price = fetch_m1_from_capital(INSTRUMENT, n_bars=15)
    if not m1_bars or latest_price is None:
        log.warning("no M1 data — skipping trigger evaluation this tick")
        return 0
    log.info("M1 fetched: %d bars, latest close=%.4f at %s",
             len(m1_bars), latest_price, m1_bars[-1].get("snapshot_time"))

    # Pull M15 once per tick for the extremes guard. If we can't get it
    # (DB hiccup, not enough history), the guard fails open and triggers
    # evaluate normally — DB-side issues shouldn't block trading.
    m15_data = fetch_m15_for_extremes(INSTRUMENT)
    if m15_data is None:
        log.info("extremes guard: no M15 ATR data — guard disabled this tick")

    for trig in triggers:
        fires, results = evaluate_trigger(
            trig["conditions"], m1_bars=m1_bars, latest_price=latest_price,
        )
        record_eval(trig["trigger_id"], results)
        result_str = " AND ".join(f"{r['type']}={'✓' if r['ok'] else '✗'}" for r in results)
        log.info("entry trigger %s (%s %s conf=%s): %s — fires=%s",
                 trig["trigger_id"], trig["side"], trig.get("setup_type"),
                 trig.get("confidence"), result_str, fires)

        if not fires:
            continue

        # Extremes guard: even if conditions match, refuse to enter at the
        # wrong end of the 20-bar M15 range. Stops us from selling the bottom
        # of a sweep or buying the top of a spike — the classic false-break
        # trap that took the 2026-06-02 13:05 SELL into a –3% stop.
        if m15_data is not None:
            m15_bars, atr_m15 = m15_data
            blocked, guard_debug = is_at_extreme(trig["side"], latest_price, m15_bars, atr_m15)
            if blocked:
                log.warning("trigger %s conditions MATCH but BLOCKED by extremes guard: %s — leaving trigger ACTIVE for later",
                            trig["trigger_id"], guard_debug)
                continue  # don't place; try the next trigger
            else:
                log.info("extremes guard cleared: %s", guard_debug)

        log.warning("🚨 ENTRY MATCH: %s (%s) — placing %s at %.4f",
                    trig["name"], trig["trigger_id"], trig["side"], latest_price)
        try:
            placement, _confirmation, trade_id = place_from_trigger(trig, latest_price)
        except Exception as e:
            log.exception("trade placement failed for trigger %s: %s", trig["trigger_id"], e)
            return 1

        if placement.get("status") in ("placed", "dry_run"):
            mark_matched(trig["trigger_id"], trade_id)
            cancelled = cancel_siblings(
                trig["parent_run_id"], trig["trigger_id"],
                f"sibling {trig['trigger_id']} matched first",
            )
            log.warning("entry placed: trade_id=%s, status=%s, cancelled %d sibling trigger(s)",
                        trade_id, placement.get("status"), cancelled)
            # Immediately fire the exit strategist so EXIT triggers exist
            # within ~5 min instead of waiting up to 15 min for the next
            # scheduled fire. Closes the entry→first-exit-fire blind spot.
            fire_strategist_now("src.agents.experimental_ng_strategist")
        elif placement.get("status") == "rejected":
            # Broker rejected — mark the trigger CANCELLED (not MATCHED) so it
            # doesn't fire again next tick and rack up more rejections. The
            # strategist's next fire will write fresh triggers if appropriate.
            try:
                execute(
                    "UPDATE experimental_ng_watch_triggers "
                    "SET status='CANCELLED', cancelled_reason=? "
                    "WHERE trigger_id=?",
                    (f"broker rejected ({placement.get('reject_reason')})"[:500], trig["trigger_id"]),
                )
            except Exception as e:
                log.warning("could not mark trigger CANCELLED after rejection: %s", e)
            log.warning("trigger %s CANCELLED after broker rejection — won't fire again", trig["trigger_id"])
        else:
            log.error("entry placement returned non-success status: %s — trigger left ACTIVE",
                      placement.get("status"))
        return 0

    log.info("no entry triggers matched this tick")
    return 0


def fetch_m15_for_extremes(instrument: str) -> tuple[list[dict[str, Any]], float] | None:
    """Pull the last 21 M15 bars from DB and compute Wilder's ATR(14) for the
    extremes guard. Returns (bars_chronological, atr_14) or None if we don't
    have enough data (in which case the guard fails open — won't block trades
    just because the lookback is short)."""
    try:
        n = EXTREMES_LOOKBACK_BARS + 1  # +1 because ATR needs prev-close
        rows = fetchall(
            "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price "
            "FROM historical_candles "
            "WHERE epic = ? AND resolution = 'MINUTE_15' "
            "ORDER BY timestamp DESC",
            (n, instrument),
        )
    except Exception as e:
        log.warning("M15 fetch for extremes guard failed: %s — guard will fail open", e)
        return None

    if not rows or len(rows) < 15:
        return None
    rows.reverse()  # chronological
    bars = [{
        "open":  float(r["open_price"]),
        "high":  float(r["high_price"]),
        "low":   float(r["low_price"]),
        "close": float(r["close_price"]),
    } for r in rows]

    # Wilder's ATR over the last 14 True Ranges
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = bars[i]["high"]; lo = bars[i]["low"]; pc = bars[i - 1]["close"]
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    if len(trs) < 14:
        return None
    atr = sum(trs[-14:]) / 14.0
    if atr <= 0:
        return None

    return bars, atr


def is_at_extreme(
    side: str,
    latest_price: float,
    m15_bars: list[dict[str, Any]],
    atr: float,
) -> tuple[bool, str]:
    """For a SELL trigger: return True (block) if price is within 0.5×ATR of
    the 20-bar M15 LOW. For a BUY trigger: return True (block) if price is
    within 0.5×ATR of the 20-bar M15 HIGH. Second tuple value is a debug
    string for journal / audit."""
    if len(m15_bars) < EXTREMES_LOOKBACK_BARS:
        return False, f"not enough bars ({len(m15_bars)} < {EXTREMES_LOOKBACK_BARS}) — fail open"
    recent = m15_bars[-EXTREMES_LOOKBACK_BARS:]
    threshold = EXTREMES_ATR_BUFFER * atr
    side = side.upper()

    if side == "SELL":
        low_20 = min(b["low"] for b in recent)
        distance = latest_price - low_20
        blocked = distance <= threshold
        return blocked, (
            f"SELL at extreme: price {latest_price:.4f} only {distance:.4f} above "
            f"20-bar low {low_20:.4f} (need >{threshold:.4f} = {EXTREMES_ATR_BUFFER}×ATR {atr:.4f})"
            if blocked else
            f"SELL clear: {distance:.4f} above 20-bar low {low_20:.4f}, "
            f">{threshold:.4f} required"
        )

    # BUY
    high_20 = max(b["high"] for b in recent)
    distance = high_20 - latest_price
    blocked = distance <= threshold
    return blocked, (
        f"BUY at extreme: price {latest_price:.4f} only {distance:.4f} below "
        f"20-bar high {high_20:.4f} (need >{threshold:.4f} = {EXTREMES_ATR_BUFFER}×ATR {atr:.4f})"
        if blocked else
        f"BUY clear: {distance:.4f} below 20-bar high {high_20:.4f}, "
        f">{threshold:.4f} required"
    )


def query_realized_pnl(deal_id: str, opened_at: datetime) -> tuple[float | None, str | None]:
    """When the watcher detects a position is gone from the broker, query
    Capital.com's TRADE transaction history to find the actual realized P/L
    instead of writing the stop level as a placeholder exit price.

    Returns (pnl, transaction_ref) — either may be None if the transaction
    can't be found (in which case the caller falls back to old behavior).
    The Capital.com `size` field on a TRADE transaction is the realized
    P/L in account currency.
    """
    if not deal_id:
        return None, None
    try:
        cap = get_capital_client()
        # Pull a wide window since the broker may have closed it at any
        # point. The `to` parameter caps at "now" by default; `from` we
        # set to a couple of minutes before the trade opened to be safe.
        from_iso = (opened_at - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
        txs = cap.get_trade_transactions(from_iso=from_iso)
    except Exception as e:
        log.warning("could not fetch trade transactions: %s", e)
        return None, None
    for t in txs:
        if t.get("dealId") == deal_id and t.get("transactionType") == "TRADE":
            size = t.get("size")
            try:
                pnl = float(size) if size is not None else None
            except (TypeError, ValueError):
                pnl = None
            return pnl, t.get("reference")
    return None, None


def fetch_broker_position_state(
    deal_id: str | None,
    trade_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Fetch Capital.com position state for an open trade. Returns
    (position_dict_or_None, status) where status is one of:
      'found'             — position exists at broker (use the dict)
      'found_via_fallback'— GET /positions/{deal_id} 404'd but list_positions
                            matched our stored ID against workingOrderId.
                            The 'real' position dealId is in position['position']['dealId'];
                            caller should update the DB row.
      'not_at_broker'     — broker confirmed via 404 + no matching workingOrderId.
                            Position is genuinely gone.
      'unknown'           — transient API error. Caller must NOT mark closed.

    The fallback handles a real bug: Capital.com's POST /positions returns
    a `dealReference` (order ID); the executed position has a different
    `dealId`. If we stored the dealReference by mistake, GET /positions/{id}
    will 404 even though the position is live. list_positions exposes the
    workingOrderId of each open position, which equals our stored ID — so
    we can find the position that way and recover.
    """
    if not deal_id:
        return None, "unknown"

    try:
        cap = get_capital_client()
    except Exception as e:
        log.warning("could not get Capital.com client: %s", e)
        reset_capital_client()
        return None, "unknown"

    # 1) Primary lookup: GET /positions/{deal_id}
    try:
        pos = cap.get_position(deal_id)
        if pos is not None:
            return pos, "found"
        # 404 — fall through to list-based fallback
    except CapitalComError as e:
        log.warning("get_position(%s) error: %s — resetting client", deal_id, e)
        reset_capital_client()
        return None, "unknown"
    except Exception as e:
        log.warning("get_position(%s) crashed: %s — resetting client", deal_id, e)
        reset_capital_client()
        return None, "unknown"

    # 2) Fallback: maybe we stored the order's dealReference instead of the
    # position's dealId. list_positions exposes workingOrderId; check if our
    # stored deal_id matches any open position's workingOrderId.
    try:
        all_positions = cap.list_positions(epic_filter="NATURALGAS")
    except CapitalComError as e:
        log.warning("list_positions for fallback failed: %s — treating as unknown", e)
        reset_capital_client()
        return None, "unknown"
    except Exception as e:
        log.warning("list_positions crashed: %s — treating as unknown", e)
        reset_capital_client()
        return None, "unknown"

    for p in all_positions:
        inner = (p or {}).get("position") or {}
        if (inner.get("workingOrderId") == deal_id
                or inner.get("dealReference") == deal_id
                or inner.get("dealId") == deal_id):
            log.warning("position found via fallback for trade %s: stored=%s, actual dealId=%s",
                        trade_id, deal_id, inner.get("dealId"))
            return p, "found_via_fallback"

    # 3) Truly not at broker
    return None, "not_at_broker"


def cancel_exit_triggers_for_closed_trade(trade_id: str, reason: str) -> int:
    """When a trade closes, mark all of its ACTIVE EXIT triggers as CANCELLED.
    Otherwise they'd linger in the DB as orphans (still status='ACTIVE' but
    pointing at a closed trade) — pollutes the UI and risks future code
    loading triggers without a trade_id filter and acting on stale rows."""
    try:
        return execute(
            "UPDATE experimental_ng_watch_triggers "
            "SET status = 'CANCELLED', cancelled_reason = ? "
            "WHERE status = 'ACTIVE' AND trigger_kind = 'EXIT' AND trade_id = ?",
            (f"trade closed ({reason})"[:500], trade_id),
        )
    except Exception as e:
        log.warning("cancel_exit_triggers_for_closed_trade failed: %s", e)
        return 0


def close_open_trade(
    trade: dict[str, Any],
    *,
    exit_reason: str,
    reasoning: str,
    exit_price: float,
    unrealized_pl: float | None,
    hours_held: float,
) -> bool:
    """Close at broker + mark DB closed + persist an exit_review row to
    capture WHY the watcher closed (which trigger fired, etc.). Returns
    True on success.

    On success, also fires the entry strategist immediately so the system
    starts looking for the next opportunity right away instead of waiting
    up to 15 min for the next scheduled entry fire.
    """
    deal_id = trade.get("entry_capital_deal_id")
    trade_id = trade["trade_id"]
    dry_run = os.environ.get("EXPERIMENTAL_NG_DRY_RUN", "0") == "1"

    result = close_via_broker(deal_id, dry_run=dry_run)
    if result.get("status") not in ("closed", "dry_run"):
        log.error("watcher close FAILED for trade %s: %s", trade_id, result)
        return False

    mark_trade_closed(
        trade_id, exit_price,
        exit_reason=exit_reason,
        reasoning=reasoning,
        profit_loss=unrealized_pl,
    )
    persist_exit_review(
        trade_id, exit_price, unrealized_pl, hours_held,
        decision="CLOSE", confidence=1.0,
        reasoning=reasoning, latency_ms=0, tools_used=0, fail_open=False,
    )
    # Cancel any remaining ACTIVE exit triggers for this trade so they don't
    # linger as orphans pointing at a closed position.
    cancelled = cancel_exit_triggers_for_closed_trade(trade_id, exit_reason)
    if cancelled:
        log.info("cancelled %d residual exit trigger(s) for closed trade %s", cancelled, trade_id)
    log.warning("trade %s CLOSED by watcher: reason=%s @ %.4f, P/L=%s",
                trade_id, exit_reason, exit_price,
                f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown")

    # Fire the entry strategist immediately so we're not blind for up to
    # 15 min waiting for the next scheduled entry fire. The agent's own
    # pre-flight (kill switch, trading window, daily loss cap) will skip
    # cleanly if conditions aren't right — wasted spawns are cheap.
    fire_strategist_now("src.agents.experimental_ng_strategist")
    return True


EXTENSION_TRIGGER_PCT = 0.80  # fire at 80% of (entry → TP1)


def maybe_apply_target_extension(
    trade: dict[str, Any],
    current_price: float,
    deal_id: str | None,
    dry_run: bool,
) -> None:
    """Mechanically extend TP1 → TP2 and tighten the stop to lock 50% profit
    when live price has covered >= 80% of (entry → TP1). One-shot per trade —
    `extension_applied_at` is the idempotency guard.

    Skipped (silently) if:
      - take_profit_2 wasn't set at entry (strategist didn't commit a second target)
      - take_profit (TP1) is missing (we can't compute progress)
      - extension_applied_at is already set (already fired)
      - we're not in dry-run AND have no deal_id (can't hit broker safely)
    """
    take_profit_2 = trade.get("take_profit_2")
    if take_profit_2 is None:
        return  # strategist didn't commit a second target
    if trade.get("extension_applied_at") is not None:
        return  # already fired for this trade
    tp1 = trade.get("take_profit")
    if tp1 is None:
        return  # can't compute progress without TP1

    direction = (trade.get("direction") or "").upper()
    entry_price = float(trade["entry_price"])
    tp1_f = float(tp1)
    tp2_f = float(take_profit_2)
    trade_id = trade["trade_id"]

    # Direction-aware progress and side checks
    if direction == "BUY":
        if tp1_f <= entry_price or tp2_f <= tp1_f:
            log.warning("trade %s: BUY but TP1=%.4f <= entry=%.4f or TP2=%.4f <= TP1 — skipping extension",
                        trade_id, tp1_f, entry_price, tp2_f)
            return
        progress = (current_price - entry_price) / (tp1_f - entry_price)
    elif direction == "SELL":
        if tp1_f >= entry_price or tp2_f >= tp1_f:
            log.warning("trade %s: SELL but TP1=%.4f >= entry=%.4f or TP2=%.4f >= TP1 — skipping extension",
                        trade_id, tp1_f, entry_price, tp2_f)
            return
        progress = (entry_price - current_price) / (entry_price - tp1_f)
    else:
        log.warning("trade %s: unknown direction %r — skipping extension", trade_id, direction)
        return

    if progress < EXTENSION_TRIGGER_PCT:
        return  # not yet at 80% of TP1

    # New stop: halfway between entry and current price. Locks in at least
    # 50% of the realized move. Direction-aware so it sits on the correct side.
    if direction == "BUY":
        new_stop = round(entry_price + 0.5 * (current_price - entry_price), 4)
    else:
        new_stop = round(entry_price - 0.5 * (entry_price - current_price), 4)
    new_tp = round(tp2_f, 4)

    log.warning("🎯 TP EXTENSION fires for trade %s: progress %.1f%% of TP1 (entry=%.4f price=%.4f TP1=%.4f) "
                "→ moving broker TP to TP2=%.4f, stop %.4f → %.4f (lock 50%% profit)",
                trade_id, progress * 100, entry_price, current_price, tp1_f, new_tp,
                float(trade["stop_price"]), new_stop)

    if dry_run:
        log.warning("[DRY RUN] would PUT /positions/%s stopLevel=%.4f profitLevel=%.4f", deal_id, new_stop, new_tp)
    else:
        if not deal_id:
            log.warning("trade %s: no deal_id — cannot apply extension at broker", trade_id)
            return
        try:
            cap = get_capital_client()
            cap.update_position(deal_id, stop_level=new_stop, profit_level=new_tp)
        except CapitalComError as e:
            log.exception("broker update_position failed for trade %s: %s — not marking extension_applied_at",
                          trade_id, e)
            return
        except Exception as e:
            log.exception("broker update_position crashed for trade %s: %s", trade_id, e)
            return

    # Persist the new levels + idempotency guard. If we land here we've either
    # successfully pushed to broker or are dry-running — in both cases the
    # extension is "applied" for accounting purposes.
    try:
        execute(
            "UPDATE experimental_ng_trades "
            "SET stop_price = ?, take_profit = ?, extension_applied_at = SYSUTCDATETIME() "
            "WHERE trade_id = ?",
            (new_stop, new_tp, trade_id),
        )
        # Mutate the in-memory trade dict so subsequent logic in this tick
        # sees the new values (and doesn't re-fire next tick before reload).
        trade["stop_price"] = new_stop
        trade["take_profit"] = new_tp
        trade["extension_applied_at"] = datetime.now(timezone.utc)
    except Exception as e:
        log.warning("could not persist extension for trade %s: %s", trade_id, e)


def tick_exit_path(now: datetime, trade: dict[str, Any]) -> int:
    """Watcher exit path: experimental position is OPEN → check broker
    reconciliation, enforce time cap, evaluate EXIT triggers, close on
    first match.
    """
    trade_id = trade["trade_id"]
    deal_id = trade.get("entry_capital_deal_id")
    direction = (trade["direction"] or "").upper()
    entry_price = float(trade["entry_price"])
    created_at = trade["created_at"]
    if isinstance(created_at, datetime) and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    hours_held = (now - created_at).total_seconds() / 3600.0
    dry_run = os.environ.get("EXPERIMENTAL_NG_DRY_RUN", "0") == "1"

    # 1. Broker reconciliation. Three outcomes:
    #    'found'              — proceed normally
    #    'found_via_fallback' — heal the stored deal_id (we had the order ref,
    #                           not the position dealId — the bug that closed
    #                           a live trade as broker_stop_or_external on
    #                           2026-06-02). Then proceed normally.
    #    'not_at_broker'      — broker confirmed via 404 + no matching workingOrderId.
    #                           Sync DB closed.
    #    'unknown'            — transient API error. Skip this tick; do NOT
    #                           mark closed. The position may still be live.
    pos, pos_status = fetch_broker_position_state(deal_id, trade_id=trade_id)

    if pos_status == "found_via_fallback":
        # Heal the stored deal_id so future lookups use the right one.
        real_deal_id = ((pos or {}).get("position") or {}).get("dealId")
        if real_deal_id and real_deal_id != deal_id:
            try:
                execute(
                    "UPDATE experimental_ng_trades SET entry_capital_deal_id = ? WHERE trade_id = ?",
                    (real_deal_id, trade_id),
                )
                log.warning("healed deal_id for trade %s: %s → %s", trade_id, deal_id, real_deal_id)
                deal_id = real_deal_id
            except Exception as e:
                log.warning("could not heal deal_id for trade %s: %s", trade_id, e)

    elif pos_status == "not_at_broker" and not dry_run:
        log.warning("Position %s confirmed not at broker — broker-stop or manual close", deal_id)

        # Query Capital.com's transaction history for the REAL realized P/L
        # instead of writing trade.stop_price as a placeholder exit_price.
        # If the lookup fails, fall back to the old behavior (stop level as
        # exit price, NULL P/L) so the DB still gets a sensible record.
        created_at = trade["created_at"]
        if isinstance(created_at, datetime) and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        realized_pnl, tx_ref = query_realized_pnl(deal_id, created_at)
        if realized_pnl is not None:
            log.info("realized P/L from transactions: %s (tx_ref=%s)", realized_pnl, tx_ref)
            # exit_price: we don't get a fill price directly from /transactions,
            # but the broker's last known mid is a reasonable proxy. Use the
            # entry price as the field if we have nothing better.
            exit_price = float(trade["entry_price"])
            mark_trade_closed(
                trade_id, exit_price,
                exit_reason="broker_stop_or_external",
                reasoning=f"Closed at broker; realized P/L = {realized_pnl} (tx {tx_ref}).",
                profit_loss=realized_pnl,
            )
        else:
            log.warning("could not retrieve realized P/L — writing stop_price placeholder")
            mark_trade_closed(
                trade_id, float(trade["stop_price"]),
                exit_reason="broker_stop_or_external",
                reasoning="Position not found at broker on watcher tick; P/L unavailable.",
            )

        # Cancel any lingering ACTIVE exit triggers for this trade.
        cancelled = cancel_exit_triggers_for_closed_trade(trade_id, "broker_stop_or_external")
        if cancelled:
            log.info("cancelled %d residual exit trigger(s) for closed trade %s", cancelled, trade_id)
        fire_strategist_now("src.agents.experimental_ng_strategist")
        return 0

    elif pos_status == "unknown":
        # Transient API issue. Don't touch DB state; just skip and retry next tick.
        log.warning("broker state unknown for trade %s (API error) — skipping this tick, "
                    "will retry. NOT marking closed.", trade_id)
        return 0

    current_price = entry_price
    unrealized_pl: float | None = None
    if pos:
        details = pos.get("position", {}) or {}
        current_price = float(details.get("level") or entry_price)
        upl = details.get("upl")
        if upl is not None:
            unrealized_pl = float(upl)

    # 1b. MECHANICAL TP EXTENSION (one-shot, deterministic — no LLM).
    # When the strategist set BOTH a TP1 and a TP2 at entry and live price
    # has covered >= 80% of (entry → TP1), we:
    #   (a) move broker TP from TP1 to TP2
    #   (b) tighten broker stop to halfway between entry and current price
    #       (locks in at least 50% of the realized move)
    # extension_applied_at is the idempotency guard — once set, this block
    # is skipped forever for this trade. See sql/012_take_profit_2.sql.
    maybe_apply_target_extension(trade, current_price, deal_id, dry_run)

    # 2. HARD TIME CAP. Deterministic, no LLM, no trigger needed. If we've
    # exceeded MAX_HOLD_HOURS, close. This is a hard floor independent of any
    # exit-strategist triggers (which may not have been emitted yet on a brand
    # new trade).
    if hours_held >= MAX_HOLD_HOURS:
        log.warning("time cap hit: held %.2fh >= %.1fh — closing", hours_held, MAX_HOLD_HOURS)
        close_open_trade(
            trade,
            exit_reason="time_cap",
            reasoning=f"Hard time cap: held {hours_held:.2f}h >= {MAX_HOLD_HOURS:.0f}h cap.",
            exit_price=current_price, unrealized_pl=unrealized_pl,
            hours_held=hours_held,
        )
        return 0

    # 3. Load EXIT triggers for this trade and evaluate.
    triggers = load_active_triggers(INSTRUMENT, kind="EXIT", trade_id=trade_id)
    if not triggers:
        log.info("position open (held %.2fh, P/L=%s) but no exit triggers armed yet — "
                 "waiting for exit strategist to fire", hours_held,
                 f"${unrealized_pl:.2f}" if unrealized_pl is not None else "unknown")
        return 0
    log.info("evaluating %d exit trigger(s) for trade %s (held %.2fh)",
             len(triggers), trade_id, hours_held)

    m1_bars, latest_price = fetch_m1_from_capital(INSTRUMENT, n_bars=15)
    if not m1_bars or latest_price is None:
        log.warning("no M1 data — skipping exit trigger evaluation this tick")
        return 0

    position_context = {
        "direction":     direction,
        "entry_price":   entry_price,
        "hours_held":    hours_held,
        "unrealized_pl": unrealized_pl,
    }

    for trig in triggers:
        fires, results = evaluate_trigger(
            trig["conditions"], m1_bars=m1_bars, latest_price=latest_price,
            position_context=position_context,
        )
        record_eval(trig["trigger_id"], results)
        result_str = " AND ".join(f"{r['type']}={'✓' if r['ok'] else '✗'}" for r in results)
        log.info("exit trigger %s (%s): %s — fires=%s",
                 trig["trigger_id"], trig["name"], result_str, fires)

        if not fires:
            continue

        log.warning("🚨 EXIT MATCH: %s (%s) — closing %s position at %.4f",
                    trig["name"], trig["trigger_id"], direction, latest_price)

        exit_reason = trig.get("close_reason") or trig.get("name") or "exit_trigger"
        reasoning = (trig.get("reasoning") or "")[:2000] + f"\n[matched: {trig['name']}]"

        success = close_open_trade(
            trade,
            exit_reason=exit_reason,
            reasoning=reasoning,
            exit_price=latest_price, unrealized_pl=unrealized_pl,
            hours_held=hours_held,
        )
        if success:
            mark_matched(trig["trigger_id"], trade_id)
            cancelled = cancel_siblings(
                trig["parent_run_id"], trig["trigger_id"],
                f"trade closed by sibling {trig['trigger_id']}",
            )
            log.warning("cancelled %d sibling exit trigger(s) for trade %s",
                        cancelled, trade_id)
        else:
            log.error("close failed — exit trigger left ACTIVE for retry")
        return 0

    log.info("no exit triggers matched this tick")
    return 0


def tick() -> int:
    """One watcher cycle. Routes to entry or exit path based on whether the
    experimental pipeline has an open trade. Returns 0 on normal exit."""
    now = datetime.now(timezone.utc)
    log.info("watcher tick at %s", now.isoformat())

    # Pre-flight: kill switch + trading window apply to BOTH paths.
    ok, detail = guard_kill_switch()
    if not ok:
        log.info("pre-flight kill_switch: SKIP (%s)", detail)
        return 0

    ok, detail = guard_trading_window_for_watcher(now)
    if not ok:
        log.info("pre-flight trading_window: SKIP (%s)", detail)
        # Still expire stale triggers even if outside window
        n = expire_stale_triggers(now)
        if n:
            log.info("expired %d stale trigger(s)", n)
        return 0

    # Expire stale triggers up front so we don't waste a fetch on them.
    expired = expire_stale_triggers(now)
    if expired:
        log.info("expired %d stale trigger(s)", expired)

    # Branch: is there an open experimental trade? If yes → exit path.
    # If no → entry path.
    open_trade = get_open_trade()
    if open_trade:
        return tick_exit_path(now, open_trade)
    return tick_entry_path(now)


_shutdown_requested = False


def _install_signal_handlers() -> None:
    """systemd sends SIGTERM on stop. Catch it so we can finish the in-flight
    tick, tear down the Capital.com session, and exit cleanly."""
    def handler(signum, _frame):
        global _shutdown_requested
        log.info("received signal %d — requesting graceful shutdown", signum)
        _shutdown_requested = True

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def main() -> int:
    """Long-running daemon. Loops forever (until SIGTERM/SIGINT): runs one
    tick, sleeps TICK_INTERVAL_SECONDS, repeats. Exceptions inside a tick are
    logged and don't kill the loop — the next tick runs normally."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("experimental_ng_watcher daemon starting (tick=%ds)", TICK_INTERVAL_SECONDS)
    _install_signal_handlers()

    while not _shutdown_requested:
        loop_start = time.monotonic()
        try:
            tick()
        except DbUnavailable as e:
            log.error("DB unavailable this tick: %s", e)
        except Exception as e:
            log.exception("watcher tick crashed: %s", e)

        # Sleep TICK_INTERVAL_SECONDS minus the time the tick itself took, so
        # ticks land on a steady cadence (and short sleeps interrupt promptly
        # on shutdown).
        elapsed = time.monotonic() - loop_start
        remaining = max(0.0, TICK_INTERVAL_SECONDS - elapsed)
        end = time.monotonic() + remaining
        while not _shutdown_requested and time.monotonic() < end:
            time.sleep(min(1.0, end - time.monotonic()))

    log.info("shutdown requested — tearing down")
    reset_capital_client()
    log.info("experimental_ng_watcher daemon exited cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
