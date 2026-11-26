# SWEEP_RECLAIM — Event Playbook

## What TradeLab detected

A stop-hunt pattern: price briefly exceeded a structural swing level, then closed back on the original side. Rules:

**SHORT (bearish sweep of swing high):**
- `high[i] > last_swing_high_price[i]` (swept above)
- `close[i] < last_swing_high_price[i]` (but closed back below)

**LONG (bullish sweep of swing low):**
- `low[i] < last_swing_low_price[i]` (swept below)
- `close[i] > last_swing_low_price[i]` (closed back above)

Meta: `sweep_depth = (high - swing_high) / ATR` (short) or `(swing_low - low) / ATR` (long).

## What this pattern is

A **liquidity sweep** — the classic institutional stop-hunt reversal. Retail stop-loss orders cluster just above swing highs and just below swing lows. Larger players push price through those levels to trigger those stops, absorb the liquidity, then reverse the market.

The "reclaim" (closing back inside the prior range) is the key: it differentiates a sweep + reversal (this pattern) from a break + continuation (not this pattern). Without the reclaim, it's not a sweep.

## Quality criteria — HIGH quality signals

1. **Fast rejection.** The entire sweep + reclaim happens within a single candle or within 1–2 bars. Slow sweeps (price sits above the high for hours before returning) are weaker.
2. **Meaningful sweep depth.** `sweep_depth` ≥ 0.3 ATR. A deep sweep means significant stop orders were cleared; a shallow sweep (< 0.15 ATR) is just noise.
3. **Strong reclaim candle.** Close is not just barely back inside — ideally in the lower third (for short sweep of high) or upper third (for long sweep of low) of the candle range.
4. **Confluence with significant level.** The swept level is a well-respected prior high/low on the current TF or a higher TF (daily swing, weekly high, etc.). Sweeps of recent minor swings are weaker.
5. **Engulfing or pin-bar structure.** The reclaim candle has a strong bearish (for shorts) or bullish (for longs) body, ideally engulfing the prior candle.
6. **No immediate re-sweep.** The next 1–2 candles do NOT retest the extreme — that indicates absorption was successful.

## Failure modes — LOW quality signals

1. **Sweep without reclaim.** The detector requires close back inside, but be wary: on the very next candle, if price pushes past the sweep high/low again, that's continuation, not reversal. Watch for "sweep, reclaim, re-break" = failed reversal.
2. **Shallow sweep.** `sweep_depth < 0.15 ATR` — there weren't enough stops run to motivate a real reversal.
3. **Weak reclaim candle.** Close barely back inside, small body — low conviction from the other side. Often resolves in the sweep direction.
4. **Trending market overrules.** In strong trends (ADX > 30 in the sweep direction), what looks like a sweep is usually just a pullback before continuation. Fading a strong trend on a single sweep is high-risk.
5. **Low volume** (where observable). Institutional sweeps show volume spikes; low-volume sweeps are retail noise.
6. **Sweep of insignificant level.** A minor intraday high that was only hours old is not the same as sweeping a daily or weekly swing.

## Red flags for the agent

- `sweep_depth < 0.15 ATR` (shallow)
- ADX > 30 and trend is in the sweep direction (fading a strong trend)
- The swept level was a minor swing, not a significant structure
- Most recent 2–3 candles show price already pushing past the swept level (re-break in progress)
- No news/data release that would cause institutional re-positioning (sweeps often happen *after* news when smart money takes the other side of overreactions)

## Green flags for the agent

- `sweep_depth` 0.3–0.8 ATR (meaningful but not parabolic)
- Reclaim candle has a strong body (close in lower/upper third)
- Swept level is a significant prior swing (daily/4H swing, round number, or known horizontal)
- ADX is low-to-moderate (20–30) — trending but not explosive
- Confluence with 4H structure — e.g. the sweep sets up a 4H ChoCh

## Decision heuristic

This is one of the highest-quality event types *when clean*. But it's also one of the most-faked patterns — genuine institutional sweeps are powerful; shallow retail stop-hunts look similar but fail.

- Deep sweep + strong reclaim + significant level + moderate ADX → **ALLOW with high confidence.** Textbook smart-money reversal.
- Shallow sweep OR weak reclaim OR strong counter-trend → **BLOCK**, calling out the specific quality failure.
- Ambiguous → **ALLOW with low confidence.** The ML's classification has already done some of this filtering.
- **Default is ALLOW.**

## Reference

Key distinction: **rejection vs acceptance** of the swept level.
- **Rejection** (close back inside, follow-through in reversal direction) = reversal (this pattern).
- **Acceptance** (close back inside, but next candles push past again) = continuation — the sweep was a pullback, not a reversal.
