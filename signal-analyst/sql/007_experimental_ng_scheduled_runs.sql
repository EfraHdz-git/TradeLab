-- 007_experimental_ng_scheduled_runs.sql
--
-- Logs every scheduled scout fire (auto-runs by the systemd timer), independent
-- of whether the agent emitted TRADE, PASS, or got short-circuited by a pre-flight
-- guard. Lets the user see the COMPLETE scheduled history of "what did the scout
-- decide every hour" — including the cases that didn't make it to trade placement.
--
-- Distinct from:
--   - experimental_ng_trades       — only TRADE proposals that actually got placed
--   - experimental_ng_exit_reviews — exit-agent decisions on open positions
--   - POST /experimental-ng/run    — manual on-demand runs are NOT persisted here
--                                    (they're explicitly user-requested, no history value)

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.experimental_ng_scheduled_runs', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.experimental_ng_scheduled_runs (
        run_id                 VARCHAR(40)      NOT NULL PRIMARY KEY,
        ran_at                 DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),
        instrument             VARCHAR(32)      NOT NULL DEFAULT 'NATURALGAS',

        -- Verdict
        action                 VARCHAR(16)      NOT NULL,           -- TRADE | PASS | SKIPPED | AGENT_ERROR
        direction              VARCHAR(4)       NULL,
        setup_type             VARCHAR(48)      NULL,
        entry_price            DECIMAL(18, 6)   NULL,
        confidence             DECIMAL(4, 2)    NULL,
        reasoning              NVARCHAR(4000)   NULL,
        plain_english_summary  NVARCHAR(MAX)    NULL,

        -- Pre-flight context (when action=SKIPPED)
        skipped_at_step        VARCHAR(48)      NULL,               -- 'kill_switch' | 'trading_window' | 'no_open_position' | 'daily_loss_cap'
        skip_reason            NVARCHAR(500)    NULL,

        -- Placement linkage (when action=TRADE)
        trade_id               VARCHAR(40)      NULL,               -- FK-like to experimental_ng_trades.trade_id
        placement_status       VARCHAR(32)      NULL,               -- 'placed' | 'dry_run' | 'broker_error' | 'confidence_floor' | 'missing_fields'

        -- Diagnostics
        latency_ms             INT              NULL,
        tools_used             INT              NULL,
        model                  VARCHAR(48)      NULL,

        INDEX IX_exp_scheduled_ran_at      (ran_at DESC),
        INDEX IX_exp_scheduled_action      (action, ran_at DESC),
        INDEX IX_exp_scheduled_trade       (trade_id) WHERE trade_id IS NOT NULL
    );
    PRINT N'Created table experimental_ng_scheduled_runs';
END
ELSE
    PRINT N'Table experimental_ng_scheduled_runs already exists, skipping CREATE';
GO
