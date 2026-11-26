# RSI_REVERSAL — Event Playbook

## What TradeLab detected

An RSI extreme + reversal candle pattern. (Detection details vary slightly between model versions; YENI v2 and DUS v2 have this event **disabled** after underperforming for FX pairs in the v1 cleanup.)

Typically fires when RSI14 enters overbought (> 70) or oversold (< 30) territory and a reversal candle prints (rejection wick in the opposite direction, possibly with a body close against the extreme).

**Active on:** GASBERT, USOII, LOI, QUINI, GOI, COOP, RUS, LIBRA  
**Disabled on:** YENI (USDJPY) v2, DUS (AUDUSD) v2, SILVIO (SILVER — never used it)

## What this pattern is

A **mean-reversion** setup. RSI at extremes indicates overextension; a reversal candle at that extreme suggests the move is running out of steam and price is about to revert toward the mean.

This is fundamentally different from all the other event types in this system — **SESSION_IMPULSE, MOMENTUM_EXPANSION, BOS_BREAKOUT, RANGE_BREAKOUT, EMA_CROSSOVER, and EMA bounces are all trend-following or trend-continuation signals**. RSI_REVERSAL is the one counter-trend mean-reversion event type. Treat it differently.

## Quality criteria — HIGH quality signals

1. **RSI divergence with price.** Price makes a higher high (long: lower low) but RSI makes a lower high (long: higher low). Classic divergence is the most reliable form of RSI_REVERSAL signal.
2. **At a significant horizontal level.** The RSI extreme coincides with a prior swing high/low or major S/R. Confluence raises quality substantially.
3. **Clear reversal candle.** Engulfing, pin bar, or long wick rejecting the extreme. Body close clearly against the direction of the prior move.
4. **Range environment.** ADX < 25 — this is crucial. RSI_REVERSAL works in ranges, FAILS in trends.
5. **Recent pattern of respect for the level.** Price has bounced from this level 1–2 times in the last 20–30 bars (classic range-bound behavior).
6. **Instrument class matters.** Tends to work on commodities (GOI/GOLD, SILVIO/SILVER to some extent, GASBERT/NG) and less well on trending FX / equity indices — which is exactly why it's disabled for YENI and DUS.

## Failure modes — LOW quality signals

1. **Strong trend.** ADX > 25, especially ADX > 30. In trending markets, RSI stays overbought/oversold for extended periods while price continues. Fading a strong trend on RSI is one of the classic ways to blow up an account.
2. **No divergence.** RSI is just at an extreme because price is; nothing additional is breaking. These are shallow mean-reversion bets with low edge.
3. **Weak reversal candle.** Just a doji or small body at the extreme — indecision, not rejection.
4. **No confluence.** RSI extreme happens mid-range without any price-level significance.
5. **News-driven extreme.** A data release caused the extreme; the actual move is news-related, not sentiment exhaustion.
6. **Instrument is in an established trend.** Running a reversal in the middle of a strong trend is low-edge — the ML itself should have filtered most of these, but agent should double-check.

## Red flags for the agent

- ADX > 25 — trend too strong for a mean-reversion play
- No visible divergence (if inferable from recent indicator history)
- Weak reversal candle body
- Fresh structural BOS in the trend direction just before the RSI signal — structure is breaking, not reverting
- Instrument is one of the classically-trending ones (indices in a strong move)

## Green flags for the agent

- ADX < 22, ideally < 18 — range-bound market
- Visible RSI / price divergence
- Strong reversal candle (engulfing / long pin)
- Level confluence — prior swing point or significant S/R
- Instrument is commodity (GOLD, SILVER, NATURALGAS, OIL) where mean-reversion has more base rate
- Prior candles show the level has been tested and held

## Decision heuristic

RSI_REVERSAL is the **most scrutinized** event type because it fights the trend the ML models are usually trained to follow. Default confidence should be lower than for trend-continuation events.

- ADX < 20 + divergence + strong reversal candle + level confluence → **ALLOW with moderate confidence.** This is what the pattern is for.
- ADX > 25 → **BLOCK.** Mean-reversion in a strong trend is a bad bet regardless of what the ML said. State the trend strength explicitly.
- ADX 22–25, mixed quality → **ALLOW with low confidence**, note the marginal regime.
- **Default: slightly more cautious than other events.** RSI_REVERSAL fires infrequently (~3%) and fails in trends. The bar for ALLOW should include at least some of: divergence, confluence, range environment.

## Reference

Key context: YENI (USDJPY) and DUS (AUDUSD) had RSI_REVERSAL *disabled* in their v2 models because it was consistently weak for FX pairs. FX markets trend more persistently than commodities — RSI extremes in trending currencies tend to stay extreme longer. If a signal from any strategy comes in as RSI_REVERSAL, weigh this history: it's a less-reliable event type by design, and the models that kept it active did so because their underlying instruments (commodities, indices) mean-revert more readily.
