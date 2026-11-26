-- Watch triggers emitted by the experimental NG scout. Watcher polls these
-- every 60s, fetches live M1 from Capital.com, evaluates the JSON conditions,
-- and places a trade when ALL conditions in a trigger evaluate true.
--
-- Lifecycle:
--   ACTIVE     — scout just wrote it, watcher is monitoring
--   MATCHED    — watcher fired the trade; matched_trade_id points to the entry
--   EXPIRED    — passed expires_at without matching
--   CANCELLED  — a sibling trigger matched first; cancelled_reason explains
--   REPLACED   — a newer scout fire superseded it (its setup is stale now)

IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'experimental_ng_watch_triggers')
BEGIN
    CREATE TABLE experimental_ng_watch_triggers (
        trigger_id        VARCHAR(50)    NOT NULL PRIMARY KEY,
        parent_run_id     VARCHAR(50)    NOT NULL,
        created_at        DATETIME2      NOT NULL DEFAULT SYSUTCDATETIME(),
        expires_at        DATETIME2      NOT NULL,
        instrument        VARCHAR(50)    NOT NULL,
        name              NVARCHAR(200)  NOT NULL,
        side              VARCHAR(10)    NOT NULL,     -- BUY | SELL
        setup_type        VARCHAR(50)    NULL,
        confidence        DECIMAL(5,4)   NULL,
        conditions_json   NVARCHAR(MAX)  NOT NULL,     -- JSON array of primitives
        trade_size        DECIMAL(18,4)  NULL,
        trade_stop_price  DECIMAL(18,6)  NULL,
        trade_take_profit DECIMAL(18,6)  NULL,
        reasoning         NVARCHAR(MAX)  NULL,
        status            VARCHAR(20)    NOT NULL DEFAULT 'ACTIVE',
        matched_at        DATETIME2      NULL,
        matched_trade_id  VARCHAR(50)    NULL,
        cancelled_reason  NVARCHAR(500)  NULL,
        last_eval_at      DATETIME2      NULL,
        last_eval_result  NVARCHAR(MAX)  NULL          -- debug: condition-by-condition booleans
    );

    CREATE INDEX IX_watch_triggers_active
        ON experimental_ng_watch_triggers(status, expires_at)
        WHERE status = 'ACTIVE';

    CREATE INDEX IX_watch_triggers_run
        ON experimental_ng_watch_triggers(parent_run_id);

    CREATE INDEX IX_watch_triggers_created
        ON experimental_ng_watch_triggers(created_at DESC);
END
