-- Add plain_english_summary column to exit reviews so the Exit Reviews tab
-- can show both the technical reasoning AND the trader-facing narrative
-- (just like the entry-side scheduled_runs table already does).

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_exit_reviews')
    AND name = 'plain_english_summary'
)
BEGIN
    ALTER TABLE experimental_ng_exit_reviews
        ADD plain_english_summary NVARCHAR(MAX) NULL;
END
