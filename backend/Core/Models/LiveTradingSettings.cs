namespace TradeLab.Core.Models;

/// <summary>
/// Configuration settings for live trading execution
/// </summary>
public class LiveTradingSettings
{
    /// <summary>
    /// Enable or disable live trading (when disabled, only candles are saved)
    /// </summary>
    public bool Enabled { get; set; }

    /// <summary>
    /// List of instruments to trade (e.g., "NATURALGAS", "US100")
    /// </summary>
    public List<string> Instruments { get; set; } = new();

    /// <summary>
    /// List of timeframe-specific trading configurations (supports multiple timeframes simultaneously)
    /// </summary>
    public List<LiveTradingTimeframeConfig> Timeframes { get; set; } = new();

    /// <summary>
    /// LEGACY: Strategy ID to use for live trading (kept for backward compatibility)
    /// Use Timeframes list for new configurations
    /// </summary>
    public int StrategyId { get; set; }

    /// <summary>
    /// LEGACY: Position sizes for live trades per instrument (kept for backward compatibility)
    /// Use Timeframes list for new configurations
    /// </summary>
    public Dictionary<string, decimal> PositionSizes { get; set; } = new();

    /// <summary>
    /// LEGACY: Optional backtest run ID (kept for backward compatibility)
    /// Use Timeframes list for new configurations
    /// </summary>
    public int? BacktestRunId { get; set; }
}

/// <summary>
/// Configuration for a specific timeframe in live trading
/// </summary>
public class LiveTradingTimeframeConfig
{
    /// <summary>
    /// Resolution/timeframe identifier (e.g., "HOUR", "MINUTE_15")
    /// </summary>
    public string Resolution { get; set; } = string.Empty;

    /// <summary>
    /// Strategy ID to use for this timeframe
    /// </summary>
    public int StrategyId { get; set; }

    /// <summary>
    /// Position sizes for live trades per instrument for this timeframe
    /// (e.g., "NATURALGAS": 1000, "US100": 0.01)
    /// </summary>
    public Dictionary<string, decimal> PositionSizes { get; set; } = new();

    /// <summary>
    /// Optional backtest run ID to link live trades to a specific backtest configuration
    /// (can be null if not linking to a backtest)
    /// </summary>
    public int? BacktestRunId { get; set; }
}
