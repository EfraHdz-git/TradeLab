-- Enable ML Exit (Neural Network) for Position Monitor
-- This script enables the new individual neural network exit model

USE trading;
GO

-- Enable ML Exit Prediction
IF EXISTS (SELECT 1 FROM configuration WHERE config_key = 'PositionMonitor.MlExit.Enabled')
BEGIN
    UPDATE configuration
    SET value = 'true',
        description = 'Enable ML exit prediction using Neural Network model (individual, not ensemble)',
        updated_at = GETUTCDATE()
    WHERE config_key = 'PositionMonitor.MlExit.Enabled';
    PRINT 'Updated: PositionMonitor.MlExit.Enabled = true';
END
ELSE
BEGIN
    INSERT INTO configuration (config_key, value, description, updated_at)
    VALUES ('PositionMonitor.MlExit.Enabled', 'true', 'Enable ML exit prediction using Neural Network model (individual, not ensemble)', GETUTCDATE());
    PRINT 'Inserted: PositionMonitor.MlExit.Enabled = true';
END
GO

-- Minimum trade age before ML exit can trigger (15 minutes = one full candle)
IF EXISTS (SELECT 1 FROM configuration WHERE config_key = 'PositionMonitor.MlExit.MinTradeAgeMinutes')
BEGIN
    UPDATE configuration
    SET value = '15',
        description = 'Minimum trade age in minutes before ML exit can trigger (default: 15 minutes = one full candle)',
        updated_at = GETUTCDATE()
    WHERE config_key = 'PositionMonitor.MlExit.MinTradeAgeMinutes';
    PRINT 'Updated: PositionMonitor.MlExit.MinTradeAgeMinutes = 15';
END
ELSE
BEGIN
    INSERT INTO configuration (config_key, value, description, updated_at)
    VALUES ('PositionMonitor.MlExit.MinTradeAgeMinutes', '15', 'Minimum trade age in minutes before ML exit can trigger (default: 15 minutes = one full candle)', GETUTCDATE());
    PRINT 'Inserted: PositionMonitor.MlExit.MinTradeAgeMinutes = 15';
END
GO

-- Minimum loss threshold for ML exit to activate (-500 MXN)
IF EXISTS (SELECT 1 FROM configuration WHERE config_key = 'PositionMonitor.MlExit.MinLossThresholdMxn')
BEGIN
    UPDATE configuration
    SET value = '-500',
        description = 'Minimum loss in MXN before ML exit model activates (default: -500 MXN)',
        updated_at = GETUTCDATE()
    WHERE config_key = 'PositionMonitor.MlExit.MinLossThresholdMxn';
    PRINT 'Updated: PositionMonitor.MlExit.MinLossThresholdMxn = -500';
END
ELSE
BEGIN
    INSERT INTO configuration (config_key, value, description, updated_at)
    VALUES ('PositionMonitor.MlExit.MinLossThresholdMxn', '-500', 'Minimum loss in MXN before ML exit model activates (default: -500 MXN)', GETUTCDATE());
    PRINT 'Inserted: PositionMonitor.MlExit.MinLossThresholdMxn = -500';
END
GO

-- Display all ML Exit configuration
PRINT '';
PRINT '=== Current ML Exit Configuration (Neural Network) ===';
SELECT config_key, value, description, updated_at
FROM configuration
WHERE config_key LIKE 'PositionMonitor.MlExit%'
ORDER BY config_key;
GO
