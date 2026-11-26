"""Trigger condition primitives for the watcher.

The scout emits triggers as a list of condition primitives. The watcher
evaluates each primitive against the live M1 candles fetched from Capital.com
and the latest M15/4H bars from the DB cache. A trigger fires when ALL of
its conditions return True (logical AND).

Closed grammar — the agent must pick from these types. Unknown types log a
warning and evaluate to False (fail-safe).

Each primitive is a pure function: takes the condition dict + market context,
returns (bool, debug_str). The debug string is persisted on the trigger row
so you can audit why a trigger did or didn't fire.
"""

from __future__ import annotations

from typing import Any


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _bar_body_pct(bar: dict[str, Any]) -> float:
    """abs(close - open) / (high - low). Returns 0.0 if range is zero."""
    rng = float(bar["high"]) - float(bar["low"])
    if rng <= 0:
        return 0.0
    return abs(float(bar["close"]) - float(bar["open"])) / rng


def _lower_wick_pct(bar: dict[str, Any]) -> float:
    """Lower wick / range. Big lower wick = buyers defended."""
    rng = float(bar["high"]) - float(bar["low"])
    if rng <= 0:
        return 0.0
    body_low = min(float(bar["open"]), float(bar["close"]))
    return (body_low - float(bar["low"])) / rng


def _upper_wick_pct(bar: dict[str, Any]) -> float:
    rng = float(bar["high"]) - float(bar["low"])
    if rng <= 0:
        return 0.0
    body_high = max(float(bar["open"]), float(bar["close"]))
    return (float(bar["high"]) - body_high) / rng


def _is_bullish(bar: dict[str, Any]) -> bool:
    return float(bar["close"]) > float(bar["open"])


def _is_bearish(bar: dict[str, Any]) -> bool:
    return float(bar["close"]) < float(bar["open"])


# ─── Evaluator ────────────────────────────────────────────────────────────────

