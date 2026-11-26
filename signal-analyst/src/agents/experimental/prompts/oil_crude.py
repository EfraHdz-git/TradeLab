"""OIL_CRUDE-specific prompt block: macro context + workflow steps.

Macro driver: EIA Weekly Petroleum Status report (Wednesday 15:30 UTC),
plus OPEC+ meetings and supply/demand shocks. Crude is also sensitive to
USD strength (DXY) — a strong dollar pressures oil.
"""

DISPLAY_NAME = "WTI Crude Oil"


WORKFLOW_STEPS = """**Step 1 — Read multi-TF structure:**
- `detect_structural_sequence(OIL_CRUDE, DAY, 60)` — daily HH/HL state
- `detect_structural_sequence(OIL_CRUDE, HOUR_4, 80)` — 4H structure
- `get_higher_tf_summary(OIL_CRUDE)` — EMA stacks + ADX on 4H/1D/1W

**Step 2 — Find demand/supply zones:**
- `detect_support_resistance(OIL_CRUDE, DAY)` — strong daily zones
- `detect_support_resistance(OIL_CRUDE, HOUR_4)` — 4H zones near current price

**Step 3 — Check momentum:**
- `detect_volume_divergence(OIL_CRUDE, DAY, 60)` — daily divergences
- `detect_volume_divergence(OIL_CRUDE, HOUR_4, 80)` — 4H divergences
- `get_indicator_series(OIL_CRUDE, HOUR_4, OBV, 20)` — cumulative flow
- `get_indicator_series(OIL_CRUDE, HOUR_4, RSI14, 20)` — RSI extremes

**Step 4 — Price action context:**
- `detect_candle_patterns(OIL_CRUDE, HOUR_4, 10)` — reversal patterns
- `fetch_historical_candles(OIL_CRUDE, HOUR, 30)` — recent bars

**Step 5 — Catalysts (awareness, NOT a hard block):**
- `eia_next_release(OIL_CRUDE)` — when is the next EIA Crude release? Note it in reasoning.
- `forex_factory_calendar` — OPEC meetings, FOMC affecting DXY, geopolitical events"""


MACRO_CONTEXT = """**Primary catalyst: EIA Weekly Petroleum Status report**
- Released Wednesdays at 15:30 UTC (10:30 ET); Thursdays if Monday is a US holiday
- Crude inventory surprise (vs API number released Tuesday night) moves price 1-3%
- **Catalyst proximity is INFORMATIONAL, not a blocker.** Within ±4h of EIA:
  factor in elevated event risk — tighter TP1, smaller-confidence WATCH, or
  a time-based exit ~10 min before release if you'd rather not hold through it.
  A clean structural setup can still be traded; only PASS if the setup itself
  is mediocre.

**Other major drivers:**
- OPEC+ meetings (especially Joint Ministerial Monitoring Committee — JMMC)
  Production cut/extension decisions move oil 5%+ instantly
- Cushing, OK inventory (the WTI delivery hub) — if Cushing fills, contango widens
- Strait of Hormuz / Suez geopolitical risk premium
- USD strength (DXY): oil is dollar-denominated; strong USD = oil headwind
- Hurricane season impact on Gulf refineries (Jun-Nov)

WTI typical daily range: $1-2 in calm tape, $3-5 on event days. Adjust TP
distance accordingly — TP1 at ~$0.50-1 from entry is reasonable for
structural setups; TP2 can be the further zone within the daily range.

**PL floor minimum for OIL (size 5):** if you emit a `position_unrealized_pl_below`
commitment, the threshold must be ≤ **-30 MXN**. Tighter than that and normal
intra-trade noise trips it. The OIL trade from 2026-06-04 closed at -$8 on a
pl_floor_minus8_bleed_guard within 30 min — that's the bug. Give the trade
room: -30 MXN minimum.
"""
