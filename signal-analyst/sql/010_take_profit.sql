-- Add take_profit column to experimental_ng_trades so the agent's
-- structural target gets persisted alongside entry/stop. Capital.com places
-- this as a broker-side profitLevel — auto-closes when price reaches it.

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID('experimental_ng_trades')
    AND name = 'take_profit'
)
BEGIN
    ALTER TABLE experimental_ng_trades
        ADD take_profit DECIMAL(18,6) NULL;
END
