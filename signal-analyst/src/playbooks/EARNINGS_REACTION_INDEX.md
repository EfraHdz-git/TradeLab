# EARNINGS_REACTION_INDEX — Discovery Playbook

## What this setup is

A **continuation or fade** entry on US100 / US500 the morning after a megacap reports earnings. Megacap earnings (NVDA, MSFT, AAPL, GOOGL, META, AMZN, TSLA, AVGO) move the index in sympathy at the cash open. The edge: trade in direction of the megacap's after-hours reaction for the first hour (continuation), then fade if the move overextends > 1.5% by 14:30 UTC.

**Heavily US100-biased.** US500's broader composition mutes single-name impact (~30–40% of US100's reaction).

## Detection rules (signal TF = H1, with M15 entry timing)

- A megacap (>5% weight in US100) reported earnings yesterday after-hours OR pre-market today
- After-hours / pre-market move in the megacap > 5% (sufficient to gap the index)
- Cash open shows the index gapping in sympathy:
  - Expected: > 0.5% gap on US100, > 0.2% on US500
- Other megacaps in the basket moving in same direction (or neutral, NOT opposing)
- No conflicting macro overnight (other earnings, Asian/European session reaction)
- Time is between 13:30 UTC and 14:30 UTC (the first hour of cash trading)

## Quality bar — HIGH quality when

- Megacap weight > 6% (NVDA, MSFT, AAPL — top three)
- Earnings reaction unambiguous: revenue + guidance both same direction
- Other megacaps reported same week with same-direction reactions (Big Tech week clustering)
- US100 over US500 (this setup is heavily US100-favored)
- Sector ETF (XLK) confirming the move

## Quality bar — LOW quality when

- "Sell the news" reverse — megacap pops on earnings, then fades all day (priced-in scenario)
- Sector rotation masking the move — megacap pops but other index components sell off
- Counter-megacap news same day (e.g., NVDA pops but AAPL drops on separate news)
- US500 only (impact diluted by 500-name basket)

## Known failure modes

1. **"Sell the news" reverse.** Megacap pops on guidance beat, but algos faded by 14:30 UTC. Index follows the megacap fade rather than the initial gap direction.
2. **Sector rotation.** Megacap up, but XLF / XLI / XLE all rotating down — index churns rather than gaps.
3. **Counter-news drag.** Another megacap announces unrelated bad news same morning; offsets the gap.

## Decision logic — continuation vs fade

- **First hour 13:30–14:30 UTC:** trade in DIRECTION of megacap reaction (continuation)
- **After 14:30 UTC if move > 1.5%:** look for FADE setup at a structural level (VWAP, prior day H/L). The continuation has overextended; algos start trimming.

## Entry / Stop / Target

**Continuation (first hour):**
- Entry: first M15 pullback after the gap, in direction of megacap reaction
- Stop: below opening 30-min low (long) / above 30-min high (short)
- Target: prior day H/L or measured move from gap

**Fade (after 14:30 UTC if overextended):**
- Entry: rejection candle at VWAP or prior day H/L
- Stop: beyond the overextension extreme
- Target: VWAP or prior NY close

## Red flags

- Sector rotation visible (megacap up, sector ETF down)
- Counter-megacap news same morning
- US500 only (impact too diluted)
- "Priced-in" earnings (consensus already very bullish/bearish heading in)

## One-line summary

*"In Big Tech earnings windows, trade US100 in direction of the megacap reaction for the first hour, then fade if overextended past 1.5% by 14:30 UTC."*
