# VWAP_REJECTION — Discovery Playbook

## What this setup is

A **trend-continuation** entry on US100 / US500 when price has traveled an extended distance from session VWAP, then pulls back to VWAP and rejects. Institutional execution algorithms defend VWAP — first touch after extension is the highest-probability rejection. The edge: trade the rejection in the direction of the prior trend.

## Detection rules (signal TF = H1)

- Session VWAP slope confirms the prior H1 trend direction (≥ 30 degrees visually)
- Price has traveled ≥ 1.5× ATR(14)/H1 from VWAP, OR ≥ 1.0% from VWAP
- Price has now returned to VWAP (touch or near-touch within 0.2 ATR)
- Current H1 bar prints a rejection: wick into VWAP, body closes back in trend direction
- Rejection candle range > average of prior 5 bars
- This is the FIRST touch of VWAP after the extension (subsequent touches less reliable)
- Volume cluster visible at VWAP (institutional defense)

## Quality bar — HIGH quality when

- VWAP slope is steep (> 45 degrees visually — strong trend)
- US500 (more reliable VWAP defense via broader institutional flow)
- Rejection candle wick > 50% of total range (clean rejection, not weak doji)
- Time of day: mid-session 14:30–18:30 UTC (institutional VWAP-execution active)
- Both US100 and US500 in same trend direction

## Quality bar — LOW quality when

- VWAP "consolidation" — price chops around VWAP for 4+ bars (no rejection, just balance)
- Late-session VWAP touches (after 19:00 UTC) — power-hour flow distorts
- VWAP sloped opposite to short-term H1 trend (conflicting signals)
- Second or third VWAP touch after extension (institutional defense weakens)
- US100 only (more violent moves through VWAP)

## Known failure modes

1. **VWAP balance, not rejection.** Price comes to VWAP and chops around it for 4+ bars — abandon, no real institutional defense.
2. **Power hour distortion.** Late-day VWAP touches get whipsawed by hedging / rebalance flow.
3. **Multi-touch VWAP.** First touch defended; second or third touch breaks through (institutions stepped aside).

## Entry / Stop / Target

- **Entry:** stop-entry 1 tick in the rejection direction on the rejection bar's close
- **Stop:** beyond VWAP + 0.2 ATR buffer
- **Target:** prior session extreme in trend direction; scale 50% at 1R

## Red flags

- VWAP balance pattern (4+ bar chop around VWAP)
- After 19:00 UTC (power hour distortion)
- VWAP slope opposite short-term H1 trend
- This is the 3rd+ touch of VWAP

## One-line summary

*"On a strong trend day with VWAP sloping steeply, take the first H1 rejection at VWAP — preferring US500 for reliability, US100 for size, between 14:30 and 18:30 UTC."*
