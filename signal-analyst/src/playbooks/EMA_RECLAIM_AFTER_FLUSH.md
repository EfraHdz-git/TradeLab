# EMA_RECLAIM_AFTER_FLUSH — Discovery Playbook

## What this setup is

A **reversal** entry on US100 / US500 after a sharp directional flush that pierces a key MA, then reclaims. Often triggered by mispriced macro reactions (Fed surprise, hot CPI overnight, geopolitical headline). The edge: panic flushes overshoot, then mean-revert hard once the algo re-pricing settles.

## Detection rules (signal TF = H1)

- A sharp directional move of ≥ 1.0% in 1–3 H1 bars, piercing a key MA on H1 (EMA50, EMA200) or daily EMA21
- Within the next 1–3 H1 bars, price reclaims the MA with a body close on the opposite side of the MA
- The flush bar(s) include a high-volume capitulation candle (volume > 2× 20-bar avg)
- Reclaim bar closes ≥ 30% beyond the MA (decisive, not just touching)
- VIX spiked on flush AND is now rolling over (drop > 1.5 points from the spike high)

## Quality bar — HIGH quality when

- Underlying breadth on flush was extreme (advance/decline < -3:1 on a flush down)
- Reclaim happens within 2 H1 bars of the flush low/high (fast re-pricing)
- US100 (higher beta = deeper flushes, faster reclaims)
- Macro driver is identifiable (Fed surprise, CPI miss) — sets up the mispricing
- VIX dropping > 2 points from spike (panic clearly subsiding)

## Quality bar — LOW quality when

- Slow grind flush (not sharp) — usually distribution, not panic
- Reclaim during low-volume hours (lunch 17:00–18:00 UTC)
- Flush was actually the start of a multi-day downtrend (no real mispricing)
- VIX not coming off (panic not yet absorbed)

## Known failure modes

1. **First reclaim fails.** Common on strong macro flushes — wait for second test of MA from above (long reclaim) before entering.
2. **Slow grind flush.** No panic candle, just slow distribution — reclaim doesn't materialize.
3. **Reclaim during lunch.** Low-volume window produces a fake reclaim that fades into power hour.

## Entry / Stop / Target

- **Entry:** on reclaim bar close, OR on first M15 pullback to the MA after the reclaim
- **Stop:** below the flush low (long reclaim) or above flush high (short reclaim)
- **Target:** pre-flush price level (full retrace); scale 50% at 50% retrace

## Red flags

- No panic candle (volume < 1.5× avg on flush bar)
- Lunch-hour reclaim (17:00–18:00 UTC)
- VIX not coming off
- Reclaim against the daily trend with no macro mispricing identifiable

## One-line summary

*"After a sharp panic flush through a key MA with capitulation volume, take the reclaim bar — especially on US100 with VIX rolling over and an identifiable Fed/CPI mispricing trigger."*
