# BREAKOUT_RETEST — Discovery Playbook (4H)

## What this setup is

After a period of consolidation, price breaks out of the range. Rather than chasing the breakout candle (which often fails as a "fake break"), we wait for price to **come back and retest the broken level from the other side**, confirming that what was resistance is now support (or vice versa). Entry on a successful retest with a rejection candle.

**Evidence:** Classical TA pattern. No single clean statistical study, but universally documented in technical-analysis literature. The retest requirement is what separates this from a naive breakout strategy — it filters out most false breakouts by design.

**Edge source:** Combining momentum (breakout) with structure (retest = the new polarity of the broken level).

## Detection rules

**Identify consolidation:**
- Look back 10-30 bars on 4H
- Price has oscillated within a range of ≤ 2.0 × ATR14 (tight consolidation)
- Clear upper and lower bounds: at least 2 touches of each boundary
- 4H ADX during consolidation ≤ 20 (range-bound, not trending)

**Breakout event (must have happened 1-10 bars ago):**
- A 4H bar CLOSED beyond the range boundary (not just a wick) by ≥ 0.3 × ATR
- Breakout bar had a body ≥ 50% of its range (decisive)
- Breakout was in the direction of the broader 1D trend (IF 1D is trending; skip if 1D is flat)

**Retest event (the entry signal):**
- Price returned to the broken level within 10 bars of the breakout
- Current 4H bar touched the broken level (low touches for upward breakout, high touches for downward)
- Current bar CLOSED in the breakout direction (the retest was REJECTED)
- Specifically: for upward breakout, trigger.low ≤ broken_resistance AND trigger.close > broken_resistance

**Context filters:**
- 4H ADX now ≥ 18 (something has woken up; not flat consolidation continuing)
- Price has not fallen back INTO the range on the retest close (wicks in, close out)

## Quality bar — this setup is HIGH quality when

- Breakout bar volume ≥ 1.5× 20-bar avg (genuine participation)
- Retest bar is a hammer/pin bar with rejection wick ≥ 40% of bar range
- Only ONE retest — multiple retests weaken the level
- Broken level aligns with a 1D structural level (pivot) — multi-TF confluence
- Retest happens during London or London/NY overlap session
- Range before breakout was ≥ 15 bars (longer coiling = stronger release)

## Quality bar — this setup is LOW quality when

- Breakout bar had a small body (< 40% of range) — breakout wasn't decisive
- Retest is the 3rd+ touch of the broken level — level may be flipping back to its original role
- Breakout happened during illiquid hours (Asian session) — lower conviction
- ADX during consolidation was > 25 — wasn't real consolidation, was trend slowing

## Known failure modes

1. **Fake breakout.** The breakout bar looked clean but price fails on the retest and collapses back into the range. Mitigation: wait for retest to hold — don't enter on the breakout bar itself.
2. **Through-and-back.** Price retests the level, holds briefly, then rolls back through the range and out the opposite side. Mitigation: stop on the opposite side of the retest bar, not at the level (buys more room but caps the loss).
3. **News-caused breakout.** The breakout was pure news spike; the retest is a mean-reversion back to baseline, not a healthy retest. Mitigation: check for events within 2 hours of the breakout bar timestamp.
4. **Slow-grinding breakout without real release.** ADX stays flat post-breakout — setup hasn't "ignited." Mitigation: require ADX ≥ 18 at retest.

## Entry / Stop / Target

- **Entry:** close of the retest rejection bar
- **Stop:** 0.3 ATR beyond the retest bar's opposite extreme (for long retest: retest.low − 0.3 × ATR14)
- **Target:** 1.5R floor. Ideally measured-move target = breakout price + (range_height × 1.0) for full continuation

## Red flags

- Breakout was during news event (check 2-hour window around breakout bar)
- 4H ADX still below 18 post-breakout (no real release)
- Retest is the 3rd+ touch
- Breakout bar body < 40% of range
- Retest bar closes inside the original range (failed hold)
- 1D trend opposes the breakout direction (counter-trend breakouts on 4H have low follow-through)

## Decision heuristic

If breakout was decisive (body ≥ 50%, ≥ 0.3 ATR close beyond), retest bar closes outside with rejection, ADX now ≥ 18, no news, 1D trend not opposing → propose TRADE.
If retest bar closes back inside the range → PASS (the hold failed).
If all boosters present (volume, HTF confluence, session timing, first retest) → higher confidence (0.70+).

## One-line summary

*"Wait for price to break out of a tight 4H consolidation, come back to kiss the broken level, and reject — enter on the rejection close."*
