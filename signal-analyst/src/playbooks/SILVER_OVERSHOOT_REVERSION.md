# SILVER_OVERSHOOT_REVERSION — Discovery Playbook

## What this setup is

A **mean-reversion** entry on SILVER when it has overshot gold's percentage move. Silver typically moves 1.0–1.3× gold's % move on H1. When the beta (silver % move ÷ gold % move over a 24-bar window) exceeds 1.5×, silver is extended relative to its precious-metal driver. If gold has already mean-reverted while silver hasn't, fade silver back toward gold-implied price. The edge: silver overshoots both ways and snaps back to gold.

## Detection rules (signal TF = H1)

- Compute silver % change vs gold % change over the last 24 H1 bars
- Beta = (silver % change) ÷ (gold % change), with sign preserved
- |Beta| > 1.5× (silver overshooting gold)
- Silver currently at an H4 level OR a $0.50 round number ($25.00, $25.50, $26.00…)
- Gold has already shown a reversal candle on H1 within the last 1–3 bars (gold turned first; silver lags)
- Silver RSI(14) on H1 > 75 (long fade = short) or < 25 (short fade = long)
- Volume spike on the silver overshoot bar (> 1.4× 20-bar SMA)

## Quality bar — HIGH quality when

- Beta > 1.8× (clear overshoot, not borderline)
- Gold's reversal candle is decisive (engulfing or strong-bodied close)
- Silver level is at a multi-test HTF zone
- Industrial-metals (copper) NOT confirming silver's move (so the divergence is precious-metals, not industrial)
- DXY at its own opposing extreme

## Quality bar — LOW quality when

- Beta 1.5×–1.7× (borderline; silver may continue overshooting before reverting)
- Macro shift driving the beta blowout (industrial demand surge, "silver squeeze" narrative)
- Gold still extending in the silver-overshoot direction (gold hasn't turned yet)
- Asian session (thin liquidity, low signal)

## Known failure modes

1. **Structural beta change.** Silver squeeze, industrial demand surge, supply disruption — beta blowout is the new regime, not mean-reverting.
2. **Premature entry.** Silver overshooting at H1 doesn't always pause — wait for a confirmed H1 reversal candle, not just the beta reading.
3. **Gold not actually turning.** If gold's reversal candle was weak (body < 40% range), silver's lag may not produce a real revert — gold resumes trend and silver follows.
4. **Counter-trend at session boundary.** Trade fired in Asian session has thin book; silver wick rejects without follow-through.

## Entry / Stop / Target

- **Entry:** close of the silver reversal candle (engulfing or pin) at the H4 level
- **Stop:** 0.5 ATR beyond the wick extreme
- **Target:** beta-implied move toward 1.0× (silver retraces toward gold-implied price). Min 1.8R.

## Red flags

- Beta blowout driven by industrial-metals story (copper running same direction as silver)
- Gold's "reversal" candle is a weak doji or thin body
- Silver squeeze / WallStreetBets narrative active
- Asian session

## One-line summary

*"When silver's H1 beta to gold exceeds 1.5× and gold has turned first, fade silver back toward gold-implied price at an H4 level — but verify the divergence is precious-metals-driven, not industrial."*
