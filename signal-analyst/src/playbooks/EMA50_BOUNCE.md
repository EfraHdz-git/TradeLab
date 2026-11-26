# EMA50_BOUNCE — Event Playbook

## What TradeLab detected

Same mechanics as EMA9/EMA21 but against the 50-period EMA. Rules:

**LONG:** `low <= EMA50` AND `close > EMA50` AND `abs(close - EMA50)/ATR < 0.5` AND `EMA50[i] > EMA50[i-1]` AND close in upper half of candle.

**SHORT:** mirror.

Meta: `touch_depth`, `ema_slope_atr` for the 50 EMA.

## What this pattern is

A deep pullback to the 50 EMA within a sustained trend — the **rarest** of the three EMA bounces (≈8% of signals) and usually the highest quality when it actually fires. Hitting the 50 means the trend has had a meaningful correction, shaking out most traders, and institutional buyers/sellers typically defend this level in trending instruments.

The 50 EMA is a well-known institutional level — many asset managers and trend-following funds reference it explicitly for position management.

## Quality criteria — HIGH quality signals

1. **ADX > 22 BUT NOT OVER 40.** Strong trend is good; a parabolic trend (ADX > 40) means the 50 bounce is likely the *last* bounce before a major correction.
2. **Stack intact after the touch.** After this bar closes, is EMA9 still above EMA21 still above EMA50 (for longs)? If the 9 and 21 have *crossed* during the pullback, the bounce is suspect.
3. **First touch of the 50 in this trend leg.** If price has already tested the 50 multiple times in recent weeks, each retest weakens it.
4. **Confluence with significant levels.** The 50 EMA + a daily/weekly S/R level + round number is a very high-probability zone.
5. **Rejection wick is strong.** `touch_depth` 0.3–0.7 ATR (a pierce + close back) — shallow touches (< 0.2 ATR) means price didn't really test the level.

## Failure modes — LOW quality signals

1. **The EMA50 is effectively flat.** `ema_slope_atr` near zero — the "trend" is really a range and this bounce is just noise at the middle of the range.
2. **Recent BOS in the opposite direction.** If the 1H or 4H structure has already broken against the signal direction, the EMA50 bounce is counter-trend on the higher timeframe and usually fails.
3. **Extreme ADX (> 40).** Parabolic trends exhaust. A bounce off the 50 in a parabolic move is often the last gasp.
4. **Pullback that broke the prior swing high/low.** The BOS has happened against the trend — bounce is fighting a fresh break.
5. **Weakening volume on the approach.** (Hard to verify on CFDs but check futures data if available.)

## Red flags for the agent

- 4H structure has a fresh BOS against signal direction
- EMA9 and EMA21 have crossed during the pullback (broken stack)
- `ema_slope_atr` is near zero — flat 50 = range, not trend
- Multiple prior tests of this 50 level in the last 20–30 bars
- ADX > 40 — exhausted trend territory

## Green flags for the agent

- ADX 22–35 (sweet spot — trending but not parabolic)
- HTF trend agrees with signal direction
- Price approaches the 50 for the first time in this leg
- Clean rejection wick with close in upper/lower third of candle
- Confluence with a known horizontal support/resistance

## Decision heuristic

This is the most infrequent but typically most respected bounce. Default bias toward ALLOW with moderate confidence unless you see a structural break (BOS against direction, broken stack) or parabolic exhaustion (ADX > 40). When it's clean, it's one of the highest-quality setups this system produces.

- Clean stack, HTF aligned, ADX 22–35, first touch → **ALLOW with high confidence.**
- Broken stack or ADX > 40 → **BLOCK** and state the structural concern.
- Ambiguous → **ALLOW with low confidence**, note the mixed picture.
