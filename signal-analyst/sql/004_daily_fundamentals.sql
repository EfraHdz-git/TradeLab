-- 004_daily_fundamentals.sql
--
-- Per-day per-instrument professional research uploads (currently NG only,
-- via NatGas Central PDF). Used by the personal advisor (when a query for
-- NG comes in, the most recent uploaded report is fed into the prompt) and
-- by the intraday analyst (via the get_daily_fundamentals tool — Phase 2).
--
-- Stores both the raw PDF text (so we can re-parse later if extraction
-- improves) and an extracted JSON of key fields (storage, production,
-- powerburn, forward curve, etc.) for tools to consume directly without
-- re-parsing prose.

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.daily_fundamentals', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.daily_fundamentals (
        id                BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        instrument        VARCHAR(32)      NOT NULL,
        report_date       DATE             NOT NULL,
        source            VARCHAR(64)      NOT NULL,   -- 'natgas_central' for now
        raw_text          NVARCHAR(MAX)    NULL,       -- full extracted PDF text
        extracted_json    NVARCHAR(MAX)    NULL,       -- structured fields
        uploaded_at       DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),
        uploaded_by       VARCHAR(64)      NULL,       -- user who uploaded (from JWT)

        INDEX IX_daily_fundamentals_instr_date (instrument, report_date DESC),
        INDEX IX_daily_fundamentals_uploaded   (uploaded_at DESC)
    );
    PRINT N'Created table daily_fundamentals';
END
ELSE
    PRINT N'Table daily_fundamentals already exists, skipping CREATE';
GO
