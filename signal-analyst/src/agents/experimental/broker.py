"""Capital.com broker integration: place, close, lookup, stop/TP resolution.

All functions take an InstrumentConfig (or just a CapitalComClient) so they
work for any instrument. A process-wide singleton CapitalComClient is held
across calls — auth refresh happens lazily inside the client.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from ...services.capital_com_client import CapitalComClient, CapitalComError
from .config import InstrumentConfig


log = logging.getLogger("experimental.broker")


# ─── Singleton client ─────────────────────────────────────────────────────────

_cap_client: CapitalComClient | None = None


def get_client() -> CapitalComClient:
    """Return the process-wide CapitalComClient (lazily created)."""
    global _cap_client
    if _cap_client is None:
        log.info("creating new Capital.com client (singleton)")
        _cap_client = CapitalComClient()
    return _cap_client


def reset_client() -> None:
    """Tear down the singleton (on hard error or shutdown)."""
    global _cap_client
    if _cap_client is not None:
        try:
            _cap_client.close()
        except Exception:
            pass
        _cap_client = None


# ─── Stop / TP resolution ─────────────────────────────────────────────────────

def compute_default_stop(direction: str, entry_price: float, cfg: InstrumentConfig) -> float:
    """Default fallback stop (cfg.stop_pct_default % from entry)."""
    if direction.upper() == "BUY":
        return round(entry_price * (1.0 - cfg.stop_pct_default), 4)
    return round(entry_price * (1.0 + cfg.stop_pct_default), 4)


def resolve_stop(direction: str, entry_price: float, agent_stop: float | None,
                 cfg: InstrumentConfig) -> tuple[float, str]:
    """Decide which stop to actually send to the broker. Returns (price, source).
    Source: 'agent' | 'default' | 'fallback_*'. Reasons logged for audit."""
    direction = direction.upper()
    default_stop = compute_default_stop(direction, entry_price, cfg)
    if agent_stop is None:
        return default_stop, "default"
    try:
        agent_stop_f = float(agent_stop)
    except (TypeError, ValueError):
        log.warning("agent stop %r not numeric — falling back to default", agent_stop)
        return default_stop, "fallback_nonnumeric"

    # Side sanity: BUY stop must be BELOW entry; SELL stop must be ABOVE
    if direction == "BUY" and agent_stop_f >= entry_price:
        log.warning("BUY agent stop %.4f >= entry %.4f — fallback", agent_stop_f, entry_price)
        return default_stop, "fallback_wrong_side"
    if direction == "SELL" and agent_stop_f <= entry_price:
        log.warning("SELL agent stop %.4f <= entry %.4f — fallback", agent_stop_f, entry_price)
        return default_stop, "fallback_wrong_side"

    dist_pct = abs(entry_price - agent_stop_f) / entry_price
    if dist_pct < cfg.stop_pct_min:
        log.warning("agent stop %.4f is %.2f%% from entry — under %.2f%% floor",
                    agent_stop_f, dist_pct * 100, cfg.stop_pct_min * 100)
        return default_stop, "fallback_too_tight"
    if dist_pct > cfg.stop_pct_max:
        log.warning("agent stop %.4f is %.2f%% from entry — over %.2f%% ceiling",
                    agent_stop_f, dist_pct * 100, cfg.stop_pct_max * 100)
        return default_stop, "fallback_too_wide"

    log.info("using agent stop %.4f (%.2f%% from entry)", agent_stop_f, dist_pct * 100)
    return round(agent_stop_f, 4), "agent"


def resolve_take_profit(direction: str, entry_price: float, agent_tp: float | None,
                        cfg: InstrumentConfig) -> tuple[float | None, str]:
    """Decide TP. Returns (tp_or_None, source). Optional — trade runs without
    a TP if agent didn't propose one or it failed validation. No max distance."""
    direction = direction.upper()
    if agent_tp is None:
        return None, "omitted"
    try:
        tp_f = float(agent_tp)
    except (TypeError, ValueError):
        log.warning("agent TP %r not numeric — omitting", agent_tp)
        return None, "fallback_nonnumeric"
    if direction == "BUY" and tp_f <= entry_price:
        log.warning("BUY TP %.4f <= entry %.4f — omitting", tp_f, entry_price)
        return None, "fallback_wrong_side"
    if direction == "SELL" and tp_f >= entry_price:
        log.warning("SELL TP %.4f >= entry %.4f — omitting", tp_f, entry_price)
        return None, "fallback_wrong_side"
    dist_pct = abs(entry_price - tp_f) / entry_price
    if dist_pct < cfg.tp_pct_min:
        log.warning("TP %.4f is %.2f%% from entry — under %.2f%% floor, omitting",
                    tp_f, dist_pct * 100, cfg.tp_pct_min * 100)
        return None, "fallback_too_close"
    log.info("using agent TP %.4f (%.2f%% from entry)", tp_f, dist_pct * 100)
    return round(tp_f, 4), "agent"


