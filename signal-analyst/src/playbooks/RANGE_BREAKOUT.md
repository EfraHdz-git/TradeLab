# RANGE_BREAKOUT — Event Playbook

## What TradeLab detected

Price breaks out of a consolidation range that was identified on the prior bar. Rules:

Prerequisite: `in_range[i-1] == True` and both `range_high[i-1]` and `range_low[i-1]` non-NaN.

**LONG:** `close[i] > range_high[i-1]` AND `close[i-1] <= range_high[i-1]` (fresh break, not already outside).

**SHORT:** mirror below `range_low[i-1]`.

Meta: `breakout_dist = (close - range_high) / ATR` (long), `range_width = (range_high - range_low) / ATR`.

## What this pattern is

**Volatility contraction → expansion.** Markets spend most of their time in ranges — consolidations where price oscillates between two boundaries. When enough time passes without a resolution, energy builds up; the eventual break tends to be directional and powerful. This is the physics behind the Bollinger Band squeeze, the Darvas box, the NR7 candle pattern, and many other "compression release" setups.

The freshness requirement (`close[i-1] <= range_high[i-1]` for long) ensures we catch the first bar of the break, not a stale continuation.

## Quality criteria — HIGH quality signals

1. **Tight range.** `range_width < 2 ATR` is ideal. The tighter the range relative to volatility, the more compressed the energy and the more decisive the release.
2. **Meaningful break.** `breakout_dist > 0.2 ATR`. Barely-past closes often fade.
3. **Strong body close.** Candle body in the upper half (long) or lower half (short), ideally close near the candle's extreme.
4. **Range age.** Longer consolidation = more pent-up energy. A range that's been intact for 8+ bars usually breaks more cleanly than a 3-bar range.
5. **Session alignment.** Range breakouts during London or NY session have higher follow-through than ones printed in thin-liquidity hours.
6. **No major news that caused the break.** If a news release drove the breakout, the move is often mean-reverting within 30–60 min as positioning normalizes.

## Failure modes — LOW quality signals

1. **Whipsaw.** Break happens, then the next candle closes back inside the range. Classic false break. Common in ADX < 18 environments.
2. **Wide range, shallow break.** If the range was wide (> 3 ATR) and price barely exits, the trade often pulls back to the midpoint before going anywhere.
3. **News spike.** Break caused by a data release often retraces. Check `forex_factory_calendar` for anything within the last 15–30 min.
4. **Break into immediate overhead supply/demand.** If the break happens right into a significant higher-TF level (4H/1D swing, weekly pivot), the level will usually cap the move.
5. **Range that's actually a trend.** Sometimes what the detector flags as a range is really a slow grind in one direction. Those don't break — they continue trending with occasional noise.

## Red flags for the agent

- `range_width > 3 ATR` — wide range, less explosive break
- `breakout_dist < 0.15 ATR` — barely past the boundary
- Small body on the breakout candle
- Major news event within the last 30 min
- Price is within 0.5 ATR of a significant higher-TF level in the direction of the break

## Green flags for the agent

- `range_width < 2 ATR` — tight compression
- `breakout_dist` 0.2–0.5 ATR with a strong body close near the candle's extreme
- Range has been intact for 6+ bars
- Break occurred during London or NY session
- ADX is low *before* the break (consolidation) and expanding on the break candle

## Decision heuristic

- Tight range + clean break + good body + session-aligned → **ALLOW with high confidence.**
- Wide range or shallow break or weak body → **ALLOW with low confidence**, note the specific weakness.
- Obvious whipsaw risk (news spike, into HTF resistance, ADX < 15) → **BLOCK** and cite the failure mode.
- **Default is ALLOW.**

## Reference

A useful mental model: range breakouts are **information events** — the market has resolved an indecision. The question is whether the resolution is genuine (price confirms in the same direction over the next few bars) or fake (the break gets rejected). Look for follow-through in the candle body *size* and the next candle's direction before deep conviction.
