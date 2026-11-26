using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

/// <summary>
/// EMA50 Bounce Long Strategy - Optimized for MFE ML Training Data Generation
///
/// Entry: Confirmed bounce from EMA50 support (price crosses above after testing)
/// Exit: Wide stops to let trades develop and capture true MFE:
///   - Hard stop at 2.5% (wider for 4H candles)
///   - Time exit at 168 hours (42 candles at 4H = 1 week)
///   - No profit targets (let trades run to capture true MFE)
/// </summary>
public class Ema50BounceLongStrategy : BaseSnapshotStrategy
{
    public override string StrategyName => "EMA50 Bounce Long Strategy";
    public override string StrategyType => "Ema50BounceLong";

    // Hard stop at 1%
    private readonly decimal _hardStopPct = 0.01m;

    // Max trade duration in hours (24h = 6 candles at 4H)
    private readonly double _maxTradeHours = 24;

    public Ema50BounceLongStrategy(
        ILogger<Ema50BounceLongStrategy> logger,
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

        // LONG ENTRY: Confirmed bounce from EMA50 support
        // Previous candle touched EMA50 (within 0.5%), closed below
        // Current candle closes ABOVE EMA50 with bullish body
        if (context.PreviousCandle.LowPrice <= context.Ema50 * 1.005m &&
            prevPrice < context.Ema50 &&
            currentPrice > context.Ema50 &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            context.Rsi < 65)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "EMA50_BOUNCE_LONG",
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

        if (position.Direction != "BUY")
            return null;

        // Calculate current P/L for snapshot tracking
        decimal currentProfitLoss = (currentPrice - position.EntryPrice) * position.Size * 18.5m;
        TrackSnapshotsInExit(context, currentProfitLoss);

        // Calculate price move percentage (for hard stop)
        var priceMovePercent = (position.EntryPrice - currentPrice) / position.EntryPrice;
        var ageHours = (context.CurrentCandle.Timestamp - position.EntryTime).TotalHours;

        // EXIT 1: Hard Stop at 1%
        // For LONG: loss when price drops below entry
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