def resolve_take_profit_2(direction: str, entry_price: float, tp1: float | None,
                          agent_tp_2: float | None, cfg: InstrumentConfig
                          ) -> tuple[float | None, str]:
    """Validate TP2 (the second target used by the mechanical extension).

    Rules:
      - Same side/distance checks as TP1
      - MUST be further from entry than TP1 in the trade direction (BUY: TP2>TP1; SELL: TP2<TP1)
      - If TP1 was dropped (None), drop TP2 too — the extension model is TP1→TP2 progression
        and a lone TP2 has no semantic meaning.
    """
    if agent_tp_2 is None:
        return None, "omitted"
    if tp1 is None:
        log.warning("TP2 %.4f present but TP1 was dropped — omitting TP2 too "
                    "(extension model requires TP1 as the 80%% anchor)", float(agent_tp_2))
        return None, "fallback_no_tp1"
    # Run the standard TP validation first (side + min distance from entry)
    tp_validated, source = resolve_take_profit(direction, entry_price, agent_tp_2, cfg)
    if tp_validated is None:
        return None, source
    # Extra rule: TP2 must extend further than TP1
    direction = direction.upper()
    if direction == "BUY" and tp_validated <= tp1:
        log.warning("BUY TP2 %.4f <= TP1 %.4f — omitting (must extend past TP1)",
                    tp_validated, tp1)
        return None, "fallback_not_past_tp1"
    if direction == "SELL" and tp_validated >= tp1:
        log.warning("SELL TP2 %.4f >= TP1 %.4f — omitting (must extend past TP1)",
                    tp_validated, tp1)
        return None, "fallback_not_past_tp1"
    return tp_validated, "agent"


# ─── Placement ────────────────────────────────────────────────────────────────

