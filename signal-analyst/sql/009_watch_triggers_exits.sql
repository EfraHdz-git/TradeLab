-- Extends experimental_ng_watch_triggers to support EXIT triggers alongside
-- ENTRY triggers. Same lifecycle (ACTIVE → MATCHED/EXPIRED/CANCELLED/REPLACED),
-- same watcher loop, same trigger grammar — just typed by `trigger_kind` and
-- (for EXIT) bound to a specific open trade via `trade_id`.

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_watch_triggers')
    AND name = 'trigger_kind'
)
BEGIN
    ALTER TABLE experimental_ng_watch_triggers
        ADD trigger_kind VARCHAR(10) NOT NULL DEFAULT 'ENTRY';
END

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_watch_triggers')
    AND name = 'trade_id'
)
BEGIN
    ALTER TABLE experimental_ng_watch_triggers
        ADD trade_id VARCHAR(50) NULL;
END

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_watch_triggers')
    AND name = 'close_reason'
)
BEGIN
    ALTER TABLE experimental_ng_watch_triggers
        ADD close_reason NVARCHAR(200) NULL;
END
