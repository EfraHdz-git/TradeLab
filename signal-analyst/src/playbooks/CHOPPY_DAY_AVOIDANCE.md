# CHOPPY_DAY_AVOIDANCE — Discovery Playbook (Meta-Signal: PASS)

## What this setup is

A **meta-signal** for US100 / US500. When the day exhibits chop characteristics, no directional setup will work reliably — every breakout whipsaws, every trend pullback fails, every VWAP rejection chops. The discovery agent should explicitly recognize chop and PASS rather than force a setup.

**This playbook never produces a TRADE.** It produces an explicit PASS verdict with reasoning.

## Detection rules (signal TF = H1, evaluated by 15:00 UTC)

By 15:00 UTC, the day shows:
- First two H1 bars (14:00 and 15:00 UTC) have opposing directions (one up-bar, one down-bar)
- Price oscillates around VWAP — 3+ crosses by 15:00 UTC
- Current H1 bar's range < 0.6× ATR(20)/H1
- No clear trend on M15 (EMA21 flat — slope < 5 degrees)
- Day's range so far < 0.5% high-to-low
- Price contained between identifiable horizontal levels (prior day H/L, weekly pivots)

## Confirming filters (chop more likely when)

- VIX flat or rising slowly without price direction
- No macro release pending today
- Asian / London session also chopped (continuation regime)
- Day-of-week: Monday holiday-shortened, Friday afternoon, pre-FOMC waiting day
- Earnings-blackout week, summer August holidays, Thanksgiving / Christmas weeks

## Quality bar — chop is CONFIRMED when

- All 6 detection rules above hold
- 2+ confirming filters present
- Hourly bar bodies all < 50% of their range (tape lacks commitment)

## Action when chop is confirmed

PASS. Output reasoning that names this playbook and the specific signals: 
- VWAP cross count
- Day's range as % of typical
- Day-of-week / macro context

**Optional carve-out:** SWEEP_RECLAIM_REVERSAL setups at the range extremes (prior day H/L, weekly pivots) are still tradable IF a clean reclaim prints — but no other setup type. Tighter stops and 1R targets only.

## Known anti-failure modes (i.e., reasons NOT to override this signal)

1. **Trend Pullback EMA fails on chop.** No trend to pull back into.
2. **Breakout Retest whipsaws.** Range absorbs all breakouts.
3. **Opening Drive fades.** No conviction in either direction.
4. **VWAP Rejection fails.** No extension to reject.

These are not "occasional failures" — they are the *baseline* on chop days. Death by a thousand cuts.

## US100 vs US500 nuance

US100 chop disguises itself better — micro-trends within the chop tempt entries. US500 chop is more obvious (tighter ranges). When in doubt, check US500: if it's chopping clearly, US100's apparent "trend" is likely noise and chop should still be the verdict for US100 too.

## One-line summary

*"When the day shows multiple VWAP crosses, narrow range, no macro catalyst, and bodies < 50% of range — PASS. Don't fight the chop."*
