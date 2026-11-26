-- 003_agent_signals.sql
--
-- Storage for NatGasAgent discovery-agent output: every 4H tick, whether
-- action=PASS or action=TRADE. This is a separate table from analyst_reviews
-- (which stores reviewer output) — one discovery signal may generate zero or
-- one reviewer reviews. They're linked by `reviewer_review_id`.
--
-- Trigger at the bottom mirrors tr_trades_outcome_to_reviews: when a matching
-- trade closes, the agent_signals row is auto-updated with WIN/LOSS/BREAKEVEN.

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.agent_signals', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.agent_signals (
        signal_id             VARCHAR(32)      NOT NULL PRIMARY KEY,
        generated_at          DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),

        -- Input / context
        instrument            VARCHAR(32)      NOT NULL,      -- currently only NATURALGAS
        timeframe             VARCHAR(8)       NOT NULL,      -- currently 4H
        candle_close_at       DATETIME2(3)     NOT NULL,      -- close time of the trigger bar

        -- Agent output
        action                VARCHAR(8)       NOT NULL,      -- TRADE | PASS
        direction             VARCHAR(4)       NULL,          -- BUY | SELL | NULL
        setup_type            VARCHAR(48)      NULL,          -- one of VALID_DISCOVERY_PLAYBOOKS
        entry_price           DECIMAL(18, 6)   NULL,
        stop_price            DECIMAL(18, 6)   NULL,
        target_price          DECIMAL(18, 6)   NULL,
        position_size         DECIMAL(18, 6)   NULL,
        confidence            DECIMAL(5, 3)    NULL,
        reasoning             NVARCHAR(4000)   NULL,
        tools_used            INT              NULL,
        latency_ms            INT              NULL,
        fail_open             BIT              NOT NULL DEFAULT 0,  -- agent timed out / errored

        -- Reviewer gate (set after /analyze-signal call)
        reviewer_review_id    VARCHAR(32)      NULL,          -- FK-like to analyst_reviews.review_id
        reviewer_verdict      VARCHAR(8)       NULL,          -- ALLOW | BLOCK | NULL if not called
        reviewer_reasoning    NVARCHAR(2000)   NULL,

        -- Placement outcome
        placed                BIT              NOT NULL DEFAULT 0,
        trade_id              BIGINT           NULL,          -- matches trades.trade_id
        placement_error       NVARCHAR(500)    NULL,

        -- Trade result (filled by trigger + nightly safety net)
        trade_outcome         VARCHAR(24)      NULL,          -- WIN | LOSS | BREAKEVEN | BLOCKED | NO_TRADE | NULL
        pnl_usd               DECIMAL(18, 4)   NULL,
        outcome_written_at    DATETIME2(3)     NULL,

        INDEX IX_agent_signals_generated_at      (generated_at DESC),
        INDEX IX_agent_signals_action_generated  (action, generated_at DESC),
        INDEX IX_agent_signals_trade             (trade_id) WHERE trade_id IS NOT NULL
    );
    PRINT N'Created table agent_signals';
END
ELSE
    PRINT N'Table agent_signals already exists, skipping CREATE';
GO

-- Trigger: when a trade's profit_loss transitions to populated, also update any
-- matching agent_signals row. Matches by trade_id (which we store at placement).
IF OBJECT_ID(N'dbo.tr_trades_outcome_to_agent_signals', N'TR') IS NOT NULL
    DROP TRIGGER dbo.tr_trades_outcome_to_agent_signals;
GO

CREATE TRIGGER dbo.tr_trades_outcome_to_agent_signals
ON dbo.trades
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    IF NOT UPDATE(profit_loss)
        RETURN;

    BEGIN TRY
        -- Fire on ANY meaningful profit_loss change. Re-fires to overwrite stale
        -- BREAKEVEN/$0 when the orphan-trade-monitor fills in the real PnL later.
        -- DCA-aware: if the bound trade is part of a dca_group, pnl_usd reflects the
        -- SUM across all closed entries in the group, not just this single trade.
        -- Matches on the bound trade_id OR any DCA sibling.
        ;WITH changed AS (
            SELECT i.trade_id, i.profit_loss, i.dca_group_id
            FROM inserted i
            INNER JOIN deleted d ON d.trade_id = i.trade_id
            WHERE i.profit_loss IS NOT NULL
              AND i.status = 'CLOSED'
              AND (d.profit_loss IS NULL OR d.profit_loss <> i.profit_loss)
        ),
        aggregated AS (
            SELECT c.trade_id, c.dca_group_id,
                   CASE WHEN c.dca_group_id IS NULL
                        THEN c.profit_loss
                        ELSE (SELECT SUM(t.profit_loss) FROM dbo.trades t
                              WHERE t.dca_group_id = c.dca_group_id
                                AND t.profit_loss IS NOT NULL)
                   END AS group_pnl
            FROM changed c
        )
        UPDATE ags
        SET trade_outcome      = CASE
                                    WHEN a.group_pnl > 0 THEN 'WIN'
                                    WHEN a.group_pnl < 0 THEN 'LOSS'
                                    ELSE 'BREAKEVEN'
                                 END,
            pnl_usd            = a.group_pnl,
            outcome_written_at = SYSUTCDATETIME()
        FROM dbo.agent_signals ags
        INNER JOIN aggregated a
            ON  ags.trade_id = a.trade_id
             OR (a.dca_group_id IS NOT NULL
                 AND EXISTS (SELECT 1 FROM dbo.trades sib
                             WHERE sib.trade_id = ags.trade_id
                               AND sib.dca_group_id = a.dca_group_id))
        WHERE ags.placed = 1;
    END TRY
    BEGIN CATCH
        DECLARE @msg NVARCHAR(4000) = ERROR_MESSAGE();
        RAISERROR(N'tr_trades_outcome_to_agent_signals swallowed error: %s', 10, 1, @msg) WITH NOWAIT;
    END CATCH
END
GO

PRINT N'tr_trades_outcome_to_agent_signals trigger created/replaced.';
GO
