"""US500-specific prompt block: macro context + workflow steps.

Macro driver: FOMC rate decisions, CPI prints, NFP. Equity indices are
also sensitive to earnings season (Apr/Jul/Oct/Jan), VIX regime, and
intraday sentiment shifts. Less weekly EIA-style calendar than commodities.
"""

DISPLAY_NAME = "S&P 500 Index"


WORKFLOW_STEPS = """**Step 1 — Read multi-TF structure:**
- `detect_structural_sequence(US500, DAY, 60)` — daily HH/HL state
- `detect_structural_sequence(US500, HOUR_4, 80)` — 4H structure
- `get_higher_tf_summary(US500)` — EMA stacks + ADX on 4H/1D/1W

**Step 2 — Find demand/supply zones:**
- `detect_support_resistance(US500, DAY)` — strong daily zones
- `detect_support_resistance(US500, HOUR_4)` — 4H zones near current price

**Step 3 — Check momentum:**
- `detect_volume_divergence(US500, DAY, 60)` — daily divergences
- `detect_volume_divergence(US500, HOUR_4, 80)` — 4H divergences
- `get_indicator_series(US500, HOUR_4, OBV, 20)` — cumulative flow
- `get_indicator_series(US500, HOUR_4, RSI14, 20)` — RSI extremes

**Step 4 — Price action context:**
- `detect_candle_patterns(US500, HOUR_4, 10)` — reversal patterns
- `fetch_historical_candles(US500, HOUR, 30)` — recent bars

**Step 5 — Catalysts (awareness, NOT a hard block):**
- `forex_factory_calendar` — note any FOMC / CPI / NFP / PPI within the next few hours"""


MACRO_CONTEXT = """**Primary catalysts (informational — factor into trade design, NOT auto-blockers):**
- **FOMC rate decisions** — 8 per year, 18:00 UTC on Wed; statement + presser
  Press conference at 18:30 UTC. Indices can swing 1-3% in 10 minutes.
- **CPI (Consumer Price Index)** — monthly, ~12:30 UTC. Surprise vs forecast
  is THE most-watched data point for rate path expectations.
- **NFP (Non-Farm Payrolls)** — first Friday of month, 12:30 UTC. Jobs surprise
  shifts rate path and risk appetite.
- **PPI** — usually day before CPI, 12:30 UTC.

**How to handle catalyst proximity:** NOTE the timing + forecast in your reasoning,
and pick ONE of: (a) tighter TP1 to capture the move before release, (b) lower
confidence WATCH to reflect the risk, (c) a time-based exit ~10 min before the
release if you don't want to hold through it. Clean structural setups can be
traded with a catalyst pending; only PASS if the setup itself is mediocre.

**Other drivers:**
- **VIX regime**: VIX <15 = low-vol grind (small TPs realistic), VIX >25 = chop
- **Earnings season** (Apr/Jul/Oct/Jan): mega-cap names report after-hours;
  index gaps open next morning. Avoid trading 2-3 days into a major name's release.
- **Bond yields (10Y)**: yields up sharply = equity selloff (especially tech).
  No tool for yields here — note if recent action looks rate-driven.

**Trading hours**: US500 in this pipeline trades 13:30-17:30 UTC — the first
4 hours of NYSE cash hours, where liquidity and trend conviction are highest.
Pre-market and post-noon (NY time) chop have thin liquidity and frequent false breaks.

US500 typical M15 ATR: 8-15 points in calm tape, 25-40 on event days.
TP1 of 5-10 points is reasonable for structural setups; TP2 can be 12-20.

**PL floor minimum for US500 (size 0.05):** if you emit a `position_unrealized_pl_below`
commitment, the threshold must be ≤ **-10 MXN**. Tighter than that and a single
M15 wick trips it.
"""
