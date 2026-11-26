# GOLD_HTF_LEVEL_MEAN_REVERSION — Discovery Playbook

## What this setup is

A **mean-reversion** entry on GOLD at multi-test HTF levels. Gold reverts hard at well-defended structural levels — particularly round numbers ($1900, $1950, $2000, $2050) and 50-dollar increments. The 3rd or 4th test of such a level often produces a clean rejection. The edge: gold's tendency to respect HTF structure when the macro driver (DXY, real yields) is also at an extreme.

## Detection rules (signal TF = H1)

- Price reaches an HTF level (H4 or D1 swing) with ≥ 3 prior touches in the last 30 days, ideally a round number
- Round-number proximity: within $5 of a $50 increment, OR within $2 of a $25 increment
- Current H1 bar prints a rejection candle: pin bar (wick ≥ 2× body, body in upper/lower 1/3), bullish/bearish engulfing, or doji with long wick
- RSI(14) on H4 > 70 (resistance test = short setup) or < 30 (support test = long setup)
- DXY at its own opposing structural extreme (DXY high → gold reversal up at support; DXY low → gold reversal down at resistance)

## Quality bar — HIGH quality when

- 3rd or 4th test of the level (5th+ tests often break)
- Pin bar wick > 2.5× body (clean rejection, not weak doji)
- Volume profile shows rejection on H1: long wick, body < 40% of range
- DXY moved > 0.5% from its session open in the opposing direction
- Real yields (10Y TIPS) confirming gold's reversal

## Quality bar — LOW quality when

- 5th+ touch of the level — eventually breaks
- News-driven approach (NFP, CPI, FOMC) — testing intent is breakout, not test
- DXY moving with gold (correlation broken — macro driver aligned with gold's direction → no fade)
- Body > 50% of bar range (not really a rejection, just a strong continuation)

## Known failure modes

1. **Late-test breakdown.** 5th or 6th test of the same level = exhaustion of buyers/sellers; level breaks. Count touches carefully.
2. **News-driven test.** Approach during NFP/CPI release — fundamental flow overrides technical level.
3. **Macro driver aligned.** DXY breaking down hard while gold tests resistance = real upside breakout, not fade.
4. **Wide rejection wick on low volume.** Wick is real but not institutional; price re-tests within 1–2 bars and breaks.

## Entry / Stop / Target

- **Entry:** close of the rejection bar
- **Stop:** 0.5 ATR beyond the level (gold tends to overshoot before reverting)
- **Target:** mean of prior range / midpoint of the consolidation pattern; secondary = opposite side of range. Min 1.5R.

## Red flags

- 5th+ touch of the level
- Major USD news (NFP, CPI, FOMC) within 2 hours
- DXY moving in the same direction as gold (correlation broken)
- Real yields making fresh extreme in gold's direction

## One-line summary

*"Fade gold at multi-test HTF levels with round-number confluence and DXY at an opposing extreme — but skip the 5th+ touch and any news-driven approach."*
