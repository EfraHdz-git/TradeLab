using System.Text.Json.Serialization;

namespace TradeLab.Core.DTOs;

/// <summary>
/// Request DTO for manual trade signals from TradingView
/// </summary>
public class TradeSignalRequest
{
    /// <summary>
    /// Signal type: "LONG", "SHORT", or "EXIT"
    /// </summary>
    [JsonPropertyName("signal_type")]
    public string SignalType { get; set; } = string.Empty;

    /// <summary>
    /// Instrument symbol (e.g., "CAPITALCOM:NATURALGAS", "CAPITALCOM:US100")
    /// The "CAPITALCOM:" prefix will be removed automatically
    /// </summary>
    [JsonPropertyName("instrument")]
    public string Instrument { get; set; } = string.Empty;

    /// <summary>
    /// Timeframe (e.g., "15" for 15 minutes)
    /// </summary>
    [JsonPropertyName("timeframe")]
    public string? Timeframe { get; set; }

    /// <summary>
    /// Entry price from TradingView
    /// </summary>
    [JsonPropertyName("entry_price")]
    public decimal EntryPrice { get; set; }

    /// <summary>
    /// Exit price (populated for EXIT signals)
    /// </summary>
    [JsonPropertyName("exit_price")]
    public decimal ExitPrice { get; set; }

    /// <summary>
    /// Position size/quantity
    /// </summary>
    [JsonPropertyName("size")]
    public decimal Size { get; set; }

    /// <summary>
    /// RSI value at signal time
    /// </summary>
    [JsonPropertyName("rsi_value")]
    public decimal? RsiValue { get; set; }

    /// <summary>
    /// Entry reason (e.g., "confirmed_bounce_long", "rsi_oversold_confirmed", "confirmed_rejection_short", "rsi_overbought_confirmed")
    /// Required for LONG/SHORT signals
    /// </summary>
    [JsonPropertyName("entry_reason")]
    public string? EntryReason { get; set; }

    /// <summary>
    /// Exit reason (e.g., "quick_profit", "breakeven_stop", "max_loss_hit")
    /// Required for EXIT signals
    /// </summary>
    [JsonPropertyName("exit_reason")]
    public string? ExitReason { get; set; }

    /// <summary>
    /// Timestamp from TradingView (Unix milliseconds)
    /// </summary>
    [JsonPropertyName("timestamp")]
    public string? Timestamp { get; set; }

    /// <summary>
    /// Trade ID from TradingView - used to match ENTRY with EXIT
    /// </summary>
    [JsonPropertyName("trade_id")]
    public string TradeId { get; set; } = string.Empty;
}

/// <summary>
/// Response DTO for trade signal processing
/// </summary>
public class TradeSignalResponse
{
    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty;

    [JsonPropertyName("message")]
    public string Message { get; set; } = string.Empty;

    [JsonPropertyName("trade_id")]
    public long? TradeId { get; set; }

    [JsonPropertyName("deal_id")]
    public string? DealId { get; set; }

    [JsonPropertyName("instrument")]
    public string? Instrument { get; set; }

    [JsonPropertyName("signal_type")]
    public string? SignalType { get; set; }

    [JsonPropertyName("timestamp")]
    public DateTime Timestamp { get; set; } = DateTime.UtcNow;

    [JsonPropertyName("entry_price")]
    public decimal? EntryPrice { get; set; }

    [JsonPropertyName("exit_price")]
    public decimal? ExitPrice { get; set; }
}
