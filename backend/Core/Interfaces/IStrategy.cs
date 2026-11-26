using TradeLab.Core.Models;

namespace TradeLab.Core.Interfaces;

public class StrategyContext
{
    public HistoricalCandle CurrentCandle { get; set; } = null!;
    public HistoricalCandle? PreviousCandle { get; set; }
    public decimal Ema9 { get; set; }
    public decimal Ema21 { get; set; }
    public decimal Ema50 { get; set; }
    public decimal Rsi { get; set; }
    public decimal Adx { get; set; }
    public BacktestPosition? CurrentPosition { get; set; }
    public int CandleIndex { get; set; }
    public string Resolution { get; set; } = "HOUR"; // Timeframe for ML predictions

    // Advanced indicators for ML exit prediction
    public decimal Atr { get; set; }
    public decimal BbUpper { get; set; }
    public decimal BbMiddle { get; set; }
    public decimal BbLower { get; set; }
    public decimal BbWidth { get; set; }
    public decimal Macd { get; set; }
    public decimal MacdSignal { get; set; }
    public decimal MacdHistogram { get; set; }
    public decimal? Volume { get; set; }
    public decimal? VolumeSma { get; set; }

    // Higher Timeframe Confirmation (4-hour)
    public decimal? Htf4hEma9 { get; set; }
    public decimal? Htf4hEma21 { get; set; }
    public decimal? Htf4hEma50 { get; set; }

    // Higher Timeframe Confirmation (Daily)
    public decimal? HtfDailyEma9 { get; set; }
    public decimal? HtfDailyEma21 { get; set; }
    public decimal? HtfDailyEma50 { get; set; }

    // Historical Candles for BOS/Swing Detection (Last 50 candles)
    public List<HistoricalCandle> HistoricalCandles { get; set; } = new List<HistoricalCandle>();
}

public class BacktestPosition
{
    public string Direction { get; set; } = string.Empty;
    public DateTime EntryTime { get; set; }
    public decimal EntryPrice { get; set; }
    public string? EntryReason { get; set; }
    public decimal Size { get; set; }
    public decimal? StopLoss { get; set; }
    public decimal? TakeProfit { get; set; }
    public decimal EntryEma9 { get; set; }
    public decimal EntryEma21 { get; set; }
    public decimal EntryEma50 { get; set; }
    public decimal EntryRsi { get; set; }
    public decimal HighestPrice { get; set; } // For trailing stop
    public decimal LowestPrice { get; set; } // For trailing stop
    public decimal MaxProfit { get; set; } // Peak P/L during the trade
    public decimal MaxDrawdown { get; set; } // Worst P/L during the trade
    public bool BreakevenActivated { get; set; } // Set to true once profit hits $0.15, stays true

    // Advanced indicators for ML
    public decimal? EntryAtr { get; set; }
    public decimal? EntryBbUpper { get; set; }
    public decimal? EntryBbMiddle { get; set; }
    public decimal? EntryBbLower { get; set; }
    public decimal? EntryBbWidth { get; set; }
    public decimal? EntryMacd { get; set; }
    public decimal? EntryMacdSignal { get; set; }
    public decimal? EntryMacdHistogram { get; set; }
    public decimal? EntryAdx { get; set; }
    public decimal? EntryVolume { get; set; }
    public decimal? EntryVolumeSma { get; set; }
    public decimal? EntryVolumeRatio { get; set; }

    // ML Filter tracking
    public bool? MlApproved { get; set; }
    public decimal? MlConfidence { get; set; }
    public string? MlModelVersion { get; set; }

    // V5 Hedging Support
    public bool HedgeActivated { get; set; } // True when hedge position is opened
    public string? HedgeDirection { get; set; } // Opposite direction of main position
    public decimal HedgeEntryPrice { get; set; } // Price at which hedge was entered
    public decimal HedgeSize { get; set; } // Size of hedge position
    public DateTime? HedgeEntryTime { get; set; } // When hedge was activated

    // Peak Profit Indicators (for Profit Reversal ML Model)
    public DateTime? PeakTime { get; set; }
    public decimal? PeakPrice { get; set; }
    public decimal? PeakEma9 { get; set; }
    public decimal? PeakEma21 { get; set; }
    public decimal? PeakEma50 { get; set; }
    public decimal? PeakRsi { get; set; }
    public decimal? PeakAtr { get; set; }
    public decimal? PeakBbUpper { get; set; }
    public decimal? PeakBbMiddle { get; set; }
    public decimal? PeakBbLower { get; set; }
    public decimal? PeakBbWidth { get; set; }
    public decimal? PeakMacd { get; set; }
    public decimal? PeakMacdSignal { get; set; }
    public decimal? PeakMacdHistogram { get; set; }
    public decimal? PeakAdx { get; set; }
    public decimal? PeakVolume { get; set; }
    public decimal? PeakVolumeSma { get; set; }
}

public class SignalResult
{
    public string SignalType { get; set; } = string.Empty; // ENTRY_LONG, ENTRY_SHORT, EXIT
    public string? Reason { get; set; }
    public decimal? StopLoss { get; set; }
    public decimal? TakeProfit { get; set; }
    public decimal? PositionSize { get; set; } // Dynamic position sizing (null = use default)
    public int? ConfidenceScore { get; set; } // 0-100 confidence score for tracking
}

public interface IStrategy
{
    string StrategyName { get; }
    string StrategyType { get; }
    SignalResult? CheckEntry(StrategyContext context);
    SignalResult? CheckExit(StrategyContext context);
}
