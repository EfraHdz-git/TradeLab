# TradeLab — Event Detection Rules (authoritative reference)

This is a verbatim copy of the rules used by TradeLab's training-dataset
generator for the XGBoost event-entry classifiers (GASBERT, USOII, LOI, QUINI,
GOI, SILVIO, COOP, RUS, LIBRA, YENI, DUS).

**Source:** `event_detection_rules.txt` (maintained by Efraim, last updated prior
to 2026-04-22). This file lives alongside the playbooks in `src/playbooks/` —
playbooks *interpret* these rules for the agent; this file is the ground truth.

Every event type emitted by the detector corresponds to exactly one playbook
file. The agent loads the playbook matching `signal.ml_output.event_type` via
the `get_event_playbook` tool.

---

## Global rules (apply to every event)

- Candles: HOUR resolution, loaded from `historical_candles` SQL table
- WARMUP: first 50 candles skipped (insufficient indicator history)
- `has_indicators(i)`: ATR14, RSI14, EMA9, EMA21, EMA50 must all be non-NaN
- `has_structure(i)`: `last_swing_high_price` AND `last_swing_low_price` non-NaN
- `cur_atr = ATR14[i]`; events require `cur_atr > 0`
- `DEDUP_WINDOW = 2` candles — same (event_type, direction) blocked for 2 bars
  after firing to prevent spam
- No lookahead: indicators, swing structure, range state all computed causally
  using only data up to bar `i`

## Event coverage per model

|            | EMA9_BNC | EMA21_BNC | EMA50_BNC | BOS | RANGE | SWEEP | MOM | SESS | CROSS | RSI |
|------------|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| GASBERT (NATURALGAS) | X | X | X | X | X | X | X | X | X | X |
| USOII   (OIL_CRUDE)  | X | X | X | X | X | X | X | X | X | X |
| LOI     (US100)      | X | X | X | X | X | X | X | X | X | X |
| QUINI   (US500)      | X | X | X | X | X | X | X | X | X | X |
| GOI     (GOLD)       | X | X | X | X | X | X | X | X | X | X |
| SILVIO  (SILVER)     | X | X | – | X | X | X | X | – | X | – |
| COOP    (COPPER)     | X | X | X | X | X | X | X | X | X | X |
| RUS     (EURUSD)     | X | X | X | X | X | X | X | X | X | X |
| LIBRA   (GBPUSD)     | X | X | X | X | X | X | X | X | X | X |
| YENI v2 (USDJPY)     | X | X | X | X | X | X | X | X | X | – |
| DUS v2  (AUDUSD)     | X | X | X | X | X | X | X | X | X | – |

Typical event distribution across all models:
- EMA9_BOUNCE ≈ 24%
- EMA21_BOUNCE ≈ 14%
- BOS_BREAKOUT ≈ 14%
- SWEEP_RECLAIM ≈ 14%
- MOMENTUM_EXPANSION ≈ 10%
- RANGE_BREAKOUT ≈ 7%
- EMA50_BOUNCE ≈ 8%
- SESSION_IMPULSE ≈ 5%
- EMA_CROSSOVER ≈ 3%
- RSI_REVERSAL ≈ 3% (where active)

## Labeling — what makes an event "good"

For each emitted event at bar `i`, the label generator simulates forward `HORIZON` bars:

```
tier1_move     = TIER1_MULT * ATR[i]         # reward target
hard_stop_move = HARD_STOP_PCT * price       # max loss (emergency)

for fi in 1..HORIZON:
    if price reaches tier1 first    -> label = 'good'
    elif price hits hard_stop first -> label = 'bad'
    elif both in same candle        -> label = 'ambiguous'
    elif HORIZON expires            -> label = 'timeout'
```

Current parameters (YENI/DUS v2):
- `HORIZON = 6` candles (6 hours)
- `TIER1_MULT = 0.75 * ATR`
- `HARD_STOP_PCT = 0.75%` of entry price

So positive-label trades typically play out within ~6 hours, reaching a reward
of 0.75 ATR before hitting the 0.75% hard stop. Keep this expected holding
window in mind when weighing calendar events.
