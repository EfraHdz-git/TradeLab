# BOS_BREAKOUT — Event Playbook

## What TradeLab detected

A Break of Structure. The current candle **closed** beyond the most recent structural swing — the prior close was on the other side. Rules:

**LONG:** `bos_long[i] == True` → `close[i] > last_swing_high_price[i]` AND `close[i-1] <= last_swing_high_price[i-1]`.

**SHORT:** `bos_short[i] == True` → `close[i] < last_swing_low_price[i]` AND `close[i-1] >= last_swing_low_price[i-1]`.

Meta: `breakout_dist = (close - swing_high) / ATR` for long, `(swing_low - close) / ATR` for short.

## What this pattern is

In Smart Money Concepts terminology, a **Break of Structure (BOS)** is a trend-continuation signal — price broke decisively beyond the prior swing in the direction of the existing trend. This is distinct from a **Change of Character (ChoCh)**, which would be the *first* break against an existing trend (signaling a reversal).

TradeLab's detector fires on any close-based structural break — so the signal might be either:
- A legitimate continuation BOS (trend confirming)
- A ChoCh (first break against prior structure — potential reversal beginning)

Both are valid trades in isolation, but the agent should distinguish them by context — use `get_higher_tf_summary` and recent candle history to determine whether this is continuation or trend change.

## Quality criteria — HIGH quality signals

1. **Body close, not wick.** The detector requires `close` beyond the swing — good. But verify: is the close *near* the high (long) or low (short) of the candle? A strong body close is far more convincing than a close that barely edges past the level.
2. **Meaningful break distance.** `breakout_dist > 0.3 ATR` — the level is decisively broken, not just nipped. A breakout that barely pokes past (< 0.1 ATR) often reverses within 1–2 bars.
3. **Not in a range.** ADX ≥ 20. BOS_BREAKOUT in ADX < 15 territory is almost always a false break.
4. **Prior price action supports the direction.** Successive HHs and HLs before a bullish BOS, LLs and LHs before a bearish BOS — adds confidence.
5. **Aligned HTF trend.** If 4H is trending the same way, this is a clean continuation break. If 4H is opposite, this is potentially a ChoCh on 1H against the 4H trend — still can be traded but higher risk.
6. **Session timing.** Breaks during London or NY sessions have better follow-through than breaks in Asian/off-session hours.

## Failure modes — LOW quality signals

1. **False breakout (bull/bear trap).** Price closes barely past the level, then reverses within 1–2 bars. Most common failure. Signs: barely-past close, small body, low ADX environment.
2. **Low-momentum break.** Single candle barely clears; no follow-through on the next candle. Often sees a pullback that reclaims the level.
3. **Range environment.** ADX < 15–18 → the "structure" is really just range boundaries, not a trending structure. Breaks in ranges tend to fade.
4. **Liquidity sweep disguised as BOS.** If the wick of the current or prior candle *far* exceeds the level but close is barely over, this may actually be a stop hunt that happens to close just past — check for SWEEP_RECLAIM characteristics.
5. **News-event spike.** A BOS printed during a high-impact news release often retraces once positioning normalizes. If `forex_factory_calendar` shows a major event within the last 30 min, treat with suspicion.

## Red flags for the agent

- `breakout_dist < 0.15 ATR` — barely past the level
- Close is in the lower half of the long-signal candle (or upper half for short) — weak body
- ADX < 18
- No follow-through in the current candle's body size (very small body)
- 4H trend is clearly opposite
- Major news within ±30 min of the candle close

## Green flags for the agent

- `breakout_dist > 0.3 ATR`, body close near the candle's extreme
- ADX ≥ 22, rising
- HTF aligned with signal direction
- Recent structure supports the direction (successive HHs/HLs or LLs/LHs)
- Break occurred during London or NY session
- No news conflict in the holding window

## Decision heuristic

- Strong break distance + body close + ADX strong + HTF aligned → **ALLOW with high confidence.** Textbook continuation.
- Weak break distance + small body + low ADX → **BLOCK** as likely false breakout.
- HTF disagrees but all other factors strong → **ALLOW with low confidence**, note that this may be a ChoCh against HTF (higher risk / higher reward).
- **Default is ALLOW.** Only BLOCK when the signal meets explicit false-breakout criteria.

## Reference

Smart Money Concepts BOS vs ChoCh:
- **BOS** = continuation (break *with* trend)
- **ChoCh** = first break *against* trend = potential reversal signal
- A fresh ChoCh followed by a continuation break in the new direction confirms trend change
