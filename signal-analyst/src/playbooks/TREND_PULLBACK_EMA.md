# TREND_PULLBACK_EMA — Discovery Playbook (4H)

## What this setup is

A trend-continuation entry taken when price pulls back into a dynamic support/resistance zone formed by the EMA21 and EMA50 during an established trend. The edge comes from **entering in the direction of the dominant trend at a point of temporary weakness** rather than chasing breakouts.

**Evidence:** Public backtest on XAUUSD 4H — Sharpe 0.89, Profit Factor 1.64, Win Rate 55.43% over 5 years, max drawdown 5.81%. Commodity-specific. Strongest-validated setup in the discovery catalog.

## Detection rules (must all hold on the 4H timeframe)

**Trend alignment (required on 4H):**
- Long: EMA9 > EMA21 > EMA50 AND price has traded above EMA50 for ≥ 15 bars (≥ 60 hours continuously)
- Short: EMA9 < EMA21 < EMA50 AND price has traded below EMA50 for ≥ 15 bars

**Higher-TF confirmation (required from get_higher_tf_summary):**
- 1D EMA stack aligned with the signal direction (from `get_higher_tf_summary`'s 1D reading)
- 1D ADX ≥ 18

**Pullback criteria:**
- Current bar's low (for long) or high (for short) has touched the EMA21-to-EMA50 zone within the last 3 bars
- Price has NOT closed below EMA50 (long) or above EMA50 (short) in the last 3 bars

**Trigger candle (must be the just-closed 4H bar):**
- Long: bullish close (close > open) with the bar's low touching the EMA21-EMA50 zone, and close > EMA21
- Short: bearish close with the bar's high touching the zone, close < EMA21

**ADX sanity (from signal-TF indicator series):**
- 4H ADX14 ≥ 20 (trending environment)

## Quality bar — this setup is HIGH quality when

- 4H ADX ≥ 25 (stronger trend) — green flag
- 1D EMA stack AND 1W EMA stack both aligned with signal direction (full multi-TF confluence)
- Pullback stopped exactly at the 50%-61.8% Fibonacci retrace of the most recent swing leg
- Trigger candle has a long wick in the pullback direction (rejection) — bullish hammer / bearish shooting-star body ≥ 30% ATR
- Volume on trigger candle ≥ 1.2× 20-bar average (participation confirmation)
- Signal fires during London or London/NY overlap session (more follow-through)

## Quality bar — this setup is LOW quality when

- 4H ADX between 20-22 (borderline trending, higher fake-break risk) — soft flag
- Trigger candle closes weakly (close in middle third of bar) — momentum not confirmed
- Price is ≥ 2.5 ATR past the EMA50 on signal side (trend is overextended, due for larger correction)
- 1D shows divergence (ADX falling while price makes new trend extreme) — tiring trend

## Known failure modes

1. **Trend-break pullback.** The "pullback" is actually the start of a trend reversal — the trigger bar closes back within the EMA zone but the next bar fails and prints lower low (for long). Mitigation: require 1D ADX rising over last 5 bars.
2. **Chop disguised as trend.** ADX reads 20+ but HH/HL structure isn't clean. Mitigation: require 15-bar trend duration.
3. **News spike during pullback.** Pullback bottom coincides with binary news; price reverses on the news not on the technical level. Mitigation: check `forex_factory_calendar` for events inside the 4-hour holding window.
4. **Exhaustion thrust.** Pullback into EMA50 happens after a huge extension (3+ ATR above EMA50) — the bounce is weak and rolls over. Mitigation: measure price distance from EMA50 before signal.

## Entry / Stop / Target (fixed rules)

- **Entry:** close of the trigger 4H bar (market-on-close effectively = next bar open)
- **Stop:** 0.5 ATR beyond the opposite extreme of the trigger bar (for a long: trigger_low - 0.5 × ATR14)
- **Target:** 1.5R minimum, ideally aimed at the most recent 4H swing high (long) or swing low (short)
- If no clear structural target within 2.5R: use fixed 1.5R target

## Red flags (discovery agent should mention if ANY apply)

- 1D trend not aligned with signal direction
- 4H ADX < 20
- Price > 2.5 ATR from EMA50 at time of signal
- Binary news event (EIA, NFP, CPI, FOMC) within the expected 4-24h holding window
- Same-direction trade closed in loss on this instrument within the last 8 hours
- Weekly structure is opposite direction AND 1D ADX is weakening

## Decision heuristic

If ALL detection rules hold AND at least one of 4H ADX ≥ 25 OR dual-HTF alignment OR volume confirmation is present → propose TRADE with this setup_type.
If detection rules hold but none of the quality boosters → propose TRADE with lower confidence (0.55–0.62).
If any red flag is present → PASS, not worth the lower win rate.

## One-line summary

*"Trade only in the direction of a proven 4H trend, and only when price has obligingly pulled back to the EMA21-50 zone with a visible rejection candle."*
