# OPENING_DRIVE — Discovery Playbook

## What this setup is

A **continuation** entry on US100 / US500 in the first 60–90 min after the NY cash open (13:30 UTC). The opening drive is the first decisive directional move; if pre-market and futures aligned, it has high follow-through into the NY morning. The edge: trade the first H1 pullback in the direction of the drive.

## Detection rules (signal TF = H1, with M15 entry timing)

- Current time is between 14:00 UTC and 15:30 UTC (so the 13:30 cash-open hour is closed and we're entering the next bar)
- The 14:00 UTC H1 bar (the first hour after open) printed:
  - Range > 1.5× the prior 5-bar avg range
  - Body ≥ 70% of total range
  - Closed in the top (long) or bottom (short) third of its range
- Price did not retrace > 38% of the drive bar in the next 30 min (M15 confirmation)
- Pre-market (12:00–13:30 UTC) trended in the same direction OR consolidated — not counter-trend
- VIX moved supportively (down for longs, up for shorts)

## Quality bar — HIGH quality when

- Drive bar range > 2× prior 5-bar avg (strong conviction)
- Drive aligns with the weekly trend on the daily chart
- Pre-market also trended in the drive direction (not just consolidation)
- Volume on drive bar > 1.5× 20-bar avg
- US500 confirms the US100 move in same direction (cross-confirm)

## Quality bar — LOW quality when

- Drive bar closes in middle third of range (weak — likely fake)
- Drive against the weekly trend on Monday (Monday counter-trend reversals common)
- FOMC, CPI, NFP within 90 min of entry
- Holiday or partial session

## Known failure modes

1. **Open-drive open-reversal.** Initial drive reverses fully within 90 min as the "ACD A-up/A-down" level fails. Identifiable when drive bar doesn't close in top/bottom 20%.
2. **Counter-megacap drag.** US100 drives up but NVDA / MSFT lag — drive stalls and reverses.
3. **News mid-trade.** FOMC / CPI announcement in the 14:00–15:30 window invalidates the technical setup.

## Entry / Stop / Target

- **Entry:** stop-buy 1 tick above the high of the first M15 pullback bar (mirror for shorts), within 14:00–15:00 UTC window
- **Stop:** below the pullback low, OR 0.5× the opening drive bar's range, whichever is tighter
- **Target:** 1.5R primary; secondary scale at the prior day's H/L in drive direction

## Red flags

- Drive against weekly trend on a Monday
- Drive bar closes mid-range (weak body)
- VIX moving against the drive (rising on a long drive)
- Major data release within 90 min

## One-line summary

*"After a strong 14:00 UTC H1 drive bar, take the first M15 pullback in drive direction — but only when pre-market aligned and VIX confirms."*
