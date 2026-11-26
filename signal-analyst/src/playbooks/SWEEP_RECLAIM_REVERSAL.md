# SWEEP_RECLAIM_REVERSAL — Discovery Playbook (4H)

## What this setup is

A **liquidity sweep** is when price briefly trades through a well-known swing high or swing low (where stop-loss orders cluster), triggers those stops, and then reverses back inside the prior range. The edge: after the stops are taken, the original supply/demand zone often holds because the "true" participants who weren't stopped out defend the level.

This is a **reversal** setup. Unlike TREND_PULLBACK_EMA or FVG_CONTINUATION, this trades AGAINST the most recent short-term move (the sweep itself).

**Evidence:** Public backtest: 56% average win rate, 1.12R average return per trade. 60–70% with confirmation. Better on 1H-4H than 15m (filters noise). Often occurs at daily/weekly highs/lows.

## Detection rules

**Identify the swept level:**
- A significant 4H swing high (for a bearish sweep) or swing low (for a bullish sweep)
- Level must have been touched ≥ 2 times in the last 30 bars (confirming it's a watched level)
- Level must be within the last 50 bars (not ancient)

**Sweep event (within the last 1-3 bars):**
- Price pierced the level by ≥ 0.3 ATR (meaningful breach, not a wick-touch)
- The breach happened in a single 4H bar or two consecutive bars
- The high-water mark of the sweep is now visible

**Reclaim trigger (the entry signal):**
- Subsequent 4H bar closes BACK INSIDE the prior range (below the swept high, above the swept low)
- For a bullish sweep-reclaim (price swept a low, reclaimed going up): reclaim bar.close > swept_level
- The reclaim happens within 3 bars of the breach (faster = stronger)

**Context filters:**
- 4H ADX between 15 and 30 (need room to mean-revert; avoid blowout trends > 30 where reversals keep failing)
- The sweep should not coincide with a scheduled high-impact news release (binary-event sweeps are driven by the news, not the liquidity)

## Quality bar — this setup is HIGH quality when

- The swept level aligns with a 1D swing extreme (high-confluence liquidity)
- Reclaim bar is a hammer/pin bar with wick ≥ 50% of bar range (classic rejection)
- Volume spike on sweep bar ≥ 2× 20-bar average (large participation in stop run)
- Reclaim bar closes strongly (close in top third for bullish, bottom third for bearish)
- The swept level was the HIGH of the last 20 bars (HH) or the LOW of the last 20 bars (LL) — fresh extreme
- 1D and 4H EMA50s are close to the reclaim level (adds structural support/resistance)

## Quality bar — this setup is LOW quality when

- Sweep bar was doji-like (small body despite big wick) — no real buying/selling pressure
- 4H ADX > 30 (strong trend is unlikely to reverse on a single sweep)
- Reclaim took 4+ bars (slow reclaim = weak conviction)
- The swept level was tested only once before (not a proven liquidity level)

## Known failure modes

1. **Sweep-then-continue.** The sweep is actually a real breakout; the "reclaim" is a retest failure and price continues in the breakout direction. Mitigation: look for reclaim bar closing INSIDE the range, not just back at the level.
2. **Lower high after sweep.** Price reclaims but fails to make a new swing extreme on the reclaim side within 3 bars. Mitigation: stop above/below the sweep wick extreme, no trailing until new structure forms.
3. **News-caused sweep.** The sweep coincides with CPI/NFP/EIA release — the move was news, the reclaim is a normal retrace, doesn't mean reversal. Mitigation: skip sweeps within 30 min of scheduled high-impact events.
4. **Sweep during thin-liquidity hours.** Asian session sweeps often reverse as London opens — looks like the pattern but is just session change. Mitigation: weight sweeps during London/NY overlap more heavily.

## Entry / Stop / Target

- **Entry:** close of the reclaim bar
- **Stop:** 0.3 ATR beyond the sweep extreme (for bullish: swept_low - 0.3 × ATR14)
- **Target:** midpoint of the prior range minimum, 1.5R floor; ideally 2R aimed at the opposite range boundary

## Red flags

- 4H ADX > 30 (too trending for reversal)
- Scheduled high-impact event within 60 min of the sweep timestamp
- Reclaim took > 3 bars
- Swept level was a fresh level (touched only once before)
- No volume spike on sweep bar (institutional participation unconfirmed)
- Opposing direction AGAINST the weekly trend with weekly ADX > 25

## Decision heuristic

If sweep breach ≥ 0.3 ATR, reclaim within 3 bars, volume spike, 4H ADX 15-30, no scheduled news → propose TRADE.
If reclaim is sluggish or breach is marginal → PASS (don't force reversals).
Confluence with weekly S/R level or session timing → higher confidence (0.65–0.75).

## One-line summary

*"Wait for a stop-run through a well-watched 4H high/low, confirmed by a strong reclaim candle — trade the reversal in the OPPOSITE direction of the sweep."*
