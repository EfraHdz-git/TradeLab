-- Two-target trade model. The strategist sets both targets at entry:
--   take_profit       = TP1 (immediate next structural zone)
--   take_profit_2     = TP2 (zone beyond TP1, optional)
-- When watcher detects progress >= 80% of (entry → TP1) AND take_profit_2
-- is set AND extension_applied_at is NULL, it mechanically:
--   1. updates broker TP from TP1 to TP2
--   2. moves broker stop to halfway between entry and current price (locks ≥50% profit)
--   3. sets extension_applied_at to NOW (so the extension fires once and only once)
-- No LLM call required — purely deterministic.

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_trades')
    AND name = 'take_profit_2'
)
BEGIN
    ALTER TABLE experimental_ng_trades
        ADD take_profit_2 DECIMAL(18,6) NULL;
END

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_trades')
    AND name = 'extension_applied_at'
)
BEGIN
    ALTER TABLE experimental_ng_trades
        ADD extension_applied_at DATETIME2 NULL;
END

-- Mirror on the triggers table so the watcher can read TP2 from the
-- matched entry trigger when it persists the trade row.
IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_watch_triggers')
    AND name = 'trade_take_profit_2'
)
BEGIN
    ALTER TABLE experimental_ng_watch_triggers
        ADD trade_take_profit_2 DECIMAL(18,6) NULL;
END
