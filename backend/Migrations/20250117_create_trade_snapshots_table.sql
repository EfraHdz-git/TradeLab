-- Migration: Create trade_snapshots table for tracking P/L history
-- Purpose: Track historical P/L values to calculate accurate max drawdown for ML exit model
-- Date: 2025-01-17

-- Drop table if exists (for clean migration)
IF OBJECT_ID('dbo.trade_snapshots', 'U') IS NOT NULL
    DROP TABLE dbo.trade_snapshots;
GO

-- Create trade_snapshots table
CREATE TABLE dbo.trade_snapshots (
    snapshot_id BIGINT PRIMARY KEY IDENTITY(1,1),
    trade_id BIGINT NOT NULL,
    snapshot_time DATETIME2 NOT NULL,
    snapshot_profit_loss DECIMAL(18,2) NOT NULL,
    snapshot_price DECIMAL(18,6) NOT NULL,

    -- Index for fast max drawdown queries
    INDEX IX_trade_snapshots_trade_id_pl (trade_id, snapshot_profit_loss),
    INDEX IX_trade_snapshots_trade_id_time (trade_id, snapshot_time),

    -- Foreign key to trades table
    CONSTRAINT FK_trade_snapshots_trade_id FOREIGN KEY (trade_id)
        REFERENCES trades(trade_id) ON DELETE CASCADE
);
GO

-- Create view for quick max drawdown lookup
CREATE VIEW vw_trade_max_drawdown AS
SELECT
    trade_id,
    MIN(snapshot_profit_loss) as max_drawdown,
    COUNT(*) as snapshot_count,
    MIN(snapshot_time) as first_snapshot,
    MAX(snapshot_time) as last_snapshot
FROM trade_snapshots
GROUP BY trade_id;
GO

PRINT 'Trade snapshots table created successfully';
GO
