# FOMC_REVERSAL — Discovery Playbook

## What this setup is

A **fade-the-FOMC-reaction** entry on US100 / US500. The Fed announcement (18:00 UTC, 14:00 ET) and Powell presser (18:30 UTC) often produce sharp algorithmic reactions in the first 15–30 min, then partially or fully retrace within 60–120 min as the broader market digests the actual hawkishness/dovishness. The edge: trade the second move (the digestion) rather than the first (the algo over-reaction).

**Only valid on FOMC days.** ~8 per year.

## Detection rules (signal TF = M15 for entry timing, H1 for context)

- FOMC announcement was at 18:00 UTC OR Powell presser was at 18:30 UTC today
- Initial 15–30 min reaction printed a directional move ≥ 0.7%
- Within the next 60–120 min, price has retraced ≥ 50% of the initial reaction
- The "second reaction" (often the 18:30 presser if the announcement was 18:00) contradicts or qualifies the first
- Bond market (TLT or 10Y yield) showing reversal signal first (yields back below their post-announcement extreme)
- Reversal candle prints near the pre-announcement structural level (where market was sitting at 17:55 UTC)

## Quality bar — HIGH quality when

- Initial move was 0.7%–1.5% (clear over-reaction, not panic)
- Powell qualified or contradicted the announcement (statement vs presser divergence)
- Bond market reversed first (yield reversion confirms equity reversion)
- Pre-announcement structural level is visible and well-defined
- US100 (higher rate sensitivity = bigger over-reactions, bigger reversals)

## Quality bar — LOW quality when

- "Real signal" Fed (surprise rate cut/hike, dovish/hawkish shift): no retrace; trend continues
- Initial move < 0.5% (no real over-reaction to fade)
- Powell presser doubles down on the announcement direction
- Quiet "as expected" Fed — rate decision matched consensus, statement matched prior dot plot

## Known failure modes

1. **Real Fed signal.** Surprise rate decision or hawkish/dovish pivot — no reversal, trend continues all session. Recognizable when bond market doesn't reverse.
2. **Powell doubles down.** Presser confirms announcement direction; reversal candle fails.
3. **Quiet Fed.** No real reaction to fade; market chops.

## Entry / Stop / Target

- **Entry:** first M15 reversal bar after the initial move, with confirmation from a higher-timeframe rejection candle. Best entry: pullback to pre-announcement price level.
- **Stop:** beyond the post-announcement extreme
- **Target:** pre-announcement open (full retrace); scale at 50% retrace

## Red flags

- Bond market not reversing (yields not coming off post-announcement extreme)
- Powell presser doubling down on initial reaction
- Initial move < 0.5% (no fade-worthy over-reaction)
- Surprise dot plot or rate change

## One-line summary

*"On FOMC days, fade the initial 0.7–1.5% algorithmic reaction once Powell qualifies or bonds reverse — preferring US100 for the wider over-reaction, US500 for reliability."*
