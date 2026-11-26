"""NATURALGAS-specific prompt block: macro context + workflow steps.

Macro driver: EIA weekly natural gas storage report (Thursday 14:30 UTC).
Weather (heating/cooling demand) is the larger seasonal driver but isn't
on a fixed calendar — the agent has to read recent storage trends to
contextualize it.
"""

DISPLAY_NAME = "Natural Gas"


WORKFLOW_STEPS = """**Step 1 — Read multi-TF structure:**
- `detect_structural_sequence(NATURALGAS, DAY, 60)` — daily HH/HL state
- `detect_structural_sequence(NATURALGAS, HOUR_4, 80)` — 4H structure
- `get_higher_tf_summary(NATURALGAS)` — EMA stacks + ADX on 4H/1D/1W

**Step 2 — Find demand/supply zones:**
- `detect_support_resistance(NATURALGAS, DAY)` — strong daily zones
- `detect_support_resistance(NATURALGAS, HOUR_4)` — 4H zones near current price

**Step 3 — Check momentum + participation:**
- `detect_volume_divergence(NATURALGAS, DAY, 60)` — daily divergences
- `detect_volume_divergence(NATURALGAS, HOUR_4, 80)` — 4H divergences
  (returns regular + hidden bullish/bearish — hidden bullish (price HL, OBV LL)
   confirms HL-retest BUYs; hidden bearish confirms LH-retest SELLs)
- `get_indicator_series(NATURALGAS, HOUR_4, OBV, 20)` — cumulative flow
- `get_indicator_series(NATURALGAS, HOUR_4, RSI14, 20)` — RSI extremes
- `get_indicator_series(NATURALGAS, HOUR_4, MFI14, 20)` — volume-weighted RSI (>80 = heavy buying into trend, <20 = oversold). Useful for divergence checks.
- `get_indicator_series(NATURALGAS, HOUR_4, PVI, 20)` AND `get_indicator_series(NATURALGAS, HOUR_4, NVI, 20)` — distinguish aggressive vs passive participation:
  - PVI rising + NVI rising  → broad-based bullish move (strong)
  - PVI rising + NVI falling → aggressive buyers chasing, passive sitting out (weaker)
  - PVI falling + NVI rising → smart money accumulating quietly while crowd sells
  - PVI falling + NVI falling → broad bearish capitulation

**Step 3b — Volume Profile (price magnetism):**
- `get_volume_profile(NATURALGAS, HOUR_4, lookback_bars=60, n_bins=50)` — returns Point of Control (highest-volume bin), Value Area High/Low (70% of total volume). VAH/VAL often act as flip levels; current price inside the value area = consolidation, outside = expansion bias.

**Step 4 — Price action context:**
- `detect_candle_patterns(NATURALGAS, HOUR_4, 10)` — reversal patterns
- `fetch_historical_candles(NATURALGAS, HOUR, 30)` — recent bars

**Step 5 — Catalysts (awareness, NOT a hard block):**
- `eia_next_release(NATURALGAS)` — when is the next EIA Storage release? Note the timing in your reasoning.
- `forex_factory_calendar` — other high-impact events on the horizon"""


MACRO_CONTEXT = """**Primary catalyst: EIA Weekly Natural Gas Storage report**
- Released Thursdays at 14:30 UTC (10:30 ET)
- Surprise vs forecast can move price 2-5% in 5 minutes
- **Catalyst proximity is INFORMATIONAL, not a blocker.** If the EIA release
  is in the next few hours, NOTE it in your reasoning and factor in elevated
  event risk: prefer tighter TP1 (capture the move before the release),
  consider a smaller-confidence WATCH, or emit an exit trigger that closes
  the trade ~10 min before 14:30 UTC if you don't want to hold through it.
  If the structural setup is mediocre, PASS for setup reasons — not because
  of the calendar. Clean structural setups can and should be traded even
  with EIA approaching.

**Other drivers worth flagging in your reasoning:**
- Weather forecasts (cold snap = heating demand spike; hot summer = cooling/AC demand)
- LNG export volumes (Freeport, Sabine Pass disruptions)
- Production outages (winter freeze-offs especially in West Texas/New Mexico)
- Hurricane season disruption to Gulf production (Jun-Nov)

NG can move 3-7% in a single day on a weather forecast change — adjust
confidence/conviction in trend reads accordingly. A "downtrend intact" 4H
read can flip overnight on a cold-front forecast.

**PL floor minimum for NG (size 100):** if you emit a `position_unrealized_pl_below`
commitment, the threshold must be ≤ **-50 MXN** (i.e., `-50` or more negative).
Tighter than that and normal-range drawdown trips it. Typical NG trade has
$30-60 MXN of healthy drawdown room before structure breaks.
"""
