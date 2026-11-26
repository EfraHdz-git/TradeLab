# FVG_CONTINUATION — Discovery Playbook (4H)

## What this setup is

A Fair Value Gap (FVG) is a 3-candle imbalance: on a bullish FVG the THIRD candle's **low** is strictly **higher** than the FIRST candle's **high**, creating an untouched price range in the middle that the market tends to return to. On a bearish FVG the THIRD candle's high is below the FIRST candle's low.

This playbook trades the **retest of an FVG in the direction of an established trend** — the edge comes from price mean-reverting to fill the gap, then continuing in the trend.

**Evidence:** Roughly 60–70% of FVGs are revisited. 4H and 1D are the timeframes with the cleanest FVGs according to published sources. Not as rigorously backtested as TREND_PULLBACK_EMA but theoretically sound and widely used by institutional-flow traders.

**Not a reversal trade.** This playbook REQUIRES trend alignment — FVGs against the trend are ignored.

## Detection rules

**FVG formation (all on 4H):**
- Identify the 3-candle sequence ending 2–30 bars ago where:
  - Bullish FVG: `bar[i+2].low > bar[i].high` (gap exists between bar 1 and bar 3)
  - Bearish FVG: `bar[i+2].high < bar[i].low`
- The MIDDLE candle (bar[i+1]) is typically a strong displacement candle (body ≥ 60% of range)
- Gap height ≥ 0.3 ATR (smaller gaps are noise)
- Gap has NOT been fully filled by subsequent price action (gap still has unfilled area)

**Trend alignment (required):**
- 4H trend in SAME direction as the FVG (bullish FVG → EMA9>21>50 uptrend)
- 1D EMA stack aligned with signal direction
- 1D ADX ≥ 18

**Retest trigger (the entry signal):**
- Current 4H bar's low (bullish) or high (bearish) is INSIDE the FVG zone
- Current bar closes back OUTSIDE the FVG zone, in the trend direction
- Specifically: for bullish FVG, trigger bar.low ≤ FVG top AND trigger bar.close > FVG top

**Freshness:**
- FVG is UNMITIGATED: price has not previously touched the FVG zone after formation
- If the FVG was already partially mitigated, this is a lower-quality setup

## Quality bar — this setup is HIGH quality when

- FVG formed from a clear BOS (break of structure) — the displacement candle broke a prior swing
- Trigger bar is a hammer/pin bar (long rejection wick into the FVG) — shows the fill was rejected
- Volume on trigger bar ≥ 1.2× 20-bar average
- 4H ADX ≥ 22 with ADX rising over the last 3 bars
- FVG lines up with a 1D EMA (e.g. bullish FVG zone overlaps 1D EMA21) — multi-TF confluence
- London or London/NY overlap session

## Quality bar — this setup is LOW quality when

- FVG older than 30 bars (5 days on 4H) — stale, markets have moved on
- FVG is smaller than 0.5 ATR (gap too small to matter statistically)
- 4H ADX < 20 — FVG in ranging conditions becomes noise
- Price is already extended > 2 ATR past the trend-side EMA50 at time of retest

## Known failure modes

1. **FVG within a reversal.** The FVG formed at the exhaustion of a move, and the "retest" is actually the continuation of the reversal. Mitigation: 1D ADX rising requirement + 1D trend alignment.
2. **Double-tap then break.** Price touches the FVG, bounces weakly, then comes back and blows through. Mitigation: stop placed well beyond the FVG origin boundary, not at the touch.
3. **News-driven FVG.** The displacement candle that formed the FVG was a news spike — the gap has no structural meaning. Mitigation: skip FVGs that formed at well-known news timestamps.
4. **Over-mitigation.** If price has already partially filled the FVG in prior action, treat as lower quality — the edge decays with each touch.

## Entry / Stop / Target

- **Entry:** close of trigger 4H bar
- **Stop:** 0.3 ATR beyond the FVG's origin boundary (for bullish: FVG_BOTTOM − 0.3 × ATR14)
- **Target:** 1.5R OR the next 4H structural high/low in the trend direction, whichever is closer

## Red flags

- 1D trend not aligned with FVG direction
- FVG formed during a major news event (check if timestamp aligns with EIA/NFP/etc.)
- Already-mitigated FVG (any prior touch)
- 4H ADX < 18
- Price extended > 2 ATR past EMA50 at time of retest
- Upcoming binary event within expected 4–24h holding window

## Decision heuristic

If FVG is unmitigated, 1D aligned, 4H ADX ≥ 20, AND trigger shows close outside the gap in trend direction → propose TRADE.
If any of the above missing → PASS.
If quality boosters present (BOS origin, confluence EMA, volume spike) → higher confidence 0.65–0.75.

## One-line summary

*"Find an unfilled 4H gap IN the direction of the daily trend; enter when price comes back to touch it and bounces."*
