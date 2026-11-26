# EMA9_BOUNCE — Event Playbook

## What TradeLab detected

A price rejection off the 9-period EMA in the direction of its slope. Exact rules:

**LONG (bullish bounce):**
- `low[i] <= EMA9[i]` (low pierced the EMA)
- `close[i] > EMA9[i]` (close recovered above)
- `abs(close[i] - EMA9[i]) / ATR < 0.5` (close is near the EMA, not extended)
- `EMA9[i] - EMA9[i-1] > 0` (EMA is sloping UP)
- `close[i] >= low[i] + 0.5 * candle_range` (close in upper half of candle)

**SHORT (bearish bounce):** mirror of the above with EMA sloping DOWN.

Meta emitted: `touch_depth = (EMA - low) / ATR` (long) or `(high - EMA) / ATR` (short), and `ema_slope_atr = slope / ATR`.

## What this pattern is

Classic trend-continuation pullback. The 9 EMA is a fast, reactive line that acts as dynamic support/resistance in a trending market. A bounce off it is the market catching its breath inside a trend — not reversing. In discretionary trader speak: "the trend took a breath on the 9, buyers stepped in, we're going again."

## Quality criteria — HIGH quality signals

1. **ADX > 25.** This is the dominant filter. On strong trends the 9 EMA is a reliable step function; below ADX 20 it's noise. ADX 18–25 is a gray zone — quality depends on the rest.
2. **First tap after a fresh swing.** The first test of the 9 after a new swing high/low is far higher quality than the fifth test — repeated tests indicate absorption, not trend continuation.
3. **Clean rejection wick.** `touch_depth` between 0.2 and 0.5 ATR is ideal — deeper wick without break = strong rejection. Shallow touch (< 0.1 ATR) = price never really pulled back, lower-conviction continuation.
4. **Higher timeframe alignment.** If 4H EMA stack agrees with the 1H direction, quality is much higher. 4H against = counter-trend bounce (usually fails).
5. **EMA slope is meaningful.** `ema_slope_atr` > 0.1 (flat EMA is a chop signal).
6. **Clean candle body.** Close in the upper (long) / lower (short) third of the range — not just over the halfway mark.

## Failure modes — LOW quality signals

1. **Chop / consolidation.** ADX < 20, price oscillates back and forth across the 9 — every bounce is just whipsaw noise. Classic failure.
2. **Overextended from mean.** Price is already 1.5+ ATR from the 21/50 EMAs before the bounce — trend is exhausted, the bounce will be the last one before reversal.
3. **Third+ touch.** Each retest of the 9 weakens the level. By the fourth tap, price usually breaks through it.
4. **Counter-HTF.** 1H looks bullish (9 sloping up) but 4H/1D is clearly bearish — the higher TF will reassert itself, often violently.
5. **Bounce into a major level.** Long bounce right under significant resistance / short bounce right above major support = the higher-impact level will win.

## Red flags for the agent

- ADX reported is < 20 on the signal's timeframe
- Recent losing streak on this instrument with the same event type (from `get_recent_trade_outcomes`)
- 4H `get_higher_tf_summary` disagrees with signal direction
- Price is within 0.3 ATR of a known horizontal level in the *opposite* direction
- Event fires multiple times in the same session (the detector's DEDUP_WINDOW is only 2 bars)

## Green flags for the agent

- ADX ≥ 25 on the signal timeframe, and rising
- Fresh swing — the last significant swing high (long) or swing low (short) is recent, within ~5-10 bars
- 4H and 1D EMA stacks aligned with signal direction
- `touch_depth` around 0.3–0.5 ATR (clean reject)
- Body ratio in the payload's indicator snapshot is strong (close far from open toward the bounce direction)
- No major news within the expected holding window (`expected_holding_minutes`)

## Decision heuristic

- If ADX ≥ 25, HTF aligned, first-tap, no news conflict → **ALLOW with high confidence.** Textbook setup.
- If ADX 20–25, HTF mixed, second/third tap → **ALLOW with low confidence.** ML already accounts for marginal setups; don't second-guess without a specific red flag.
- If ADX < 20, or HTF strongly disagrees, or overextended → **BLOCK.** Articulate the specific filter that's failing.
- **Default is ALLOW.** Only flip to BLOCK when you can name a concrete failure mode.
