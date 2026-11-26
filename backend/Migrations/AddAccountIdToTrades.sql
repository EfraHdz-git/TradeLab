-- Migration: Add account_id column to trades table
-- This tracks which Capital.com account each trade belongs to (H1 vs M15)
-- Date: 2025-01-XX

-- Add account_id column to trades table
ALTER TABLE trades
ADD account_id NVARCHAR(50) NULL;

-- Add index for faster queries by account
CREATE INDEX IX_trades_account_id ON trades(account_id);

-- Add comment to document the column
EXEC sp_addextendedproperty
    @name = N'MS_Description',
    @value = N'Capital.com account ID for this trade (H1AccountId or M15AccountId from tradingsettings.json)',
    @level0type = N'SCHEMA', @level0name = 'dbo',
    @level1type = N'TABLE',  @level1name = 'trades',
    @level2type = N'COLUMN', @level2name = 'account_id';

PRINT 'Migration complete: account_id column added to trades table';
