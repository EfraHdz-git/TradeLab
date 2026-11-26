# TREND_DAY_CONTINUATION — Discovery Playbook

## What this setup is

A **late-add continuation** entry on US100 / US500 once a trend day has been identified. Trend days run hard in one direction with shallow pullbacks; the edge is taking the first H1 pullback to EMA21 or VWAP after 17:00 UTC, knowing power hour (19:00–20:00 UTC) often accelerates the move.

## Detection rules (signal TF = H1)

- By 15:30 UTC, identify a trend day:
  - First H1 bar (14:00 UTC) closed in top/bottom 25% of its range
  - Current price is > 1.0% from prior NY close in trend direction
  - VWAP sloped strongly (≥ 30 degrees visually)
  - Each H1 pullback so far is < 38% Fib retrace of the prior leg
- No M15 close beyond VWAP since open (trend integrity intact)
- Each new H1 close is a new HOD (long) or LOD (short)
- Internals: TICK on US500 or advance-decline persistently extreme in trend direction
- Current time is between 17:00 UTC and 18:30 UTC (late-add window)

## Quality bar — HIGH quality when

- US500 trend day (smoother, more durable than US100)
- Macro catalyst supporting the trend (Fed digestion, CPI, geopolitical)
- VIX moving in supportive direction throughout the day
- Both US100 AND US500 trending same direction (cross-confirmation)
- Pullback to EMA21 or VWAP shows a clean rejection candle

## Quality bar — LOW quality when

- After 18:30 UTC (too late — power hour reversals devastate late-adds)
- Trend hits a major level (round number, weekly H/L, prior major swing) and stalls
- Only US100 trending (megacap-led; US500 chopping)
- Pullback bar weak (mid-range close, no rejection)

## Known failure modes

1. **Late-day reversal.** Strong trend day reverses last hour on hedging/positioning flow. Rare but devastating for late entries.
2. **Major-level stall.** Trend hits a clean HTF level (whole number, weekly H/L) and stalls — late add fails as the level holds.
3. **Misidentified trend day.** Choppy day with one sharp move misread as trend — pullback fails because the trend isn't real.

## Entry / Stop / Target

- **Entry:** stop-entry on break of the pullback bar's extreme, in trend direction
- **Stop:** below VWAP (long) or above VWAP (short) by 0.2 ATR
- **Target:** hold into close (20:00 UTC) OR 1.5R, whichever first

## Red flags

- Past 18:30 UTC
- Trend at major HTF level
- Only US100 trending while US500 chops
- VIX rising into a long trend (or falling into a short trend)

## One-line summary

*"On a confirmed trend day before 18:30 UTC, take the first H1 pullback to EMA21 or VWAP — preferring US500 for durability, with both indices trending and a supporting macro catalyst."*