def place(direction: str, entry_price: float, agent_stop: float | None,
          agent_tp: float | None, cfg: InstrumentConfig,
          dry_run: bool, agent_tp_2: float | None = None,
          ) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Place a new position. Returns (placement_result, broker_confirmation).
    placement_result.status is one of: placed, rejected, broker_error, dry_run.

    `agent_tp_2` is the second target for the mechanical extension. It's
    validated symmetrically with TP1, must extend past TP1, and is dropped
    automatically if TP1 itself fails validation. The validated value is
    returned in placement_result['take_profit_2'] for downstream persistence."""
    stop_price, _ = resolve_stop(direction, entry_price, agent_stop, cfg)
    take_profit, _ = resolve_take_profit(direction, entry_price, agent_tp, cfg)
    take_profit_2, _ = resolve_take_profit_2(direction, entry_price, take_profit, agent_tp_2, cfg)

    if dry_run:
        log.warning("[DRY RUN] would place %s %s size=%.4f stop=%.4f tp=%s tp2=%s",
                    direction, cfg.epic, cfg.size, stop_price,
                    f"{take_profit:.4f}" if take_profit is not None else "none",
                    f"{take_profit_2:.4f}" if take_profit_2 is not None else "none")
        return ({
            "status": "dry_run", "size": cfg.size,
            "stop_price": stop_price, "take_profit": take_profit,
            "take_profit_2": take_profit_2,
            "entry_price_target": entry_price,
        }, None)

    try:
        cap = get_client()
        placement = cap.create_position(
            epic=cfg.epic, direction=direction.upper(), size=cfg.size,
            stop_level=stop_price, profit_level=take_profit,
        )
        deal_ref = placement.get("dealReference")
        confirmation = None
        if deal_ref:
            try:
                confirmation = cap.get_deal_confirmation(deal_ref)
            except CapitalComError as e:
                log.warning("confirmation lookup failed: %s", e)

        # Detect broker REJECTION — without this, persist_trade would write a
        # fictional OPEN row with no real position behind it.
        deal_status = (confirmation or {}).get("dealStatus")
        if deal_status and deal_status != "ACCEPTED":
            log.warning("Capital.com REJECTED %s (dealStatus=%s)", deal_ref, deal_status)
            return ({
                "status": "rejected", "size": cfg.size,
                "stop_price": stop_price, "take_profit": take_profit,
                "take_profit_2": take_profit_2,
                "broker_response": placement,
                "reject_reason": (confirmation or {}).get("reason") or deal_status,
            }, confirmation)

        return ({
            "status": "placed", "size": cfg.size,
            "stop_price": stop_price, "take_profit": take_profit,
            "take_profit_2": take_profit_2,
            "broker_response": placement,
        }, confirmation)
    except CapitalComError as e:
        log.exception("Capital.com placement failed: %s", e)
        return ({
            "status": "broker_error", "size": cfg.size,
            "stop_price": stop_price, "take_profit": take_profit,
            "take_profit_2": take_profit_2, "error": str(e),
        }, None)


def close(deal_id: str | None, dry_run: bool) -> dict[str, Any]:
    """Close a position by dealId. Returns {status, deal_id, ...}."""
    if not deal_id:
        return {"status": "no_deal_id", "error": "trade has no entry_capital_deal_id"}
    if dry_run:
        log.warning("[DRY RUN] would close deal_id=%s", deal_id)
        return {"status": "dry_run", "deal_id": deal_id}
    try:
        cap = get_client()
        resp = cap.close_position(deal_id)
        return {"status": "closed", "deal_id": deal_id, "broker_response": resp}
    except CapitalComError as e:
        log.exception("broker close failed: %s", e)
        return {"status": "broker_error", "deal_id": deal_id, "error": str(e)}


# ─── Position lookup (with workingOrderId fallback for legacy bug) ────────────

def fetch_position_state(deal_id: str | None, epic: str,
                         trade_id: str | None = None
                         ) -> tuple[dict[str, Any] | None, str]:
    """Return (position_or_None, status) where status is:
      'found'              — position exists; use the dict
      'found_via_fallback' — GET /positions/{deal_id} 404'd but list_positions
                             matched our stored ID against workingOrderId; caller
                             should heal the stored dealId from the inner dict
      'not_at_broker'      — confirmed gone
      'unknown'            — transient API error; caller must NOT mark closed

    The fallback covers the historical bug where dealReference (order id) was
    stored instead of the executed position's dealId — list_positions exposes
    workingOrderId which matches the stored value."""
    if not deal_id:
        return None, "unknown"

    try:
        cap = get_client()
    except Exception as e:
        log.warning("could not get client: %s", e)
        reset_client()
        return None, "unknown"

    try:
        pos = cap.get_position(deal_id)
        if pos is not None:
            return pos, "found"
    except CapitalComError as e:
        log.warning("get_position(%s) error: %s — resetting", deal_id, e)
        reset_client()
        return None, "unknown"
    except Exception as e:
        log.warning("get_position(%s) crashed: %s — resetting", deal_id, e)
        reset_client()
        return None, "unknown"

    # Fallback — match stored id against open positions' workingOrderId
    try:
        all_positions = cap.list_positions(epic_filter=epic)
    except CapitalComError as e:
        log.warning("list_positions fallback failed: %s", e)
        reset_client()
        return None, "unknown"
    except Exception as e:
        log.warning("list_positions crashed: %s", e)
        reset_client()
        return None, "unknown"

    for p in all_positions:
        inner = (p or {}).get("position") or {}
        if (inner.get("workingOrderId") == deal_id
                or inner.get("dealReference") == deal_id
                or inner.get("dealId") == deal_id):
            log.warning("position found via fallback for trade %s: stored=%s actual=%s",
                        trade_id, deal_id, inner.get("dealId"))
            return p, "found_via_fallback"

    return None, "not_at_broker"


def query_realized_pnl(deal_id: str, opened_at: datetime
                       ) -> tuple[float | None, str | None]:
    """When a position is gone from the broker, query transaction history
    for actual realized P/L. Returns (pnl, tx_ref) or (None, None) on failure."""
    if not deal_id:
        return None, None
    try:
        cap = get_client()
        from_iso = (opened_at - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
        txs = cap.get_trade_transactions(from_iso=from_iso)
    except Exception as e:
        log.warning("could not fetch trade transactions: %s", e)
        return None, None
    for t in txs:
        if t.get("dealId") == deal_id and t.get("transactionType") == "TRADE":
            try:
                pnl = float(t.get("size")) if t.get("size") is not None else None
            except (TypeError, ValueError):
                pnl = None
            return pnl, t.get("reference")
    return None, None


# ─── Live M1 / higher-TF fetch (used by watcher each tick) ────────────────────

_RESOLUTION_MINUTES = {
    "MINUTE": 1,
    "MINUTE_5": 5,
    "MINUTE_15": 15,
    "MINUTE_30": 30,
    "HOUR": 60,
    "HOUR_4": 240,
}


def _drop_in_flight(bars: list[dict[str, Any]], resolution: str) -> list[dict[str, Any]]:
    """Drop the last bar if its candle hasn't finished forming yet.
    Capital.com's /prices endpoint sometimes returns the still-forming bar as
    the latest entry — for higher-TF close evaluation we MUST drop it, otherwise
    we'd evaluate against the current intra-bar price, defeating the whole
    point of using M15/H1 closes instead of M1."""
    if not bars:
        return bars
    res_min = _RESOLUTION_MINUTES.get(resolution, 0)
    if res_min == 0:
        return bars
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    last = bars[-1]
    ts_str = last.get("snapshot_time_utc") or last.get("snapshot_time")
    if not ts_str:
        return bars
    try:
        open_ts = _dt.fromisoformat(str(ts_str).replace("Z", "+00:00"))
        if open_ts.tzinfo is None:
            open_ts = open_ts.replace(tzinfo=_tz.utc)
        close_ts = open_ts + _td(minutes=res_min)
        if close_ts > _dt.now(_tz.utc):
            return bars[:-1]
    except Exception:
        pass
    return bars


def fetch_htf(epic: str, resolution: str, n_bars: int = 5
              ) -> list[dict[str, Any]]:
    """Fetch higher-timeframe bars (M15, HOUR, HOUR_4), confirmed-closed only.
    Used by the watcher to evaluate m15_close_* / h1_close_* primitives —
    structural exit invalidation needs sustained price action against a level,
    not a single intra-bar wick.

    Returns oldest→newest. On any error returns [] (the primitive then
    fail-safes to False).
    """
    try:
        cap = get_client()
        # +1 because we may drop the still-forming latest bar
        bars = cap.get_prices(epic=epic, resolution=resolution, max_bars=n_bars + 1)
    except CapitalComError as e:
        log.warning("HTF fetch %s %s failed: %s", epic, resolution, e)
        return []
    except Exception as e:
        log.warning("HTF fetch %s %s crashed: %s", epic, resolution, e)
        return []
    bars = [b for b in bars if b.get("close") is not None]
    if not bars:
        return []
    bars.sort(key=lambda b: b.get("snapshot_time_utc") or b.get("snapshot_time") or "")
    return _drop_in_flight(bars, resolution)


def fetch_m1(epic: str, n_bars: int = 15
             ) -> tuple[list[dict[str, Any]], float | None]:
    """Latest M1 bars + last close. On error: ([], None) and the client is reset
    so the next tick gets a fresh session."""
    try:
        cap = get_client()
        bars = cap.get_prices(epic=epic, resolution="MINUTE", max_bars=n_bars)
    except CapitalComError as e:
        log.warning("M1 fetch failed for %s: %s — resetting client", epic, e)
        reset_client()
        return [], None
    except Exception as e:
        log.warning("M1 fetch crashed for %s: %s — resetting client", epic, e)
        reset_client()
        return [], None

    bars = [b for b in bars if b.get("close") is not None]
    if not bars:
        return [], None
    bars.sort(key=lambda b: b.get("snapshot_time_utc") or b.get("snapshot_time") or "")
    return bars, float(bars[-1]["close"])
