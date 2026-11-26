"""Nightly backfill: join closed trades → analyst_reviews → write trade outcomes.

Populates the outcome columns on analyst_reviews so `recall_similar_past_reviews`
can surface "last time the agent said ALLOW on this pattern, the trade {won/lost}
${n}". Without this job, those columns stay NULL forever.

Matching heuristic:
- ALLOW verdicts: find trades.trade_id where (instrument, direction, status='CLOSED')
  and trade.entry_time is within [triggered_at, triggered_at + 30 min]. Pick the
  earliest. Write WIN/LOSS/BREAKEVEN based on profit_loss sign.
- BLOCK verdicts: mark 'BLOCKED' (no trade was placed; pnl_usd left NULL).
- Fail-open ALLOW verdicts are treated like normal ALLOWs.

Safe to re-run. Only touches rows with matched_trade_id IS NULL. Logs a summary.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone

from ..db import DbUnavailable, execute, fetchall

log = logging.getLogger("backfill_outcomes")


SELECT_UNMATCHED_SQL = """
    SELECT review_id, instrument, direction, triggered_at, verdict
    FROM analyst_reviews
    WHERE matched_trade_id IS NULL
      AND trade_outcome IS NULL
    ORDER BY triggered_at ASC
"""

# Find the first trade (OPEN or CLOSED) that plausibly corresponds to a given review.
# entry_time must fall within [triggered_at, triggered_at + 30min]. We include OPEN
# trades so the backfill doesn't falsely mark NO_TRADE for a review whose trade is
# still running — instead we leave the outcome NULL and let the trigger (or a later
# backfill run) fill it in once the trade closes.
MATCH_TRADE_SQL = """
    SELECT TOP 1 trade_id, profit_loss, entry_time, exit_time, status
    FROM trades
    WHERE instrument = ?
      AND direction = ?
      AND entry_time >= ?
      AND entry_time <= DATEADD(minute, 30, ?)
    ORDER BY entry_time ASC
"""

UPDATE_ALLOW_WITH_TRADE_SQL = """
    UPDATE analyst_reviews
    SET matched_trade_id = ?,
        trade_outcome    = ?,
        pnl_usd          = ?,
        outcome_written_at = SYSUTCDATETIME()
    WHERE review_id = ?
"""

UPDATE_BLOCK_SQL = """
    UPDATE analyst_reviews
    SET trade_outcome = 'BLOCKED',
        outcome_written_at = SYSUTCDATETIME()
    WHERE review_id = ?
"""


def _outcome_from_pnl(pnl: float | None) -> str:
    if pnl is None:
        return "UNKNOWN"
    if pnl > 0:
        return "WIN"
    if pnl < 0:
        return "LOSS"
    return "BREAKEVEN"


def run() -> dict[str, int]:
    """Do one backfill pass. Returns counts for logging."""
    counts = {"scanned": 0, "matched_won": 0, "matched_lost": 0, "matched_be": 0,
              "blocked": 0, "no_trade_found": 0, "errors": 0}

    try:
        reviews = fetchall(SELECT_UNMATCHED_SQL)
    except DbUnavailable as e:
        log.error("DB unavailable: %s", e)
        return counts

    counts["scanned"] = len(reviews)
    log.info("scanned %d unmatched reviews", counts["scanned"])

    for r in reviews:
        review_id = r["review_id"]
        verdict = r["verdict"]
        try:
            if verdict == "BLOCK":
                execute(UPDATE_BLOCK_SQL, (review_id,))
                counts["blocked"] += 1
                continue

            # ALLOW (incl. fail-open ALLOW) — try to match a trade
            hit = fetchall(
                MATCH_TRADE_SQL,
                (r["instrument"], r["direction"], r["triggered_at"], r["triggered_at"]),
            )
            if not hit:
                # No trade at all within window — mark NO_TRADE so we don't re-scan nightly.
                execute(
                    "UPDATE analyst_reviews SET trade_outcome = 'NO_TRADE', "
                    "outcome_written_at = SYSUTCDATETIME() WHERE review_id = ?",
                    (review_id,),
                )
                counts["no_trade_found"] += 1
                continue

            t = hit[0]
            if t["status"] != "CLOSED":
                # Trade exists but is still OPEN — leave outcome NULL so next run (or
                # the trigger, once the trade closes) writes the real outcome.
                counts.setdefault("open_skipped", 0)
                counts["open_skipped"] += 1
                continue

            pnl = float(t["profit_loss"]) if t["profit_loss"] is not None else None
            outcome = _outcome_from_pnl(pnl)
            execute(
                UPDATE_ALLOW_WITH_TRADE_SQL,
                (int(t["trade_id"]), outcome, pnl, review_id),
            )
            if outcome == "WIN":
                counts["matched_won"] += 1
            elif outcome == "LOSS":
                counts["matched_lost"] += 1
            else:
                counts["matched_be"] += 1
        except Exception as e:
            log.warning("failed to backfill review %s: %s", review_id, e)
            counts["errors"] += 1

    log.info(
        "backfill done: scanned=%d matched_won=%d matched_lost=%d matched_be=%d "
        "blocked=%d no_trade=%d open_skipped=%d errors=%d",
        counts["scanned"], counts["matched_won"], counts["matched_lost"],
        counts["matched_be"], counts["blocked"], counts["no_trade_found"],
        counts.get("open_skipped", 0), counts["errors"],
    )
    return counts


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log.info("backfill_outcomes start at %s UTC", datetime.now(timezone.utc).isoformat())
    counts = run()
    return 0 if counts["errors"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
