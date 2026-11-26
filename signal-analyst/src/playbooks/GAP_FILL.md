# GAP_FILL — Discovery Playbook

## What this setup is

A **fade-the-gap** entry on US100 / US500 when the cash open prints a gap vs the prior NY close. Statistical edge: small gaps (< 0.30%) fill ~70% of the time intraday; medium gaps (0.30–0.60%) ~50%; large gaps (> 1.0%) < 30% same day and often signal trend (don't fade). The edge: fade unexplained gaps in the opposite direction of the daily trend.

## Detection rules (signal TF = H1, with M15 entry timing)

- Cash open is at 13:30 UTC; compute gap = (open price − prior NY close) / prior NY close
- |Gap| between 0.20% and 1.00% (sweet spot — large gaps trend, tiny gaps too small for R)
- Gap is OPPOSITE the H1 trend on the daily chart (gaps WITH the trend rarely fill)
- No identifiable earnings/macro driver explaining the gap (unexplained gaps fill more reliably)
- The first H1 bar (13:00–14:00 UTC straddles open) shows partial fade — close inside the gap
- VWAP from cash open sits between the gap and prior close (acts as fill magnet)

## Quality bar — HIGH quality when

- Gap 0.30%–0.60% (medium-size sweet spot)
- US500 (lower beta) — gap fills more reliably across all sizes
- Mon / Tue / Wed open (later-week gaps fade less reliably)
- Daily trend strongly opposite the gap direction
- VIX rising (gap-up fade) or falling (gap-down fade) — risk-off / risk-on confirmation

## Quality bar — LOW quality when

- Gap > 1.0% — likely "gap and go" on news; do not fade
- Gap with the daily trend (continuation, not reversion)
- Single-name driver (NVDA earnings dragging US100) — gap-and-go more common
- Friday open (weekend hedging flow distorts fades)

## Known failure modes

1. **Gap and go.** Large gap (> 1%) on a real catalyst extends rather than fills. Hard rule: no fades > 1%.
2. **Gap-and-trend.** Gap holds for first 30 min then extends; abandon the fade if no fill attempt by 14:30 UTC.
3. **Earnings-week US100 gaps.** US100 has wider, less-predictable gaps when megacaps reported the night before.

## Entry / Stop / Target

- **Entry:** first M15 rejection back into the gap (M15 lower-high after gap-up; higher-low after gap-down)
- **Stop:** beyond the cash-open extreme by 0.1 ATR
- **Target:** prior NY close (full fill); scale 50% at 50% fill

## Red flags

- Gap > 1.0% (likely trend, not fade)
- Identifiable news driver (earnings, geopolitical, surprise data)
- Friday or holiday-week open
- Daily trend matches the gap direction

## One-line summary

*"Fade gaps of 0.20–1.00% that go against the daily trend with no identifiable news driver — using US500 preferred over US100, and Mon–Wed sessions only."*
