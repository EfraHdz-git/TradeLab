-- 001_analyst_reviews.sql
-- New table for TradeLab DB. Stores every analyst verdict + later-joined trade outcome.
-- Serves as the RAG store that `recall_similar_past_reviews` queries from.

-- Required for filtered indexes. sqlcmd defaults to OFF, which breaks CREATE INDEX below.
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.analyst_reviews', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.analyst_reviews (
        review_id             VARCHAR(32)      NOT NULL PRIMARY KEY,

        -- Written at signal time
        signal_fingerprint    VARCHAR(128)     NOT NULL,   -- hash(strategy|instrument|bucketed_time|direction)
        strategy              VARCHAR(32)      NOT NULL,
        instrument            VARCHAR(32)      NOT NULL,
        direction             VARCHAR(4)       NOT NULL,   -- BUY | SELL
        entry_price           DECIMAL(18, 6)   NULL,
        position_size         DECIMAL(18, 6)   NULL,
        account_id            VARCHAR(64)      NULL,
        account_label         VARCHAR(64)      NULL,
        triggered_at          DATETIME2(3)     NOT NULL,

        indicator_snapshot    NVARCHAR(MAX)    NULL,        -- JSON
        ml_context            NVARCHAR(MAX)    NULL,        -- JSON
        filter_results        NVARCHAR(MAX)    NULL,        -- JSON

        -- Verdict
        verdict               VARCHAR(8)       NOT NULL,    -- ALLOW | BLOCK
        verdict_confidence    DECIMAL(5, 3)    NULL,
        reasoning             NVARCHAR(2000)   NULL,
        red_flags             NVARCHAR(MAX)    NULL,        -- JSON array
        green_flags           NVARCHAR(MAX)    NULL,        -- JSON array
        tags                  NVARCHAR(MAX)    NULL,        -- JSON array, e.g. ["pre-news","near-resistance"]

        latency_ms            INT              NULL,
        model                 VARCHAR(64)      NULL,
        tools_used            INT              NULL,
        fail_open             BIT              NOT NULL DEFAULT 0,

        created_at            DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),

        -- Filled in later when the matched trade closes (NULL until then)
        matched_trade_id      BIGINT           NULL,
        trade_outcome         VARCHAR(24)      NULL,        -- WIN | LOSS | BE | BLOCKED_CORRECT | BLOCKED_INCORRECT | UNKNOWN
        pnl_usd               DECIMAL(18, 4)   NULL,
        outcome_written_at    DATETIME2(3)     NULL,
    );

    CREATE INDEX IX_analyst_reviews_instrument_created
        ON dbo.analyst_reviews (instrument, created_at DESC);

    CREATE INDEX IX_analyst_reviews_strategy_dir_created
        ON dbo.analyst_reviews (strategy, direction, created_at DESC);

    CREATE INDEX IX_analyst_reviews_trade
        ON dbo.analyst_reviews (matched_trade_id)
        WHERE matched_trade_id IS NOT NULL;

    CREATE INDEX IX_analyst_reviews_fingerprint
        ON dbo.analyst_reviews (signal_fingerprint);
END
GO
