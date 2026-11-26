# EMA21_BOUNCE — Event Playbook

## What TradeLab detected

Same mechanics as EMA9_BOUNCE but against the 21-period EMA. Exact rules:

**LONG:** `low <= EMA21` AND `close > EMA21` AND `abs(close - EMA21)/ATR < 0.5` AND `EMA21[i] > EMA21[i-1]` AND close in upper half of candle.

**SHORT:** mirror with EMA21 sloping DOWN.

Meta: `touch_depth`, `ema_slope_atr` for the 21 EMA specifically.

## What this pattern is

A pullback to the 21 EMA inside a sustained trend. The 21 EMA is the "value zone" for most trend-following systems — many professional strategies only buy pullbacks to the 21 and ignore 9 EMA touches as too noisy. A 21 bounce means the trend has pulled back *deep enough to matter* without losing structure.

This is generally a **higher-quality** pattern than EMA9_BOUNCE — deeper pullback means weaker hands have been shaken out and the rejection carries more information.

## Quality criteria — HIGH quality signals

1. **ADX > 22–25.** Slightly more forgiving than EMA9 because the pullback is deeper and the signal more robust, but chop still kills it.
2. **Price did not break below the 50 EMA first.** If the pullback went through the 50 and came back, the structure is fragile.
3. **Clean stack alignment.** EMA9 > EMA21 > EMA50 for longs. If the 9 has crossed *under* the 21 while price was pulling back, this is more of an early reversal attempt than a pullback.
4. **Confluence with a horizontal level.** 21 EMA + prior swing high/low + round number is a high-probability confluence zone.
5. **Rejection wick visible.** `touch_depth` 0.3–0.6 ATR is ideal.

## Failure modes — LOW quality signals

1. **Chop.** ADX < 20 — a 21 bounce in chop is just price ping-ponging between ranges.
2. **Counter-HTF.** Same as EMA9 — 1H setup is fine but 4H/1D is going the other way.
3. **Price closed below the 21 on prior candles.** The bounce is actually a *reclaim* of the 21 after a break, which is a different (and weaker) pattern.
4. **EMA9 below EMA21 for a long signal (or above for a short).** This is a broken stack. The detector still fires because `close > EMA21` and EMA21 is rising, but the micro-structure is bearish.
5. **Deep pullback that broke the prior swing low (for long).** The trend is technically over — this bounce is counter-trend.

## Red flags for the agent

- EMA stack is broken (9 and 21 crossed, or 21 and 50 crossed)
- ADX < 20
- `get_higher_tf_summary` shows 4H stack disagreeing
- This is the 3rd+ test of the 21 — price is likely to break through
- Pullback extended well below (for long) or above (for short) the 21 before closing back — deep wick suggests struggle

## Green flags for the agent

- EMA stack cleanly aligned (9 > 21 > 50 for longs; reverse for shorts)
- ADX 22+, rising
- HTF aligned
- First clean touch of the 21 after a fresh swing
- Confluence: horizontal level, prior swing point, or significant round number at the EMA21 price

## Decision heuristic

- Well-aligned EMA stack + ADX > 22 + HTF aligned → **ALLOW with moderate-to-high confidence.**
- Mixed signals on stack, ADX marginal → **ALLOW with low confidence.** Let the ML's call stand; add specific observations.
- Broken stack or strong HTF disagreement → **BLOCK** with the specific structural reason named.
- **Default is ALLOW.**
