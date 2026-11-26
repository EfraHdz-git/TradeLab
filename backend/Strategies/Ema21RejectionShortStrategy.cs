using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

/// <summary>
/// EMA21 Rejection Short Strategy - Optimized for MFE ML Training Data Generation
///
/// Entry: Confirmed rejection from EMA21 resistance (price crosses below after testing)
/// Exit: Wide stops to let trades develop and capture true MFE:
///   - Hard stop at 2.5% (wider for 4H candles)
///   - Time exit at 168 hours (42 candles at 4H = 1 week)
///   - No profit targets (let trades run to capture true MFE)
/// </summary>
public class Ema21RejectionShortStrategy : BaseSnapshotStrategy
{
    public override string StrategyName => "EMA21 Rejection Short Strategy";
    public override string StrategyType => "Ema21RejectionShort";

    // Hard stop at 1%
    private readonly decimal _hardStopPct = 0.01m;

    // Max trade duration in hours (24h = 6 candles at 4H)
    private readonly double _maxTradeHours = 24;

    public Ema21RejectionShortStrategy(
        ILogger<Ema21RejectionShortStrategy> logger,
        IIndicatorService indicatorService,
        ISnapshotDataCollector? snapshotCollector = null)
        : base(logger, indicatorService, snapshotCollector)
    {
    }

    public override SignalResult? CheckEntry(StrategyContext context)
    {
        if (context.PreviousCandle == null)
            return null;

        ResetSnapshotTracking();

        var currentPrice = context.CurrentCandle.ClosePrice;
        var prevPrice = context.PreviousCandle.ClosePrice;

        // SHORT ENTRY: Confirmed rejection from EMA21 resistance
        // Previous candle touched EMA21 (within 0.5%), closed above
        // Current candle closes BELOW EMA21 with bearish body
        if (context.PreviousCandle.HighPrice >= context.Ema21 * 0.995m &&
            prevPrice > context.Ema21 &&
            currentPrice < context.Ema21 &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            context.Rsi > 35)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "EMA21_REJECTION_SHORT",
                StopLoss = null,
                TakeProfit = null
            };
        }

        return null;
    }

    public override SignalResult? CheckExit(StrategyContext context)
    {
        if (context.CurrentPosition == null)
            return null;

        var position = context.CurrentPosition;
        var currentPrice = context.CurrentCandle.ClosePrice;

        if (position.Direction != "SELL")
            return null;

        // Calculate current P/L for snapshot tracking
        decimal currentProfitLoss = (position.EntryPrice - currentPrice) * position.Size * 18.5m;
        TrackSnapshotsInExit(context, currentProfitLoss);

        // Calculate price move percentage (for hard stop)
        // For SHORT: loss when price rises above entry
        var priceMovePercent = (currentPrice - position.EntryPrice) / position.EntryPrice;
        var ageHours = (context.CurrentCandle.Timestamp - position.EntryTime).TotalHours;

        // EXIT 1: Hard Stop at 1%
        // For SHORT: loss when price rises above entry
        if (priceMovePercent >= _hardStopPct)
        {
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "hard_stop_1pct"
            };
        }

        // EXIT 2: Time-based exit after 24 hours
        if (ageHours >= _maxTradeHours)
        {
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "time_exit_24h"
            };
        }

        return null;
    }
}
