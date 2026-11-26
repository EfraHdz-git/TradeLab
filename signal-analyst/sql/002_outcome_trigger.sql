-- 002_outcome_trigger.sql
--
-- Real-time outcome writeback. When a trade's profit_loss column transitions
-- from NULL (still open) to a value (just closed), this trigger updates the
-- matching analyst_reviews row with the trade outcome immediately — no
-- waiting for the nightly batch.
--
-- Rationale: the trading window is 07:00-15:00 UTC with ~1-3h holds. Waiting
-- for a 20:00 UTC backfill means the agent can't see outcomes of earlier
-- trades during the same trading window. With this trigger, a trade closing
-- at 10:00 UTC is visible to the 10:05 UTC signal's recall_similar_past_reviews
-- tool call.
--
-- The nightly backfill (src/jobs/backfill_outcomes.py) remains as a safety
-- net for BLOCK rows, NO_TRADE cases, and any stragglers the trigger missed.
--
-- Critical: wrapped in TRY/CATCH so a trigger error never rolls back the
-- trade-close UPDATE itself. If the outcome write fails, the trade still
-- closes cleanly and the nightly batch will pick up the review later.

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.tr_trades_outcome_to_reviews', N'TR') IS NOT NULL
    DROP TRIGGER dbo.tr_trades_outcome_to_reviews;
GO

CREATE TRIGGER dbo.tr_trades_outcome_to_reviews
ON dbo.trades
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    -- Fast exit: only act when profit_loss was actually one of the changed columns
    IF NOT UPDATE(profit_loss)
        RETURN;

    BEGIN TRY
        -- Fire on ANY meaningful profit_loss change to a CLOSED trade.
        -- Handles three flows:
        --   (a) Normal single-trade close: NULL -> value in one UPDATE.
        --   (b) Orphan recovery: NULL -> 0 (intermediate), then 0 -> real value later.
        --   (c) DCA groups: a single signal may have up to 3 separate trade rows sharing
        --       the same dca_group_id. The review's pnl_usd must reflect SUM across all
        --       closed entries, not just the first one to close. Each entry's close
        --       fires this trigger, and we keep updating the review with the current
        --       running total until the whole group is done.
        ;WITH changed AS (
            SELECT i.trade_id, i.instrument, i.direction, i.entry_time, i.profit_loss, i.dca_group_id
            FROM inserted i
            INNER JOIN deleted d ON d.trade_id = i.trade_id
            WHERE i.profit_loss IS NOT NULL
              AND i.status = 'CLOSED'
              AND (d.profit_loss IS NULL OR d.profit_loss <> i.profit_loss)
        ),
        aggregated AS (
            SELECT c.trade_id, c.instrument, c.direction, c.entry_time, c.dca_group_id,
                   -- For DCA groups: SUM across every closed entry in the group.
                   -- For single trades (dca_group_id NULL): use this trade's profit_loss.
                   CASE WHEN c.dca_group_id IS NULL
                        THEN c.profit_loss
                        ELSE (SELECT SUM(t.profit_loss) FROM dbo.trades t
                              WHERE t.dca_group_id = c.dca_group_id
                                AND t.profit_loss IS NOT NULL)
                   END AS group_pnl
            FROM changed c
        )
        UPDATE ar
        SET matched_trade_id   = COALESCE(ar.matched_trade_id, a.trade_id),
            trade_outcome      = CASE
                                    WHEN a.group_pnl > 0 THEN 'WIN'
                                    WHEN a.group_pnl < 0 THEN 'LOSS'
                                    ELSE 'BREAKEVEN'
                                 END,
            pnl_usd            = a.group_pnl,
            outcome_written_at = SYSUTCDATETIME()
        FROM dbo.analyst_reviews ar
        INNER JOIN aggregated a
            ON  -- Fresh match: no trade yet bound to this review
                (ar.matched_trade_id IS NULL
                 AND a.instrument = ar.instrument
                 AND a.direction  = ar.direction
                 AND a.entry_time BETWEEN ar.triggered_at
                                      AND DATEADD(minute, 30, ar.triggered_at))
             -- Or already bound to this exact trade (re-fire on orphan recovery)
             OR ar.matched_trade_id = a.trade_id
             -- Or bound to a DCA sibling: a different entry in the same group just closed
             OR (a.dca_group_id IS NOT NULL
                 AND EXISTS (SELECT 1 FROM dbo.trades sib
                             WHERE sib.trade_id = ar.matched_trade_id
                               AND sib.dca_group_id = a.dca_group_id))
        WHERE ar.verdict = 'ALLOW';
    END TRY
    BEGIN CATCH
        -- Swallow errors. A trade MUST close even if the outcome write fails.
        -- Surfaces as a SQL Server message but does not roll back the trade update.
        DECLARE @msg NVARCHAR(4000) = ERROR_MESSAGE();
        RAISERROR(N'tr_trades_outcome_to_reviews swallowed error: %s', 10, 1, @msg) WITH NOWAIT;
    END CATCH
END
GO

PRINT N'tr_trades_outcome_to_reviews trigger created/replaced successfully.';
GO
