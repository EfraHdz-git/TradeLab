# OPENING_RANGE_BREAKOUT — Discovery Playbook

## What this setup is

A **breakout-from-opening-range** entry on US100 / US500. Define OR as the first 30 min after 13:30 UTC. Breakout = price closes an M15 bar beyond the OR high/low with body > 50% of bar range. Toby Crabel's foundational research: tight ORs break more reliably than wide ORs; wide ORs have already absorbed the day's energy.

## Detection rules (signal TF = M15 for the OR break, H1 for context)

- Time is between 14:00 UTC and 14:30 UTC (or up to 15:00 UTC for late OR breaks)
- OR width (high–low of first 30 min) < 1.0× ATR(20)/4 (tight OR)
- An M15 bar has closed beyond the OR high (long) or low (short) with body > 50% of bar range
- Breakout direction aligns with the overnight (Globex) trend
- Volume on breakout bar > 1.5× the avg of OR bars
- Mark Fisher's ACD A-up/A-down level (OR + 10–25% of avg daily range) confirms within 60 min, OR no contradicting signal

## Quality bar — HIGH quality when

- Prior day was an NR4 or NR7 (narrow range — Crabel's research showed strongest OR breaks)
- US500 (more reliable than US100 for ORB)
- OR width < 0.7× ATR(20)/4 (very tight)
- Volume confirmation strong (> 2× OR avg)
- A-up / A-down level confirmed within 30 min

## Quality bar — LOW quality when

- OR width > 1.5× ATR(20)/4 (wide OR — absorbed too much)
- US100 (whipsaws more on ORB)
- Breakout direction against overnight trend
- OR formed during European-close overlap window (distorted)
- FOMC, CPI, NFP day (data release dominates technical break)

## Known failure modes

1. **False breakout (whipsaw).** Break, then close back inside OR within 2 M15 bars. Hard signature of ORB failure.
2. **Wide OR exhaustion.** OR > 1.5× ATR/4 — the range has already taken the day's volatility, the break is mean-revert bait.
3. **OR formed during macro release.** Distorted price discovery; the "OR" is a news bar, not a balance.

## Entry / Stop / Target

- **Entry:** stop-entry 1 tick beyond the OR extreme on the first M15 close beyond it
- **Stop:** other side of OR, OR 0.5× OR width, whichever is tighter
- **Target:** 1× OR width measured move; secondary = prior day H/L

## Red flags

- OR width > 1.5× ATR(20)/4
- US100 with no megacap participation
- FOMC / NFP / CPI day
- Counter-overnight-trend breakout

## One-line summary

*"Buy the close above (or sell below) a tight 30-min opening range when the break aligns with the overnight trend — but skip wide ORs and FOMC days."*
