using System.Text.Json.Serialization;

namespace TradeLab.Core.DTOs;

public class AnalystRequest
{
    [JsonPropertyName("signal")]
    public SignalPayload Signal { get; set; } = new();

    [JsonPropertyName("filter_results")]
    public FilterResults FilterResults { get; set; } = new();

    [JsonPropertyName("context")]
    public SignalContext Context { get; set; } = new();
}

public class SignalPayload
{
    [JsonPropertyName("strategy")]
    public string Strategy { get; set; } = string.Empty;

    [JsonPropertyName("instrument")]
    public string Instrument { get; set; } = string.Empty;

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("entry_price")]
    public decimal EntryPrice { get; set; }

    [JsonPropertyName("position_size")]
    public decimal PositionSize { get; set; }

    [JsonPropertyName("account")]
    public AccountPayload Account { get; set; } = new();

    [JsonPropertyName("triggered_at")]
    public string TriggeredAt { get; set; } = DateTime.UtcNow.ToString("o");

    [JsonPropertyName("indicators")]
    public IndicatorsPayload Indicators { get; set; } = new();

    [JsonPropertyName("ml_output")]
    public MlOutputPayload MlOutput { get; set; } = new();

    [JsonPropertyName("entry_reason")]
    public string EntryReason { get; set; } = string.Empty;

    [JsonPropertyName("expected_holding_minutes")]
    public int ExpectedHoldingMinutes { get; set; } = 180;
}

public class AccountPayload
{
    [JsonPropertyName("id")]
    public string Id { get; set; } = string.Empty;

    [JsonPropertyName("label")]
    public string Label { get; set; } = string.Empty;
}

public class IndicatorsPayload
{
    [JsonPropertyName("ema9")]
    public decimal Ema9 { get; set; }

    [JsonPropertyName("ema21")]
    public decimal Ema21 { get; set; }

    [JsonPropertyName("ema50")]
    public decimal Ema50 { get; set; }

    [JsonPropertyName("rsi14")]
    public decimal? Rsi14 { get; set; }

    [JsonPropertyName("atr")]
    public decimal? Atr { get; set; }

    [JsonPropertyName("adx")]
    public decimal? Adx { get; set; }

    /// <summary>
    /// Current bar's volume divided by the 20-bar SMA of volume on the same resolution.
    /// 1.0 = average, 1.5+ = above-average (breakout confirmation), 2.0+ = climactic
    /// (potential exhaustion), 0.5- = thin (low-conviction move). Capital.com volume is
    /// tick volume for FX, aggregated CFD volume for futures/indices — relative signal only.
    /// </summary>
    [JsonPropertyName("volume_ratio")]
    public decimal? VolumeRatio { get; set; }

    /// <summary>
    /// PositionMonitor's fixed take-profit in R-multiples. Most are 0.5R; NATURALGAS is 1.0R.
    /// Trade exits at this R-distance from average entry — the agent should compute the actual
    /// target price and verify it's reachable in the holding window.
    /// </summary>
    [JsonPropertyName("take_profit_r")]
    public decimal? TakeProfitR { get; set; }

    /// <summary>DCA hard-stop in R-multiples (typically 1.5R).</summary>
    [JsonPropertyName("stop_loss_r")]
    public decimal? StopLossR { get; set; }

    /// <summary>
    /// Hard max holding minutes. Capital.com auto-closes .NET-placed trades at ~120 min
    /// regardless of P/L. If target is not reachable in this window given typical hourly
    /// travel, the trade will exit at break-even or small loss regardless of correctness.
    /// </summary>
    [JsonPropertyName("max_holding_minutes")]
    public int? MaxHoldingMinutes { get; set; }
}

public class MlOutputPayload
{
    [JsonPropertyName("model")]
    public string Model { get; set; } = string.Empty;

    [JsonPropertyName("confidence")]
    public decimal Confidence { get; set; }

    [JsonPropertyName("expected_mfe_usd")]
    public decimal? ExpectedMfeUsd { get; set; }

    [JsonPropertyName("event_type")]
    public string? EventType { get; set; }
}

public class FilterResults
{
    [JsonPropertyName("counter_trend")]
    public FilterVerdict CounterTrend { get; set; } = new();

    [JsonPropertyName("ema9_distance")]
    public FilterVerdict Ema9Distance { get; set; } = new();
}

public class FilterVerdict
{
    [JsonPropertyName("enabled_as_gate")]
    public bool EnabledAsGate { get; set; }

    [JsonPropertyName("would_have")]
    public string WouldHave { get; set; } = "PASS";  // "PASS" or "FAIL"

    [JsonPropertyName("detail")]
    public string? Detail { get; set; }

    [JsonPropertyName("value")]
    public decimal? Value { get; set; }

    [JsonPropertyName("threshold")]
    public decimal? Threshold { get; set; }
}

public class SignalContext
{
    [JsonPropertyName("open_positions_count")]
    public int OpenPositionsCount { get; set; }

    [JsonPropertyName("todays_pnl_usd")]
    public decimal TodaysPnlUsd { get; set; }

    [JsonPropertyName("losses_today_same_direction")]
    public int LossesTodaySameDirection { get; set; }

    [JsonPropertyName("dca_group_state")]
    public string? DcaGroupState { get; set; }
}

public class AnalystVerdict
{
    [JsonPropertyName("verdict")]
    public string Verdict { get; set; } = "ALLOW";

    [JsonPropertyName("confidence")]
    public decimal Confidence { get; set; }

    [JsonPropertyName("reasoning")]
    public string Reasoning { get; set; } = string.Empty;

    [JsonPropertyName("red_flags")]
    public string[] RedFlags { get; set; } = Array.Empty<string>();

    [JsonPropertyName("green_flags")]
    public string[] GreenFlags { get; set; } = Array.Empty<string>();

    [JsonPropertyName("review_id")]
    public string ReviewId { get; set; } = string.Empty;

    [JsonPropertyName("latency_ms")]
    public int LatencyMs { get; set; }

    [JsonPropertyName("model")]
    public string? Model { get; set; }

    [JsonPropertyName("tools_used")]
    public int? ToolsUsed { get; set; }

    [JsonPropertyName("fail_open")]
    public bool FailOpen { get; set; }
}
