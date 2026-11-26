# STORAGE_REPORT_RECLAIM_FADE — Discovery Playbook

## What this setup is

A **fade-the-news** entry on NATURALGAS following the EIA Weekly Natural Gas Storage Report (released Thursdays at 14:30 UTC). The release prints a wide-range bar that breaks a prior structural level on the news surprise; within 1–3 H1 bars price reverses and reclaims the broken level. The edge: most storage surprises are noise within a typical week's range — the initial spike overshoots and mean-reverts as positioning rebalances.

**Only valid Thursdays 14:30 UTC – 17:00 UTC.** Outside that window, do not propose this setup.

## Detection rules (signal TF = H1)

- The 14:30 UTC H1 bar (or 15:00 UTC if data lags) printed a range > 2.5× the prior 20-bar ATR
- That bar broke a clearly visible HTF level: 1D swing high/low, prior week H/L, or psychological round number ($2.50, $3.00, $3.50)
- Within the next 1–3 H1 bars, price prints a reversal candle (engulfing, pin bar, or strong opposing close) AND closes back through the broken level by ≥ 25% of the level's distance from the bar's open
- The reclaim bar's body must be > 50% of its total range (decisive close, not a wick)
- The surprise direction conflicts with the HTF trend (HTF-aligned reclaim is highest probability)

## Quality bar — HIGH quality when

- Storage surprise vs consensus < 15 Bcf (small surprises fade; large surprises trend)
- Reclaim bar volume > 1.4× 20-bar SMA (real positioning unwind, not thin chop)
- The reclaimed level had ≥ 2 prior touches before the news (well-defended)
- No active weather-model surprise the same morning (06z / 12z run change)
- 4H structure was already pointing the reclaim direction before the print

## Quality bar — LOW quality when

- Storage surprise > 25 Bcf (large surprises tend to trend multi-day, not fade)
- Reclaim coincides with a weather narrative shift in the same direction as the news
- Pre-weekend Thursday afternoon (thin liquidity, gap risk into Friday close)
- Reclaim bar has body < 40% of range (low conviction)

## Known failure modes

1. **Real fundamental surprise.** Storage > 25 Bcf miss vs consensus that genuinely repriges the curve — fade trades stop out as the move continues.
2. **Weather + storage stacking.** Bearish storage + bullish weather pivot = the bullish weather trade dominates; reclaim fails.
3. **Dead-cat bounce.** First reversal is shallow; price makes a second leg in the news direction within 4 H1 bars. Mitigation: require body > 50% on reclaim bar.

## Entry / Stop / Target

- **Entry:** close of the reclaim bar
- **Stop:** beyond the impulse-bar (14:30 UTC) extreme + 0.3 ATR
- **Target:** pre-news H1 close (full retrace); partial at 1.0R

## Red flags

- Surprise > 25 Bcf vs consensus
- Reclaim against HTF trend (counter-HTF reclaims have lower hit rate)
- Friday session imminent and trade would hold across weekend
- Power-burn / production news contradicts the reclaim direction

## One-line summary

*"After the Thursday EIA storage spike, fade the move when price closes back through the level that broke — but only if the surprise was modest and structurally aligned with HTF."*
