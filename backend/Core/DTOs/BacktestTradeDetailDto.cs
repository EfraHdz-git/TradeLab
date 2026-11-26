using System.Text.Json.Serialization;

namespace TradeLab.Core.DTOs;

/// <summary>
/// Detailed trade information for chart visualization
/// </summary>
public class BacktestTradeDetailDto
{
    [JsonPropertyName("trade_id")]
    public long TradeId { get; set; }

    [JsonPropertyName("backtest_id")]
    public int BacktestId { get; set; }

    [JsonPropertyName("trade_number")]
    public int TradeNumber { get; set; }

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("entry_time")]
    public DateTime EntryTime { get; set; }

    [JsonPropertyName("entry_price")]
    public decimal EntryPrice { get; set; }

    [JsonPropertyName("exit_time")]
    public DateTime? ExitTime { get; set; }

    [JsonPropertyName("exit_price")]
    public decimal? ExitPrice { get; set; }

    [JsonPropertyName("exit_reason")]
    public string? ExitReason { get; set; }

    [JsonPropertyName("size")]
    public decimal Size { get; set; }

    [JsonPropertyName("profit_loss")]
    public decimal? ProfitLoss { get; set; }

    [JsonPropertyName("profit_loss_percent")]
    public decimal? ProfitLossPercent { get; set; }

    [JsonPropertyName("entry_ema9")]
    public decimal? EntryEma9 { get; set; }

    [JsonPropertyName("entry_ema21")]
    public decimal? EntryEma21 { get; set; }

    [JsonPropertyName("entry_ema50")]
    public decimal? EntryEma50 { get; set; }

    [JsonPropertyName("entry_rsi")]
    public decimal? EntryRsi { get; set; }

    [JsonPropertyName("max_profit_reached")]
    public decimal? MaxProfitReached { get; set; }

    [JsonPropertyName("max_drawdown_in_trade")]
    public decimal? MaxDrawdownInTrade { get; set; }

    [JsonPropertyName("entry_reason")]
    public string? EntryReason { get; set; }

    [JsonPropertyName("is_live")]
    public bool IsLive { get; set; }

    [JsonPropertyName("ml_approved")]
    public bool? MlApproved { get; set; }

    [JsonPropertyName("ml_confidence")]
    public decimal? MlConfidence { get; set; }

    [JsonPropertyName("ml_model_version")]
    public string? MlModelVersion { get; set; }
}

/// <summary>
/// Response containing all trades for a backtest
/// </summary>
public class BacktestTradesResponse
{
    [JsonPropertyName("backtest_id")]
    public int BacktestId { get; set; }

    [JsonPropertyName("total_trades")]
    public int TotalTrades { get; set; }

    [JsonPropertyName("trades")]
    public List<BacktestTradeDetailDto> Trades { get; set; } = new();
}
