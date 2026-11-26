using System.Text.Json.Serialization;

namespace TradeLab.Core.DTOs;

public class BacktestRunRequest
{
    [JsonPropertyName("userId")]
    public int UserId { get; set; }

    [JsonPropertyName("strategyId")]
    public int StrategyId { get; set; }

    [JsonPropertyName("epic")]
    public string Epic { get; set; } = "NATURALGAS";

    [JsonPropertyName("resolution")]
    public string Resolution { get; set; } = "HOUR"; 

    [JsonPropertyName("fromDate")]
    public DateTime FromDate { get; set; }

    [JsonPropertyName("toDate")]
    public DateTime ToDate { get; set; }

    [JsonPropertyName("initialCapital")]
    public decimal InitialCapital { get; set; } = 10000;

    [JsonPropertyName("positionSize")]
    public decimal PositionSize { get; set; } = 1;

    [JsonPropertyName("useML")]
    public bool UseML { get; set; } = false;

    [JsonPropertyName("useMlExitPrediction")]
    public bool UseMlExitPrediction { get; set; } = false;

    [JsonPropertyName("useMlReversalPrediction")]
    public bool UseMlReversalPrediction { get; set; } = false;

    // UnifiedMLStrategy (ID=23) now uses live trading logic:
    // - Entry: H1 MFE only with EMA distance filter
    // - Exit: Emergency SL (1.5%), MFE direction flip, dynamic stops
    // No configuration flags needed - logic matches TradingDecisionService + PositionMonitorService exactly

}

public class BacktestResultResponse
{
    public int BacktestId { get; set; }
    public string Status { get; set; } = string.Empty;
    public int TotalTrades { get; set; }
    public int WinningTrades { get; set; }
    public int LosingTrades { get; set; }
    public decimal TotalProfitLoss { get; set; }
    public decimal WinRate { get; set; }
    public decimal? SharpeRatio { get; set; }
    public decimal? MaxDrawdown { get; set; }
    public decimal? MaxDrawdownPercent { get; set; }
    public List<BacktestTradeDto> Trades { get; set; } = new();
    public DateTime StartedAt { get; set; }
    public DateTime? CompletedAt { get; set; }
    public string? MLStatus { get; set; }
    public string? MLWarning { get; set; }
    public int? MlExitPredictionsAttempted { get; set; }
    public int? MlExitPredictionsSuccessful { get; set; }
    public int? MlExitPredictionsFailed { get; set; }
    public string? MlExitStatus { get; set; }
}

public class BacktestTradeDto
{
    public int TradeNumber { get; set; }
    public string Direction { get; set; } = string.Empty;
    public DateTime EntryTime { get; set; }
    public decimal EntryPrice { get; set; }
    public DateTime? ExitTime { get; set; }
    public decimal? ExitPrice { get; set; }
    public string? ExitReason { get; set; }
    public decimal Size { get; set; }
    public decimal? ProfitLoss { get; set; }
    public decimal? ProfitLossPercent { get; set; }
    public decimal? EntryEma9 { get; set; }
    public decimal? EntryEma21 { get; set; }
    public decimal? EntryEma50 { get; set; }
    public decimal? EntryRsi { get; set; }
    public decimal? MaxProfitReached { get; set; }
    public decimal? MaxDrawdown { get; set; }
}

public class HistoricalPricesResponse
{
    public List<PricePoint> Prices { get; set; } = new();
    public string InstrumentType { get; set; } = string.Empty;
}

public class PricePoint
{
    [System.Text.Json.Serialization.JsonPropertyName("snapshotTime")]
    public string? SnapshotTime { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("snapshotTimeUTC")]
    public string? SnapshotTimeUTC { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("openPrice")]
    public PriceBidOffer? OpenPrice { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("closePrice")]
    public PriceBidOffer? ClosePrice { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("highPrice")]
    public PriceBidOffer? HighPrice { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("lowPrice")]
    public PriceBidOffer? LowPrice { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("lastTradedVolume")]
    public decimal? LastTradedVolume { get; set; }
}

public class PriceBidOffer
{
    [System.Text.Json.Serialization.JsonPropertyName("bid")]
    public decimal Bid { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("ask")]
    public decimal Ask { get; set; }

    [System.Text.Json.Serialization.JsonPropertyName("lastTraded")]
    public decimal? LastTraded { get; set; }
}

public class FetchHistoricalDataRequest
{
    public int UserId { get; set; }
    public string Epic { get; set; } = "NATURALGAS";
    public string Resolution { get; set; } = "HOUR";
    public DateTime FromDate { get; set; }
    public DateTime ToDate { get; set; }
}
