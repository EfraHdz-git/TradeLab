# EMA_CROSSOVER — Event Playbook

## What TradeLab detected

A faster EMA crossing a slower EMA in a trending market. Two pairs checked independently: 9/21 and 21/50.

Prerequisite: `ADX14[i] >= 15` (no crossovers in chop).

**Bullish cross (long):** `fast[i-1] <= slow[i-1]` AND `fast[i] > slow[i]` AND `abs(fast - slow) > 0.05 * ATR` (meaningful separation).

**Bearish cross (short):** mirror.

Meta: `cross_pair = '9_21'` or `'21_50'`, `ema_separation = abs(fast - slow) / ATR`.

## What this pattern is

The classic **moving-average crossover** — one of the oldest signals in technical analysis. When a faster EMA crosses a slower EMA, it indicates a shift in short-term momentum relative to the medium-term baseline.

- **9/21 cross** = early/short-term momentum shift (more signals, more noise)
- **21/50 cross** = intermediate trend change (fewer signals, higher reliability)

Both are trend-following continuation or trend-change triggers depending on prior context. The ADX ≥ 15 filter already excludes the worst chop, but the signal's quality varies a lot within that envelope.

## Quality criteria — HIGH quality signals

1. **ADX > 22–25** (not just ≥ 15). Moves with strong trend strength behind the cross have dramatically better follow-through. Stanford-level: ADX > 30 with rising +DI/-DI is textbook.
2. **Clean cross — no recent whipsaw.** Look back over the last 10–15 bars: has there been another crossover in the opposite direction recently? If yes, this is a whipsaw environment and the current cross is suspect.
3. **Meaningful separation.** `ema_separation > 0.1 ATR` (detector requires 0.05, but 0.1+ is cleaner).
4. **Aligned with HTF trend.** A 1H 9/21 bullish cross while 4H is also in uptrend = powerful alignment. 1H cross against 4H trend = counter-trend, lower quality.
5. **21/50 cross is rarer and more significant.** When `cross_pair == '21_50'`, treat with higher base confidence than a 9/21.
6. **Slope confirms.** Both EMAs sloping in the cross direction is stronger than one flat one rising into the other.

## Failure modes — LOW quality signals

1. **Choppy market, just above ADX 15.** Detector floor. These are near-coin-flip signals.
2. **Late signal in an exhausted trend.** After price has run 3+ ATR in one direction, a crossover confirming that direction is usually near the top/bottom, not the start.
3. **Repeated crossovers.** 9/21 cross up, then cross down, then cross up — the EMA lines are tangling. Indicates chop regardless of ADX reading.
4. **Counter-HTF trend.** Cross is on 1H but 4H/1D trending hard the other way. The higher TF usually wins.
5. **Tiny separation.** `ema_separation` just above 0.05 ATR — the EMAs are basically touching; easily re-crosses.

## Red flags for the agent

- Prior crossover (opposite direction) within the last 5–10 bars
- ADX between 15 and 20 (weak trend)
- `ema_separation` < 0.08 ATR
- Price has already moved > 3 ATR in the cross direction recently (exhausted move)
- HTF trend is clearly opposite

## Green flags for the agent

- ADX > 22, preferably rising
- `cross_pair == '21_50'` (more significant than 9/21)
- No counter-crosses in recent history — clean, first-time cross after a period of tangled MAs
- HTF aligned with cross direction
- `ema_separation` > 0.15 ATR (decisive cross)

## Decision heuristic

EMA crossover is a **lagging** signal by nature. Its usefulness is as confirmation, not prediction. The agent should treat it as "direction is now aligned" rather than "a new move is starting."

- 21/50 cross with ADX > 22 and HTF aligned → **ALLOW with moderate confidence.** Substantial trend change signal.
- 9/21 cross, ADX 20+, clean history → **ALLOW with moderate confidence.** Short-term momentum confirmation.
- ADX near 15, recent whipsaws, tiny separation → **BLOCK** or **ALLOW with low confidence**, noting the chop risk.
- Counter-HTF cross or late-trend cross → **BLOCK**, cite the specific structural concern.
- **Default is ALLOW.**

## Reference

Lagging nature is important: by the time the cross prints on the close of the current bar, the actual momentum shift happened several bars ago. The signal is "confirming what already moved" — which is why HTF alignment and ADX strength matter so much: they tell you whether the ongoing move is sustainable or already spent.
