# OPEC_HEADLINE_FADE — Discovery Playbook

## What this setup is

A **fade-the-headline** entry on OIL_CRUDE (WTI) when an OPEC/Saudi/Russia comment or statement creates a 2–4 ATR H1 bar spike. Single-source headlines (statements, comments) tend to fade once the immediate algorithmic reaction completes — most aren't actual policy changes. The edge: trade against the over-reaction at an HTF level.

## Detection rules (signal TF = H1)

- A news-driven H1 bar with range > 2.5× 20-bar ATR within the last 1–3 H1 bars
- The headline source is identifiable as a statement/comment (not a confirmed policy decision: meeting outcome, official communique, or production change announcement)
- Spike has reached a pre-marked HTF level (prior week H/L, monthly pivot, $5 round number) — don't fade into open air
- A reversal candle (engulfing or pin) prints after the spike
- RSI(14) on H1 > 70 (long fade = short setup) or < 30 (short fade = long setup)

## Quality bar — HIGH quality when

- Spike reached AND rejected a clean HTF level
- Reversal candle volume ≥ prior bar volume
- Headline is a single source with no confirming follow-up within 30 min
- Time of day: London or NY session (avoid Asian-session fades)
- DXY did not move in alignment with the spike (no macro confirmation)

## Quality bar — LOW quality when

- Multiple coordinated headlines (Saudi + Russia + OPEC chorus = real signal, fades fail)
- Spike during pre-EIA Wednesday morning (positioning into the print)
- Spike < 1.5× ATR (not really a fade-worthy overreaction)
- HTF level is weak (single touch, recent)

## Known failure modes

1. **Confirming follow-up.** Saudi statement followed by Russia confirmation = trend, not fade. Wait 30+ min after first headline before fading.
2. **Fading a trend day.** Spike is the start of a multi-bar move; reversal candle fails.
3. **Thin liquidity.** Asian-session fades whipsaw on low volume.
4. **Real policy change misread as comment.** Production-cut announcement gets faded as a "statement" — costly.

## Entry / Stop / Target

- **Entry:** close of the reversal candle
- **Stop:** beyond the spike extreme + 0.3 ATR
- **Target:** 50–61.8% Fib retrace of the spike; partial at 1.0R

## Red flags

- Multiple coordinated headlines from different OPEC members
- Spike coincides with EIA window (Wed 14:00–15:30 UTC)
- DXY moving in the same direction as the spike (macro driver alignment)
- Asian session — thin book invites continuation, not fade

## One-line summary

*"Fade single-source OPEC commentary spikes at HTF levels — but never fade coordinated headlines or fade into a trend day."*
