using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

/// <summary>
/// Base class for strategies that capture snapshot data for ML training.
/// Handles all snapshot collection logic so individual strategies don't need to duplicate it.
/// </summary>
public abstract class BaseSnapshotStrategy : IStrategy
{
    protected readonly ILogger _logger;
    protected readonly IIndicatorService _indicatorService;
    protected readonly ISnapshotDataCollector? _snapshotCollector;

    // Snapshot context
    private int _currentBacktestId;
    private int _currentTradeId;

    // SNAPSHOT CHECKPOINTS - Record state at these P/L levels (in dollars)
    private readonly decimal[] _snapshotCheckpoints = new[] { -0.05m, -0.10m, -0.25m, -0.50m, -0.75m, -1.00m, -1.50m };

    // Track which checkpoints we've already captured for current position
    private HashSet<decimal> _capturedCheckpoints = new HashSet<decimal>();
    private bool _hasEverBeenProfitable = false;
    private DateTime? _firstProfitableTime = null;

    public abstract string StrategyName { get; }
    public abstract string StrategyType { get; }

    protected BaseSnapshotStrategy(
        ILogger logger,
        IIndicatorService indicatorService,
        ISnapshotDataCollector? snapshotCollector = null)
    {
        _logger = logger;
        _indicatorService = indicatorService;
        _snapshotCollector = snapshotCollector;
    }

    public void SetSnapshotContext(int backtestId, int tradeId)
    {
        _currentBacktestId = backtestId;
        _currentTradeId = tradeId;
    }

    public void UpdateSnapshotLabels(int tradeId, decimal finalProfitLoss, string exitReason, DateTime exitTime, DateTime entryTime)
    {
        if (_snapshotCollector == null || _capturedCheckpoints.Count == 0) return;

        // Determine if trade recovered to green
        bool didRecover = finalProfitLoss > 0 || _hasEverBeenProfitable;

        // Calculate recovery time if trade was green at some point
        decimal? recoveryTimeHours = null;
        if (didRecover && _firstProfitableTime.HasValue)
        {
            recoveryTimeHours = (decimal)((_firstProfitableTime.Value - entryTime).TotalHours);
        }

        try
        {
            _snapshotCollector.UpdateSnapshotLabelsAsync(
                _currentBacktestId, tradeId, didRecover, recoveryTimeHours,
                finalProfitLoss, exitReason, exitTime
            ).Wait();

            _logger.LogInformation("Updated {Count} snapshot labels for trade {TradeId}: DidRecover={DidRecover}",
                _capturedCheckpoints.Count, tradeId, didRecover);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to update snapshot labels for trade {TradeId}", tradeId);
        }
    }

    /// <summary>
    /// Call this at the beginning of CheckEntry to reset snapshot tracking for new position
    /// </summary>
    protected void ResetSnapshotTracking()
    {
        _capturedCheckpoints.Clear();
        _hasEverBeenProfitable = false;
        _firstProfitableTime = null;
    }

    /// <summary>
    /// Call this in CheckExit to track profitability and capture snapshots
    /// </summary>
    protected void TrackSnapshotsInExit(StrategyContext context, decimal currentProfitLoss)
    {
        // Track if trade has been profitable (for recovery labels)
        if (currentProfitLoss > 0 && !_hasEverBeenProfitable)
        {
            _hasEverBeenProfitable = true;
            _firstProfitableTime = context.CurrentCandle.Timestamp;
        }

        // Calculate time in trade
        var position = context.CurrentPosition;
        if (position == null) return;

        var timeInTrade = context.CurrentCandle.Timestamp - position.EntryTime;
        var hoursInTrade = (int)timeInTrade.TotalHours;

        // CHECK FOR SNAPSHOT CHECKPOINTS
        CheckAndCaptureSnapshot(context, currentProfitLoss, hoursInTrade);
    }

    /// <summary>
    /// Captures snapshots at key P/L checkpoints for ML training data.
    /// </summary>
    private void CheckAndCaptureSnapshot(StrategyContext context, decimal currentProfitLoss, int hoursInTrade)
    {
        foreach (var checkpoint in _snapshotCheckpoints)
        {
            if (currentProfitLoss <= checkpoint && !_capturedCheckpoints.Contains(checkpoint))
            {
                _capturedCheckpoints.Add(checkpoint);

                var position = context.CurrentPosition;
                if (position == null) continue;

                var priceEmaRatio = context.Ema21 > 0 ? (context.CurrentCandle.ClosePrice - context.Ema21) / context.Ema21 * 100 : 0;
                var rsiDirection = context.Rsi < 30 ? "oversold" : (context.Rsi > 70 ? "overbought" : "neutral");
                var macdTrend = context.MacdHistogram > 0 ? "bullish" : (context.MacdHistogram < 0 ? "bearish" : "neutral");

                var snapshot = new SnapshotData
                {
                    BacktestId = _currentBacktestId,
                    TradeId = _currentTradeId,
                    SnapshotType = "red_checkpoint",
                    SnapshotTime = context.CurrentCandle.Timestamp,
                    TimeInTradeHours = hoursInTrade,
                    SnapshotProfitLoss = currentProfitLoss,
                    SnapshotProfitLossPercent = position.EntryPrice > 0 ?
                        (currentProfitLoss / (position.EntryPrice * position.Size * 18.5m)) * 100 : 0,
                    SnapshotMaxDrawdown = currentProfitLoss,
                    SnapshotPrice = context.CurrentCandle.ClosePrice,
                    SnapshotRsi = context.Rsi,
                    SnapshotEma9 = context.Ema9,
                    SnapshotEma21 = context.Ema21,
                    SnapshotEma50 = context.Ema50,
                    SnapshotAtr = context.Atr,
                    SnapshotAdx = context.Adx,
                    SnapshotMacd = context.Macd,
                    SnapshotMacdSignal = context.MacdSignal,
                    SnapshotMacdHistogram = context.MacdHistogram,
                    SnapshotBbUpper = context.BbUpper,
                    SnapshotBbMiddle = context.BbMiddle,
                    SnapshotBbLower = context.BbLower,
                    SnapshotBbWidth = context.BbWidth,
                    SnapshotVolume = context.CurrentCandle.Volume,
                    SnapshotVolumeSma = context.VolumeSma,
                    SnapshotVolumeRatio = context.VolumeSma.HasValue && context.VolumeSma.Value > 0
                        ? context.CurrentCandle.Volume / context.VolumeSma.Value
                        : null,
                    Direction = position.Direction,
                    EntryPrice = position.EntryPrice,
                    EntryReason = position.EntryReason,
                    PriceDistanceFromEma21Percent = priceEmaRatio,
                    RsiDirection = rsiDirection,
                    MacdTrend = macdTrend
                };

                if (_snapshotCollector != null)
                {
                    try
                    {
                        _snapshotCollector.SaveSnapshotAsync(snapshot).Wait();
                        _logger.LogInformation("Snapshot saved: Trade={TradeId}, Checkpoint=${Checkpoint}, P/L=${PL:F2}",
                            _currentTradeId, checkpoint, currentProfitLoss);
                    }
                    catch (Exception ex)
                    {
                        _logger.LogError(ex, "Failed to save snapshot for trade {TradeId}", _currentTradeId);
                    }
                }
            }
        }
    }

    // Abstract methods that child strategies must implement
    public abstract SignalResult? CheckEntry(StrategyContext context);
    public abstract SignalResult? CheckExit(StrategyContext context);
}
