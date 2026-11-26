# SESSION_IMPULSE — Event Playbook

## What TradeLab detected

A strong directional candle at the open of either London (08:00 UTC) or New York (13:00 UTC). Rules:

- `hour[i] in {8, 13}` (session open)
- `candle_range >= 0.80 * ATR` (meaningful range)
- `body / candle_range >= 0.50` (solid body, not mostly wick)

Direction inferred from the candle.

Meta: `session = 'london' if hour == 8 else 'ny'`, `impulse_ratio = candle_range / ATR`.

## What this pattern is

Roughly 35-40% of daily forex volume passes through the London session. When London opens, institutional traders start placing large orders that push price directionally — breaking through the high or low of the overnight range in a clean move, often within the first one to three hours of the session. The same dynamic plays out at the NY open with different participants.

This pattern captures the **first decisive move** at these open times — the market "choosing a direction" for the session. It's a well-known retail strategy (Opening Range Breakout, London Breakout, NY Open Breakout) and also what many institutional desks trade around.

## Quality criteria — HIGH quality signals

1. **Direction aligns with the prior session's close positioning.** If price was bid up going into London close and the NY open prints a continuation thrust in the same direction, it's high-conviction institutional continuation.
2. **Candle breaks the prior-session range.** A long impulse that breaks above the overnight high (or short below the overnight low) is a genuine breakout, not just noise.
3. **Body ratio > 0.60.** The 0.50 floor is permissive; higher body ratio means less indecision.
4. **Aligned with HTF trend.** Impulse in the direction of the 4H/1D trend has stronger follow-through.
5. **No scheduled data release at the open.** If the impulse is caused by economic data (e.g., UK data at 07:00 for London, US data at 13:30 for NY), the move is a news reaction and may mean-revert within the hour. Pure positioning-driven opens tend to sustain better.

## Failure modes — LOW quality signals

1. **News-driven spike.** A data release at 13:30 UTC often prints a big 13:00 candle that's really the leading edge of the release's effect — the move can retrace once the release is digested.
2. **Against overnight direction.** If the overnight session trended bullish and the London open prints a bearish impulse, this might be profit-taking that reverses once Europe is fully online.
3. **Weak body (ratio 0.50–0.60).** The detector's floor. These are close to coin-flip.
4. **Counter-HTF.** London bullish impulse in a clear 4H downtrend is often a trap.
5. **Range-bound day.** If the instrument has been ranging for days on end, session opens tend to be ranges too — the impulse fades back within 2–3 hours.
6. **If the impulse hasn't gained traction within 30-45 minutes** (per the opening-range-breakout literature), it's losing strength.

## Red flags for the agent

- Major news release scheduled within the 30 min following the candle close
- Overnight session had clear directional bias *opposite* to the impulse
- `impulse_ratio` just barely above 0.80 and `body_ratio` around 0.50
- Clear 4H counter-trend
- Instrument has been ranging for multiple sessions

## Green flags for the agent

- `impulse_ratio > 1.0`, `body_ratio > 0.65`, close near candle extreme
- Impulse direction agrees with overnight trend AND 4H trend
- No scheduled data release in the next 30 min
- Close breaks the overnight high (long) or low (short)

## Decision heuristic

Session impulses are most useful as a **confirmation** of the day's direction. When clean, they give 3-5 hours of directional tailwind for trend-following entries.

- Clean breakout of overnight range + HTF aligned + no news conflict → **ALLOW with moderate-to-high confidence.**
- Impulse against HTF or against overnight positioning → **ALLOW with low confidence**, note the conflict.
- News-driven spike or weak body → **BLOCK**, flag news risk / weak signal quality.
- **Default is ALLOW.**

## Reference

Opening range breakout tradition: first 15–30 minutes after the session open define the "opening range." A close beyond that range in the first 1–3 hours is the entry signal. TradeLab's detector fires on the first session-hour candle directly, skipping the explicit range definition — the agent should sanity-check by asking whether the impulse candle breaks the overnight/prior-session range.
