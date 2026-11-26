-- Human-in-the-loop directional bias for the experimental scout.
--
-- Each row is a SET event (full history preserved for backtesting "did the
-- bias actually help?"). The CURRENT bias for an instrument is the most
-- recent unexpired row with that instrument.
--
-- Direction values:
--   BUY  → strategist only emits BUY entry triggers
--   SELL → strategist only emits SELL entry triggers
--   NONE → entries PAUSED (explicit off)
--
-- expires_at: rolling 24h from set_at. After expiration, treated as NONE
-- (entries paused) until the user sets a fresh bias.
--
-- IMPORTANT: this only affects ENTRY mode. EXIT mode (managing an open
-- trade) ignores the bias completely — once you're in a trade, the
-- strategist manages it on its own structural read.

IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'experimental_directional_bias')
BEGIN
    CREATE TABLE experimental_directional_bias (
        id            BIGINT IDENTITY(1,1) PRIMARY KEY,
        instrument    NVARCHAR(40)  NOT NULL,
        direction     NVARCHAR(10)  NOT NULL,  -- BUY | SELL | NONE
        set_at        DATETIME2     NOT NULL CONSTRAINT DF_bias_set_at DEFAULT SYSUTCDATETIME(),
        expires_at    DATETIME2     NOT NULL,
        set_by        NVARCHAR(100) NULL,      -- user identifier (single-operator deployments use a fixed id)
        notes         NVARCHAR(500) NULL,      -- optional free-text rationale
        CONSTRAINT CK_bias_direction CHECK (direction IN ('BUY', 'SELL', 'NONE')),
        CONSTRAINT CK_bias_expires_after_set CHECK (expires_at > set_at)
    );

    CREATE INDEX IX_bias_instrument_set_at
        ON experimental_directional_bias (instrument, set_at DESC);

    PRINT 'created experimental_directional_bias';
END
ELSE
    PRINT 'experimental_directional_bias already exists';
