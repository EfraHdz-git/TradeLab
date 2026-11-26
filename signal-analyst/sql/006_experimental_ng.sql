-- 006_experimental_ng.sql
--
-- Storage for the experimental NATURALGAS pipeline (2026-05-28):
--   1. Entry agent runs hourly, places direct Capital.com trades (bypasses DCA + PositionMonitor)
--   2. Exit agent runs every 30min, makes HOLD/CLOSE decisions
--
-- Independent from the production `trades` / `agent_signals` / `analyst_reviews`
-- tables so the experiment can be analyzed (or torn out) without affecting prod.
--
-- Two tables:
--   experimental_ng_trades       — one row per experimental trade (entry + final exit state)
--   experimental_ng_exit_reviews — one row per exit-agent tick (every 30min while position open)

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

-- ─── Trades table ────────────────────────────────────────────────────────────

IF OBJECT_ID(N'dbo.experimental_ng_trades', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.experimental_ng_trades (
        trade_id              VARCHAR(40)      NOT NULL PRIMARY KEY,
        created_at            DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),

        -- Entry
        direction             VARCHAR(4)       NOT NULL,        -- BUY | SELL
        entry_setup_type      VARCHAR(48)      NOT NULL,        -- the structural setup name
        entry_price           DECIMAL(18, 6)   NOT NULL,
        size                  DECIMAL(18, 6)   NOT NULL,
        stop_price            DECIMAL(18, 6)   NOT NULL,        -- broker-side hard stop
        entry_confidence      DECIMAL(4, 2)    NULL,             -- 0-1 from agent
        entry_reasoning       NVARCHAR(4000)   NULL,             -- full agent reasoning
        entry_capital_deal_id VARCHAR(64)      NULL,             -- Capital.com dealId
        entry_capital_response NVARCHAR(2000)  NULL,             -- raw broker response

        -- Live state
        status                VARCHAR(16)      NOT NULL DEFAULT 'OPEN',  -- OPEN | CLOSED | ERROR
        last_seen_price       DECIMAL(18, 6)   NULL,
        last_seen_at          DATETIME2(3)     NULL,
        max_unrealized_pl     DECIMAL(18, 4)   NULL,
        min_unrealized_pl     DECIMAL(18, 4)   NULL,

        -- Exit
        closed_at             DATETIME2(3)     NULL,
        exit_price            DECIMAL(18, 6)   NULL,
        exit_reason           VARCHAR(48)      NULL,             -- agent_close | broker_stop | time_cap | manual
        exit_reasoning        NVARCHAR(2000)   NULL,
        profit_loss           DECIMAL(18, 4)   NULL,             -- realized PnL in account currency
        profit_loss_pct       DECIMAL(8, 4)    NULL,

        -- Diagnostics
        agent_latency_ms      INT              NULL,
        agent_tools_used      INT              NULL,

        INDEX IX_exp_ng_trades_status_created (status, created_at DESC),
        INDEX IX_exp_ng_trades_created        (created_at DESC)
    );
    PRINT N'Created table experimental_ng_trades';
END
ELSE
    PRINT N'Table experimental_ng_trades already exists, skipping CREATE';
GO

-- ─── Exit reviews table ──────────────────────────────────────────────────────
-- One row per exit-agent tick (every 30min while a trade is open). Decisions
-- + reasoning kept here so we can replay what the agent was thinking at each
-- point in the trade's life.

IF OBJECT_ID(N'dbo.experimental_ng_exit_reviews', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.experimental_ng_exit_reviews (
        review_id           VARCHAR(40)      NOT NULL PRIMARY KEY,
        trade_id            VARCHAR(40)      NOT NULL,           -- FK-like to experimental_ng_trades
        reviewed_at         DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),

        -- Snapshot of state at decision time
        current_price       DECIMAL(18, 6)   NOT NULL,
        unrealized_pl       DECIMAL(18, 4)   NULL,
        bars_held           INT              NULL,             -- H1 bars since entry

        -- Decision
        decision            VARCHAR(8)       NOT NULL,         -- HOLD | CLOSE
        decision_confidence DECIMAL(4, 2)    NULL,
        reasoning           NVARCHAR(4000)   NULL,

        -- Diagnostics
        latency_ms          INT              NULL,
        tools_used          INT              NULL,
        fail_open           BIT              NOT NULL DEFAULT 0,

        INDEX IX_exp_ng_exit_trade_time (trade_id, reviewed_at DESC),
        INDEX IX_exp_ng_exit_reviewed   (reviewed_at DESC)
    );
    PRINT N'Created table experimental_ng_exit_reviews';
END
ELSE
    PRINT N'Table experimental_ng_exit_reviews already exists, skipping CREATE';
GO
