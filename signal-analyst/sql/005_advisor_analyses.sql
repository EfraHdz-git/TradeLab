-- 005_advisor_analyses.sql
--
-- Persist every personal-advisor analysis so the user can browse history in
-- the frontend Historical page. We save success, timeout, and error paths
-- (with `status` flagging which) so the table doubles as a debugging trail.
--
-- The analysis_markdown column is nvarchar(max) because successful responses
-- run 2-5 KB and we do NOT want to truncate. For failures (timeout/error)
-- it stays NULL — error_detail captures the cause.

SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.advisor_analyses', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.advisor_analyses (
        id                    BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        created_at            DATETIME2(3)     NOT NULL DEFAULT SYSUTCDATETIME(),
        instrument            VARCHAR(32)      NOT NULL,
        direction             VARCHAR(8)       NOT NULL,
        has_position          BIT              NOT NULL DEFAULT 0,
        position_side         VARCHAR(8)       NULL,
        entry_price           DECIMAL(18, 6)   NULL,
        opened_at_text        NVARCHAR(100)    NULL,
        used_uploaded_report  BIT              NOT NULL DEFAULT 0,
        pdf_report_date       DATE             NULL,
        analysis_markdown     NVARCHAR(MAX)    NULL,
        status                VARCHAR(16)      NOT NULL DEFAULT 'ok',  -- ok | timeout | error
        error_detail          NVARCHAR(500)    NULL,
        tools_used            INT              NULL,
        latency_ms            INT              NULL,
        model                 VARCHAR(64)      NULL,

        INDEX IX_advisor_created            (created_at DESC),
        INDEX IX_advisor_instr_created      (instrument, created_at DESC)
    );
    PRINT N'Created table advisor_analyses';
END
ELSE
    PRINT N'Table advisor_analyses already exists, skipping CREATE';
GO
