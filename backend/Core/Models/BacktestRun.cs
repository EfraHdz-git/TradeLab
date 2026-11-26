namespace TradeLab.Core.Models;

public class BacktestRun
{
    public int BacktestId { get; set; }
    public int UserId { get; set; }
    public int StrategyId { get; set; }
    public string Epic { get; set; } = string.Empty;
    public string Resolution { get; set; } = string.Empty;
    public DateTime FromDate { get; set; }
    public DateTime ToDate { get; set; }
    public decimal InitialCapital { get; set; }
    public decimal PositionSize { get; set; }
    public string Status { get; set; } = string.Empty; // running, completed, failed
    public int? TotalTrades { get; set; }
    public int? WinningTrades { get; set; }
    public int? LosingTrades { get; set; }
    public decimal? TotalProfitLoss { get; set; }
    public decimal? WinRate { get; set; }
    public decimal? SharpeRatio { get; set; }
    public decimal? MaxDrawdown { get; set; }
    public decimal? MaxDrawdownPercent { get; set; }
    public DateTime StartedAt { get; set; }
    public DateTime? CompletedAt { get; set; }
    public string? ErrorMessage { get; set; }
    public string? MLStatus { get; set; }
    public string? MLWarning { get; set; }
    public int? MlExitPredictionsAttempted { get; set; }
    public int? MlExitPredictionsSuccessful { get; set; }
    public int? MlExitPredictionsFailed { get; set; }
    public string? MlExitStatus { get; set; }
}
