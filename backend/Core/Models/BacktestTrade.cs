namespace TradeLab.Core.Models;

public class BacktestTrade
{
    public long TradeId { get; set; }
    public int BacktestId { get; set; }
    public int TradeNumber { get; set; }
    public string Direction { get; set; } = string.Empty; // BUY, SELL
    public DateTime EntryTime { get; set; }
    public decimal EntryPrice { get; set; }
    public string? EntryReason { get; set; }
    public DateTime? ExitTime { get; set; }
    public decimal? ExitPrice { get; set; }
    public string? ExitReason { get; set; }
    public decimal Size { get; set; }
    public decimal? ProfitLoss { get; set; }
    public decimal? ProfitLossPercent { get; set; }

    // Basic indicators
    public decimal? EntryEma9 { get; set; }
    public decimal? EntryEma21 { get; set; }
    public decimal? EntryEma50 { get; set; }
    public decimal? EntryRsi { get; set; }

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

    // Exit indicators (for exit prediction ML model)
    public decimal? ExitRsi { get; set; }
    public decimal? ExitEma9 { get; set; }
    public decimal? ExitEma21 { get; set; }
    public decimal? ExitEma50 { get; set; }
    public decimal? ExitAtr { get; set; }
    public decimal? ExitBbUpper { get; set; }
    public decimal? ExitBbMiddle { get; set; }
    public decimal? ExitBbLower { get; set; }
    public decimal? ExitBbWidth { get; set; }
    public decimal? ExitMacd { get; set; }
    public decimal? ExitMacdSignal { get; set; }
    public decimal? ExitMacdHistogram { get; set; }
    public decimal? ExitAdx { get; set; }

    public decimal? MaxProfitReached { get; set; }  // Peak profit during the trade
    public decimal? MaxDrawdown { get; set; }  // Worst drawdown during the trade (renamed from MaxDrawdownInTrade)

    // ML Filter tracking
    public bool? MlApproved { get; set; }  // Whether ML approved this trade (null if ML not used)
    public decimal? MlConfidence { get; set; }  // ML confidence score
    public string? MlModelVersion { get; set; }  // ML model version used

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
    public decimal? DrawdownFromPeak { get; set; }

    public DateTime CreatedAt { get; set; }
}
