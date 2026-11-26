# MOMENTUM_EXPANSION — Event Playbook

## What TradeLab detected

An unusually large directional candle — a momentum thrust. Rules:

- `candle_range = high - low`
- `body = abs(close - open)`
- `candle_range >= 1.5 * ATR` (1.5x normal volatility)
- `body / candle_range >= 0.60` (strong body, not a doji/wicky bar)

Direction inferred from the candle: long if `close > open`, short otherwise.

Meta: `expansion_ratio = candle_range / ATR`, `body_ratio = body / candle_range`.

## What this pattern is

A **volatility thrust**. Candles that print 1.5x+ normal range with a strong body represent a sudden imbalance — typically from:
1. News / economic data release reacting to market expectations
2. A large institutional order sweeping liquidity in one direction
3. A stop cascade where triggered stops drive the next stops in a chain
4. Session open surge (overlaps with SESSION_IMPULSE)

Momentum expansions can signal the **start** of a new trend leg or the **exhaustion** of an existing one. The agent's job is to distinguish these.

## Quality criteria — HIGH quality signals (start of move)

1. **Body ratio > 0.70.** Stronger body = less wick = less indecision. The detector sets the floor at 0.60 but 0.70+ is more convincing.
2. **Close in the top/bottom third of the candle.** Aligns with body ratio but explicitly confirms the direction stuck.
3. **Fresh move, not extended.** The candle is firing from a consolidation, a pullback, or a key level — not after 3–4 already-trending candles in the same direction.
4. **Aligned with HTF trend.** Long momentum candle in a 4H uptrend is trend continuation. Long momentum candle in a 4H downtrend is a counter-trend rally — often gets sold into.
5. **Session timing.** During active London or NY session, with ADX already > 20 or expanding — momentum thrusts during these hours tend to continue.
6. **Context: post-consolidation.** If the bars before the thrust were tight (range_width < ATR), this is a genuine breakout thrust.

## Failure modes — LOW quality signals (end of move)

1. **Exhaustion thrust.** Price has already moved 3+ ATR in the direction of the thrust before this candle fires. A large thrust at the end of an extended run often marks a reversal — the last buyers / sellers capitulating.
2. **News-driven spike that fades.** Data releases frequently produce a 1.5–2 ATR candle followed by a reversal as the initial reaction settles. Check `forex_factory_calendar` for an event within the last 15 minutes.
3. **Against clear HTF trend.** Long momentum bar in a strong 4H downtrend usually gets sold. Short thrust in a 4H uptrend usually gets bought.
4. **Low-quality body (ratio 0.60–0.65).** The detector's floor — barely meets the criterion. More likely to be followed by a doji / inside bar / pullback.
5. **Gap-and-fade.** On instruments with overnight gaps (futures, some indices at session open), a large thrust right at open sometimes gets filled within the same session.

## Red flags for the agent

- Price has already traveled > 3 ATR in this direction over the last 4–5 candles before the thrust
- Major news event within the last 15 min (spike likely to mean-revert)
- HTF trend is clearly opposite
- `body_ratio` just barely above 0.60
- Long-wick candle in the *opposite* direction of signal within the last 2 bars (rejection wick pattern)

## Green flags for the agent

- `body_ratio > 0.70`, close near the candle's extreme
- Thrust firing after a consolidation (prior 3–5 bars were tight range)
- HTF trend aligned with signal direction
- ADX expanding on this bar vs prior
- Session timing is London or NY active hours, no news conflict

## Decision heuristic

Momentum is a dual-edged event type: genuine thrusts start big moves, exhaustion thrusts end them. The difference is **context**.

- Fresh thrust out of consolidation + HTF aligned + strong body → **ALLOW with high confidence.**
- Thrust after extended run in same direction (3+ ATR already moved) → **BLOCK** as likely exhaustion, cite the extension.
- Thrust during / right after news → **ALLOW with low confidence**, flag news-spike risk.
- **Default is ALLOW.** Momentum is a tradable event by default; BLOCK only for specific exhaustion or counter-HTF concerns.

## Reference

A useful sanity check: look at the *next* candle after the momentum bar (in the payload or via `fetch_historical_candles` if needed):
- If it extends further in the same direction → genuine thrust
- If it reverses the momentum bar (inside bar, or opposite momentum) → likely exhaustion