def evaluate_condition(
    cond: dict[str, Any],
    *,
    m1_bars: list[dict[str, Any]],
    latest_price: float | None,
    position_context: dict[str, Any] | None = None,
    m15_bars: list[dict[str, Any]] | None = None,
    h1_bars: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """Evaluate one condition primitive. Returns (result, debug_string).

    m1_bars: list of dicts with open/high/low/close, oldest first, newest last.
             Most recent CLOSED bar is m1_bars[-1].
    latest_price: current mid price (close of latest M1 bar, or live ticker).
    position_context: when evaluating EXIT triggers, a dict with keys:
        - direction: 'BUY' | 'SELL'
        - entry_price: float
        - hours_held: float
        - unrealized_pl: float | None
        For ENTRY triggers this is None and position-* primitives evaluate False.
    m15_bars / h1_bars: confirmed-closed higher-TF bars. Required for the
        m15_close_* / h1_close_* primitives — gives trades room to breathe
        without exiting on single-M1-candle noise. If not passed, those
        primitives evaluate False (fail-safe).
    """
    t = cond.get("type")

    if not m1_bars:
        return False, f"{t}: no m1 bars available"

    last = m1_bars[-1]

    # ─── Always-true sentinel (for "trade now" triggers) ──────────────────────
    if t == "always_true":
        return True, "always_true"

    # ─── Position-aware primitives (EXIT triggers only) ───────────────────────
    if t == "position_hold_hours_above":
        if not position_context:
            return False, "no position context (entry-only path)"
        hours = float(position_context.get("hours_held") or 0.0)
        threshold = float(cond["hours"])
        ok = hours >= threshold
        return ok, f"held {hours:.2f}h {'>=' if ok else '<'} {threshold:.1f}h"

    if t == "position_unrealized_pl_below":
        if not position_context:
            return False, "no position context"
        pl = position_context.get("unrealized_pl")
        if pl is None:
            return False, "unrealized_pl unknown"
        threshold = float(cond["threshold"])
        ok = float(pl) < threshold
        return ok, f"unrealized_pl {pl:.2f} {'<' if ok else '>='} {threshold:.2f}"

    if t == "position_unrealized_pl_above":
        if not position_context:
            return False, "no position context"
        pl = position_context.get("unrealized_pl")
        if pl is None:
            return False, "unrealized_pl unknown"
        threshold = float(cond["threshold"])
        ok = float(pl) > threshold
        return ok, f"unrealized_pl {pl:.2f} {'>' if ok else '<='} {threshold:.2f}"

    if t == "position_drawdown_atr_above":
        # Move against entry, measured in cents. Useful when ATR isn't passed.
        if not position_context:
            return False, "no position context"
        direction = (position_context.get("direction") or "").upper()
        entry = float(position_context.get("entry_price") or 0.0)
        cur = latest_price if latest_price is not None else float(last["close"])
        if direction == "BUY":
            adverse = max(0.0, entry - cur)
        elif direction == "SELL":
            adverse = max(0.0, cur - entry)
        else:
            return False, f"unknown direction {direction}"
        threshold = float(cond["cents"])
        ok = (adverse * 100.0) >= threshold
        return ok, f"adverse move {adverse*100:.1f}¢ {'>=' if ok else '<'} {threshold:.1f}¢"

    # ─── Live price comparisons ───────────────────────────────────────────────
    if t == "price_above":
        lvl = float(cond["level"])
        p = latest_price if latest_price is not None else float(last["close"])
        ok = p > lvl
        return ok, f"price {p:.4f} {'>' if ok else '<='} {lvl:.4f}"

    if t == "price_below":
        lvl = float(cond["level"])
        p = latest_price if latest_price is not None else float(last["close"])
        ok = p < lvl
        return ok, f"price {p:.4f} {'<' if ok else '>='} {lvl:.4f}"

    if t == "price_in_range":
        lo, hi = float(cond["low"]), float(cond["high"])
        p = latest_price if latest_price is not None else float(last["close"])
        ok = lo <= p <= hi
        return ok, f"price {p:.4f} {'in' if ok else 'out of'} [{lo:.4f}, {hi:.4f}]"

    # ─── M1 bar close comparisons (last closed M1 bar) ────────────────────────
    if t == "m1_close_above":
        lvl = float(cond["level"])
        c = float(last["close"])
        ok = c > lvl
        return ok, f"m1_close {c:.4f} {'>' if ok else '<='} {lvl:.4f}"

    if t == "m1_close_below":
        lvl = float(cond["level"])
        c = float(last["close"])
        ok = c < lvl
        return ok, f"m1_close {c:.4f} {'<' if ok else '>='} {lvl:.4f}"

    # ─── HIGHER-TF closes (M15 / H1) — preferred for structural exits ─────────
    # A 4H structural thesis (LH retest, FLIP zone, demand zone) shouldn't get
    # invalidated by a single M1 candle close — single-candle noise / wicks /
    # news pops trip those constantly. M15 close = 15 min of sustained price
    # action against the level. H1 close = a full hour. Much higher signal-to-noise
    # for structural invalidation. Use these for exit triggers; M1 closes should
    # be reserved for ENTRY timing or genuinely time-critical defensive exits.
    if t == "m15_close_above":
        if not m15_bars:
            return False, "no m15 bars"
        lvl = float(cond["level"])
        c = float(m15_bars[-1]["close"])
        ok = c > lvl
        return ok, f"m15_close {c:.4f} {'>' if ok else '<='} {lvl:.4f}"

    if t == "m15_close_below":
        if not m15_bars:
            return False, "no m15 bars"
        lvl = float(cond["level"])
        c = float(m15_bars[-1]["close"])
        ok = c < lvl
        return ok, f"m15_close {c:.4f} {'<' if ok else '>='} {lvl:.4f}"

    if t == "h1_close_above":
        if not h1_bars:
            return False, "no h1 bars"
        lvl = float(cond["level"])
        c = float(h1_bars[-1]["close"])
        ok = c > lvl
        return ok, f"h1_close {c:.4f} {'>' if ok else '<='} {lvl:.4f}"

    if t == "h1_close_below":
        if not h1_bars:
            return False, "no h1 bars"
        lvl = float(cond["level"])
        c = float(h1_bars[-1]["close"])
        ok = c < lvl
        return ok, f"h1_close {c:.4f} {'<' if ok else '>='} {lvl:.4f}"

    # ─── M1 bar shape ─────────────────────────────────────────────────────────
    if t == "m1_is_bullish":
        ok = _is_bullish(last)
        return ok, f"m1 close {last['close']:.4f} vs open {last['open']:.4f}"

    if t == "m1_is_bearish":
        ok = _is_bearish(last)
        return ok, f"m1 close {last['close']:.4f} vs open {last['open']:.4f}"

    if t == "m1_body_pct_above":
        pct = float(cond["pct"])
        body = _bar_body_pct(last)
        ok = body >= pct
        return ok, f"m1 body_pct {body:.2f} {'>=' if ok else '<'} {pct:.2f}"

    if t == "m1_lower_wick_above":
        pct = float(cond["pct"])
        wick = _lower_wick_pct(last)
        ok = wick >= pct
        return ok, f"m1 lower_wick {wick:.2f} {'>=' if ok else '<'} {pct:.2f}"

    if t == "m1_upper_wick_above":
        pct = float(cond["pct"])
        wick = _upper_wick_pct(last)
        ok = wick >= pct
        return ok, f"m1 upper_wick {wick:.2f} {'>=' if ok else '<'} {pct:.2f}"

    # ─── Sweep-reclaim patterns (the bread and butter) ────────────────────────
    # m1_wicked_below_then_reclaimed:
    #   Within the last N M1 bars, at least one bar's LOW pierced below `level`
    #   (the stop hunt) AND the most recent M1 close is BACK above `level`
    #   (the reclaim). Textbook SWEEP_RECLAIM_DEMAND trigger.
    if t == "m1_wicked_below_then_reclaimed":
        lvl = float(cond["level"])
        window = int(cond.get("window_bars", 15))
        recent = m1_bars[-window:]
        wicked = any(float(b["low"]) < lvl for b in recent)
        reclaimed = float(last["close"]) > lvl
        ok = wicked and reclaimed
        return ok, (f"wicked_below {wicked} (min_low={min(float(b['low']) for b in recent):.4f}, "
                    f"level={lvl:.4f}), reclaimed {reclaimed} (close={last['close']:.4f})")

    # m1_wicked_above_then_reclaimed:
    #   Inverse — wicked through resistance, closed back below. SWEEP_RECLAIM_SUPPLY.
    if t == "m1_wicked_above_then_reclaimed":
        lvl = float(cond["level"])
        window = int(cond.get("window_bars", 15))
        recent = m1_bars[-window:]
        wicked = any(float(b["high"]) > lvl for b in recent)
        reclaimed = float(last["close"]) < lvl
        ok = wicked and reclaimed
        return ok, (f"wicked_above {wicked} (max_high={max(float(b['high']) for b in recent):.4f}, "
                    f"level={lvl:.4f}), reclaimed {reclaimed} (close={last['close']:.4f})")

    # ─── Volume confirmation ──────────────────────────────────────────────────
    # m1_volume_above_avg:
    #   The most recent M1 bar's volume is >= `ratio` × the average of the
    #   prior N bars. Used to confirm a setup printed on real participation.
    if t == "m1_volume_above_avg":
        ratio = float(cond.get("ratio", 1.5))
        lookback = int(cond.get("lookback_bars", 10))
        if len(m1_bars) < lookback + 1:
            return False, f"need {lookback+1} bars, have {len(m1_bars)}"
        prior = m1_bars[-(lookback + 1):-1]
        vols = [float(b.get("volume") or 0) for b in prior]
        avg = sum(vols) / len(vols) if vols else 0.0
        cur = float(last.get("volume") or 0)
        if avg <= 0:
            return False, f"avg volume zero — can't compare (cur={cur})"
        ok = cur >= ratio * avg
        return ok, f"m1 volume {cur:.0f} {'>=' if ok else '<'} {ratio:.1f} × avg {avg:.0f}"

    # Unknown primitive — fail-safe to False so a buggy trigger never fires.
    return False, f"UNKNOWN_PRIMITIVE: {t}"


def evaluate_trigger(
    conditions: list[dict[str, Any]],
    *,
    m1_bars: list[dict[str, Any]],
    latest_price: float | None,
    position_context: dict[str, Any] | None = None,
    m15_bars: list[dict[str, Any]] | None = None,
    h1_bars: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Evaluate all conditions; trigger fires when ALL are True.
    Returns (fires, per_condition_results).

    m15_bars / h1_bars are optional — required only if a condition uses an
    m15_close_* or h1_close_* primitive. Missing higher-TF data fails those
    primitives safely to False.
    """
    results: list[dict[str, Any]] = []
    for cond in conditions:
        ok, debug = evaluate_condition(
            cond, m1_bars=m1_bars, latest_price=latest_price,
            position_context=position_context,
            m15_bars=m15_bars, h1_bars=h1_bars,
        )
        results.append({"type": cond.get("type"), "ok": ok, "debug": debug})
    fires = all(r["ok"] for r in results) if results else False
    return fires, results


# ─── Documentation hook: the closed grammar the agent can use ─────────────────

PRIMITIVE_DOCS = """
Trigger condition primitives (closed grammar — agent must pick from these types):

  always_true
    Always evaluates true. Use only for "trade now" triggers with an immediate
    expires_at to fire on the next watcher tick.

  price_above        { "type": "price_above",    "level": <float> }
  price_below        { "type": "price_below",    "level": <float> }
  price_in_range     { "type": "price_in_range", "low": <float>, "high": <float> }
    Live mid price comparison against a fixed level/band.

  m1_close_above     { "type": "m1_close_above", "level": <float> }
  m1_close_below     { "type": "m1_close_below", "level": <float> }
    Most recent CLOSED M1 bar's close vs level.
    ⚠️ Reserved for ENTRY timing (catch a precise sweep-reclaim print) or genuinely
    time-critical defensive exits. M1 is noisy — single-candle wicks, stop hunts,
    and news pops trigger it constantly. DO NOT use m1_close_* for structural
    EXIT invalidation — a 4H/Daily thesis needs at least M15 confirmation.

  m15_close_above    { "type": "m15_close_above", "level": <float> }
  m15_close_below    { "type": "m15_close_below", "level": <float> }
    Most recent CLOSED M15 bar's close vs level. PREFERRED for structural
    exit triggers — 15 minutes of sustained price action against the level
    filters out single-candle noise. Use for invalidating 4H structural setups.

  h1_close_above     { "type": "h1_close_above", "level": <float> }
  h1_close_below     { "type": "h1_close_below", "level": <float> }
    Most recent CLOSED H1 bar's close vs level. Use for invalidating Daily
    structural setups where a full hour of price action is the right resolution.

  m1_is_bullish      { "type": "m1_is_bullish" }
  m1_is_bearish      { "type": "m1_is_bearish" }
    Last M1 bar's close vs open.

  m1_body_pct_above       { "type": "m1_body_pct_above",      "pct": <0..1> }
  m1_lower_wick_above     { "type": "m1_lower_wick_above",    "pct": <0..1> }
  m1_upper_wick_above     { "type": "m1_upper_wick_above",    "pct": <0..1> }
    Last M1 bar shape. body/range, lower-wick/range, upper-wick/range.
    Strong-body bullish bar: body_pct >= 0.55, lower_wick >= 0.10.
    Hammer (sweep-reclaim): body_pct <= 0.40, lower_wick >= 0.55.

  m1_wicked_below_then_reclaimed
    { "type": "m1_wicked_below_then_reclaimed", "level": <float>, "window_bars": <int=15> }
    Within last N M1 bars, at least one bar's LOW pierced below `level` AND
    the most recent M1 close is back above `level`. Textbook SWEEP_RECLAIM_DEMAND.

  m1_wicked_above_then_reclaimed
    { "type": "m1_wicked_above_then_reclaimed", "level": <float>, "window_bars": <int=15> }
    Inverse — SWEEP_RECLAIM_SUPPLY.

  m1_volume_above_avg
    { "type": "m1_volume_above_avg", "ratio": <float=1.5>, "lookback_bars": <int=10> }
    Last M1 bar volume >= ratio × avg of prior N bars. Confirms participation.

  ─── EXIT-only primitives (require an open position; ignored on ENTRY) ─────

  position_hold_hours_above
    { "type": "position_hold_hours_above", "hours": <float> }
    Time-in-trade exit. Use 4.0–5.5 for "if we haven't gotten paid by then,
    something's off." The hard 6h cap is enforced by the watcher itself.

  position_unrealized_pl_below
    { "type": "position_unrealized_pl_below", "threshold": <float> }
    Hard PL floor — close when broker-reported UPL drops below threshold
    (in account currency). Defensive backstop alongside the 3% broker stop.

  position_unrealized_pl_above
    { "type": "position_unrealized_pl_above", "threshold": <float> }
    Take-profit. Use sparingly — the playbook prefers structural exits, but
    can be useful for "lock in $X if we get there."

  position_drawdown_atr_above
    { "type": "position_drawdown_atr_above", "cents": <float> }
    Adverse-move-in-cents exit. Direction-aware: for BUY, fires when
    (entry - current_price) * 100 >= cents. Use when you don't trust the
    broker UPL feed and want a price-only invalidation.

ALL conditions in a trigger must evaluate true (logical AND) for the trigger to fire.
"""
