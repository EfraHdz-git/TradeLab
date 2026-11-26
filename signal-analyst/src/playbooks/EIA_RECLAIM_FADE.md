# EIA_RECLAIM_FADE — Discovery Playbook

## What this setup is

A **fade-the-news** entry on OIL_CRUDE (WTI) following the EIA Weekly Petroleum Status Report (released Wednesdays at 14:30 UTC). The release prints a wide-range bar that breaks a prior structural level on the inventory surprise; within 1–3 H1 bars price reverses and reclaims. The edge mirrors NG storage-fade: most inventory surprises are noise vs the multi-week range — the initial spike overshoots and mean-reverts.

**Only valid Wednesdays 14:30 UTC – 17:30 UTC.** Outside that window, do not propose this setup.

## Detection rules (signal TF = H1)

- The 14:30 UTC H1 bar printed a range > 2.5× the prior 20-bar ATR
- That bar broke a clearly visible HTF level: 1D swing, prior week H/L, or $1 round number ($70, $75, $80)
- Within the next 1–3 H1 bars, price prints a reversal candle AND closes back through the broken level by ≥ 25% of the breach distance
- Reclaim bar's body > 50% of its total range
- Move conflicts with the HTF trend that was in place before the print (HTF-aligned reclaim)
- No follow-on oil news (OPEC, Saudi, geopolitical) within the reclaim window

## Quality bar — HIGH quality when

- Crude inventory surprise vs consensus < ±2 million barrels (modest)
- Reclaim bar volume > 1.4× 20-bar SMA
- Reclaimed level had ≥ 2 prior touches
- Distillate / gasoline numbers align with the crude surprise (cohesive print, not mixed)
- No major refinery utilization shift in the report

## Quality bar — LOW quality when

- Surprise > ±5 million barrels (large surprises tend to trend)
- Reclaim happens during the 17:00 UTC handoff window (London close = thin liquidity)
- Mixed report (crude bullish, products bearish) — direction unclear, fades unreliable
- DXY moved hard in the same direction as the crude move (macro driver, not inventory-driver)

## Known failure modes

1. **Real fundamental surprise.** > 5 million barrel miss reflects actual supply/demand change; fade fails as trend extends.
2. **Mixed-print confusion.** Crude bullish but products bearish → fade direction ambiguous; market chops rather than reverses.
3. **OPEC follow-up.** Saudi/Russia statement same afternoon overrides the inventory reaction.

## Entry / Stop / Target

- **Entry:** close of the reclaim bar
- **Stop:** beyond the impulse-bar extreme + 0.3 ATR
- **Target:** pre-news H1 close (full retrace); partial at 1.0R

## Red flags

- Inventory surprise > ±5 million barrels
- Mixed-direction print (crude vs distillate vs gasoline)
- OPEC/Saudi/Russia headline already on wires
- DXY moved > 0.5% in same direction as crude move (macro driver dominates)

## One-line summary

*"After the Wednesday EIA petroleum spike, fade the move when price reclaims the broken level — but only on modest, single-direction surprises with no oil-specific news follow-on."*
