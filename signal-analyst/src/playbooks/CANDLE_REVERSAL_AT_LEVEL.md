# CANDLE_REVERSAL_AT_LEVEL — Discovery Playbook (4H)

## What this setup is

A single-candle reversal pattern (hammer, shooting star, bullish/bearish engulfing, pin bar) that prints **at a known support or resistance level** with volume and momentum confirmation. The edge comes from **confluence**: single candle patterns alone have weak edge, but when they form exactly at pre-existing structure with volume spike + momentum extreme, the signal becomes meaningful.

**Evidence:** Bearish engulfing standalone backtest: 274 trades, Profit Factor 2.7, avg +0.57% per trade — but ONLY reliable on daily TF with confluence. On 4H the isolated pattern has thin edge, which is why this playbook REQUIRES three-factor confluence.

**Critical rule:** Single-candle patterns without confluence are NOT tradable on 4H. This playbook is defined by its strict confluence requirements.

## Detection rules — ALL three factors must hold

### Factor 1 — The candle pattern itself (one of):

**Hammer (bullish):**
- Lower wick ≥ 2× body length
- Upper wick ≤ 25% of body length
- Body in upper third of bar range
- Close > open (bullish body) preferred but not required if other factors are strong

**Shooting star (bearish):**
- Upper wick ≥ 2× body length
- Lower wick ≤ 25% of body length
- Body in lower third of bar range
- Close < open preferred

**Bullish engulfing:**
- Prior bar is bearish (close < open)
- Current bar is bullish (close > open)
- Current bar body fully engulfs prior bar body (current.open ≤ prior.close AND current.close ≥ prior.open)
- Current bar body ≥ 1.2× prior bar body

**Bearish engulfing:**
- Mirror of above, prior bullish, current bearish, engulfs.

**Pin bar:**
- Rejection wick ≥ 2.5× body
- Wick direction opposite to the intended trade direction

### Factor 2 — Price is AT a known S/R level:

- Current bar's wick extreme (the rejection side) is within 0.3 × ATR14 of a detected S/R level
- Level must come from `detect_support_resistance` with ≥ 2 prior touches
- Level must be within the last 60 bars (not ancient)

### Factor 3 — Momentum / volume confirmation (at least ONE):

- Volume on the reversal bar ≥ 1.5× 20-bar average, OR
- RSI14 at signal-TF reading extreme: < 30 (long signal) or > 70 (short signal), OR
- ADX14 falling for the last 3 bars (trend losing steam) while a counter-trend pattern prints

## Quality bar — HIGH quality when

- TWO of the three confirmation factors hit (e.g. volume spike AND RSI extreme)
- S/R level also aligns with a 1D EMA (e.g. 1D EMA21 at the same price) — multi-TF confluence
- Pattern is an ENGULFING (strongest single-bar pattern per the 2.7 profit-factor data) rather than a hammer
- Signal fires during London or London/NY overlap session
- Prior trend was ≥ 10 bars in the opposing direction (clean reversal setup, not reversal of a chop)

## Quality bar — LOW quality when

- S/R level is only touched once prior — fresh level is less reliable
- Pattern forms mid-range (not at a level) — skip entirely (doesn't meet detection)
- Body is indecisive (< 25% of bar range) — weak commitment
- No volume confirmation AND RSI not extreme AND ADX not falling — no momentum support

## Known failure modes

1. **False reversal in strong trend.** A hammer at trend-side EMA in a strong uptrend (ADX > 30) often fails — the trend just resumes. Mitigation: require counter-context (RSI extreme or ADX falling).
2. **Level not actually respected.** The "level" you detected was a noise peak, not a real structural point. Mitigation: require ≥ 2 prior touches of the level.
3. **Pattern-within-pattern fakeout.** The pattern prints but the NEXT bar engulfs it and continues in the original direction. This is how badly-timed reversal trades blow up. Mitigation: stop placement tight enough that one bar against doesn't blow the trade.
4. **News-driven pattern.** The reversal pattern is entirely a news spike — no structural meaning. Mitigation: skip if within 30 min of scheduled high-impact release.

## Entry / Stop / Target

- **Entry:** close of the reversal bar
- **Stop:** 0.3 ATR beyond the reversal bar's wick extreme (for hammer long: hammer_low − 0.3 × ATR14)
- **Target:** 1.5R floor. If a clear opposing S/R level exists within 2-3R, target that.

## Red flags

- ADX > 30 in the pre-pattern trend direction (trend too strong to reverse on single bar)
- S/R level touched only once before
- Confirmation factor missing (no volume spike AND RSI not extreme AND ADX not falling)
- Scheduled news event within 60 min of bar close
- Body < 25% of bar range on the reversal candle
- 1D trend continues in the pre-reversal direction with strong ADX

## Decision heuristic

If pattern hits AND at level (≥ 2 touches) AND at least ONE confirmation factor → propose TRADE.
If ANY of the three factors missing → PASS.
If two+ confirmations (volume AND RSI, or volume AND ADX falling, etc.) → higher confidence 0.65–0.75.
If ALL three confirmations AND HTF confluence → confidence 0.75+.

## One-line summary

*"Hammer/engulfing at a well-tested 4H level, with volume or RSI extreme confirming — take it only when the level has been honored before."*
