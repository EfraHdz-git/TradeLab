-- Multi-instrument refactor: rename `experimental_ng_*` tables to `experimental_*`
-- and add an `instrument` column to the trades table (the only one that lacked
-- it — the others were already instrument-aware via existing columns).
--
-- Backfills existing rows with 'NATURALGAS' so nothing changes for the
-- already-running NG pipeline. After this runs, OIL_CRUDE and US500 share
-- the same tables, distinguished by the instrument column.
--
-- Idempotent: each rename + add-column is guarded so re-running is safe.

-- ─── 1. experimental_ng_trades → experimental_trades ───────────────────────
IF OBJECT_ID('experimental_ng_trades', 'U') IS NOT NULL
   AND OBJECT_ID('experimental_trades',   'U') IS NULL
BEGIN
    EXEC sp_rename 'experimental_ng_trades', 'experimental_trades';
    PRINT 'renamed experimental_ng_trades -> experimental_trades';
END

-- Add instrument column (default 'NATURALGAS' for the legacy NG-only rows)
IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_trades')
    AND name = 'instrument'
)
BEGIN
    ALTER TABLE experimental_trades
        ADD instrument NVARCHAR(40) NOT NULL CONSTRAINT DF_experimental_trades_instrument DEFAULT 'NATURALGAS';
    PRINT 'added experimental_trades.instrument';
END

-- ─── 2. experimental_ng_watch_triggers → experimental_watch_triggers ──────
IF OBJECT_ID('experimental_ng_watch_triggers', 'U') IS NOT NULL
   AND OBJECT_ID('experimental_watch_triggers',   'U') IS NULL
BEGIN
    EXEC sp_rename 'experimental_ng_watch_triggers', 'experimental_watch_triggers';
    PRINT 'renamed experimental_ng_watch_triggers -> experimental_watch_triggers';
END

-- ─── 3. experimental_ng_scheduled_runs → experimental_scheduled_runs ──────
IF OBJECT_ID('experimental_ng_scheduled_runs', 'U') IS NOT NULL
   AND OBJECT_ID('experimental_scheduled_runs',   'U') IS NULL
BEGIN
    EXEC sp_rename 'experimental_ng_scheduled_runs', 'experimental_scheduled_runs';
    PRINT 'renamed experimental_ng_scheduled_runs -> experimental_scheduled_runs';
END

-- ─── 4. experimental_ng_exit_reviews → experimental_exit_reviews ──────────
-- Doesn't need an instrument column — joins to experimental_trades via trade_id
IF OBJECT_ID('experimental_ng_exit_reviews', 'U') IS NOT NULL
   AND OBJECT_ID('experimental_exit_reviews',   'U') IS NULL
BEGIN
    EXEC sp_rename 'experimental_ng_exit_reviews', 'experimental_exit_reviews';
    PRINT 'renamed experimental_ng_exit_reviews -> experimental_exit_reviews';
END

-- ─── 5. Index on instrument for the trade-lookup hot path ─────────────────
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('experimental_trades')
    AND name = 'IX_experimental_trades_instrument_status'
)
BEGIN
    CREATE INDEX IX_experimental_trades_instrument_status
        ON experimental_trades (instrument, status)
        INCLUDE (created_at);
    PRINT 'created IX_experimental_trades_instrument_status';
END
