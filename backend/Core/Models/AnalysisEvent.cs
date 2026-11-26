namespace TradeLab.Core.Models;

/// <summary>
/// Represents a live trading analysis event for real-time monitoring
/// </summary>
public class AnalysisEvent
{
    public DateTime Timestamp { get; set; } = DateTime.UtcNow;
    public string EventType { get; set; } = string.Empty;
    public string Instrument { get; set; } = string.Empty;
    public string Resolution { get; set; } = string.Empty;
    public DateTime? CandleTime { get; set; }
    public string Message { get; set; } = string.Empty;
    public AnalysisEventDetails? Details { get; set; }
}

/// <summary>
/// Additional details for analysis events
/// </summary>
public class AnalysisEventDetails
{
    public string? SignalType { get; set; }
    public string? SignalReason { get; set; }
    public double? MlConfidence { get; set; }
    public List<MlModelPrediction>? MlModels { get; set; }
    public long? TradeId { get; set; }
    public decimal? EntryPrice { get; set; }
    public decimal? ExitPrice { get; set; }
    public decimal? ProfitLoss { get; set; }
    public Dictionary<string, decimal>? Indicators { get; set; }
    public string? ErrorMessage { get; set; }
}

/// <summary>
/// Individual ML model prediction
/// </summary>
public class MlModelPrediction
{
    public string Model { get; set; } = string.Empty;
    public bool Prediction { get; set; }
}

/// <summary>
/// Event types for trading analysis
/// </summary>
public static class AnalysisEventType
{
    public const string CandleReceived = "CANDLE_RECEIVED";
    public const string StrategyAnalyzing = "STRATEGY_ANALYZING";
    public const string NoSignal = "NO_SIGNAL";
    public const string SignalDetected = "SIGNAL_DETECTED";
    public const string MlValidationStarted = "ML_VALIDATION_STARTED";
    public const string MlRejected = "ML_REJECTED";
    public const string MlApproved = "ML_APPROVED";
    public const string TradePlaced = "TRADE_PLACED";
    public const string TradeClosed = "TRADE_CLOSED";
    public const string Error = "ERROR";
}
