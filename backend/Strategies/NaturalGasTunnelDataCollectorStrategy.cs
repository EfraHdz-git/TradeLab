using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

/// <summary>
/// DATA COLLECTION STRATEGY V2 - NOT FOR LIVE TRADING!
///
/// Purpose: Generate training data for ML exit prediction model
///
/// Question to answer: "Will this red trade recover to green if we hold it?"
///
/// Strategy:
/// 1. Same entries as NaturalGasTunnelStrategy
/// 2. Takes profits normally (quick profit, breakeven, trailing)
/// 3. For LOSING trades: Holds much longer (up to $2 loss or 7 days)
/// 4. **KEY CHANGE**: Records SNAPSHOTS at multiple drawdown checkpoints:
///    - When first goes red (-$0.05)
///    - At -$0.10, -$0.25, -$0.50, -$0.75, -$1.00, -$1.50
///    - At final exit
/// 5. Each snapshot captures:
///    - Technical indicators at that moment
///    - Current P/L and drawdown
///    - LABEL: Did trade eventually recover to profit? (YES/NO)
///    - Recovery time if it recovered
///
/// The ML model will learn: "Given current technical context + drawdown, should I hold or exit?"
///
/// NOTE: This requires a new table 'backtest_trade_snapshots' for checkpoint data
/// </summary>
public class NaturalGasTunnelDataCollectorStrategy : IStrategy
{
    public string StrategyName => "Natural Gas Tunnel Data Collector (DO NOT USE LIVE)";
    public string StrategyType => "NaturalGasTunnelDataCollector";

    private readonly ILogger<NaturalGasTunnelDataCollectorStrategy> _logger;
    private readonly IIndicatorService _indicatorService;
    private readonly ISnapshotDataCollector? _snapshotCollector;

    // Snapshot context
    private int _currentBacktestId;
    private int _currentTradeId;

    // PROFIT TAKING - Same as production strategy
    private readonly decimal _quickProfitTarget = 0.20m;
    private readonly decimal _breakevenStop = 0.05m;
    private readonly decimal _trailingStopPercent = 0.015m;

    // DATA COLLECTION PARAMETERS - Allow trades to run longer
    private readonly decimal _maxLossForDataCollection = 2.00m; // $2 loss (2x normal max_loss)
    private readonly int _maxHoursInTrade = 168; // 7 days max hold time

    // Entry filters
    private readonly decimal _rsiOversold = 30m;
    private readonly decimal _rsiOverbought = 70m;

    // SNAPSHOT CHECKPOINTS - Record state at these P/L levels (in dollars)
    private readonly decimal[] _snapshotCheckpoints = new[] { -0.05m, -0.10m, -0.25m, -0.50m, -0.75m, -1.00m, -1.50m };

    // Track which checkpoints we've already captured for current position
    private HashSet<decimal> _capturedCheckpoints = new HashSet<decimal>();
    private bool _hasEverBeenProfitable = false;
    private DateTime? _firstProfitableTime = null;

    public NaturalGasTunnelDataCollectorStrategy(
        ILogger<NaturalGasTunnelDataCollectorStrategy> logger,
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

    public SignalResult? CheckEntry(StrategyContext context)
    {
        // SAME ENTRIES AS PRODUCTION STRATEGY
        if (context.PreviousCandle == null)
            return null;

        // Reset tracking for new position
        _capturedCheckpoints.Clear();
        _hasEverBeenProfitable = false;
        _firstProfitableTime = null;

        var currentPrice = context.CurrentCandle.ClosePrice;
        var prevPrice = context.PreviousCandle.ClosePrice;

        // LONG ENTRY: Confirmed bounce from 21 EMA support
        if (context.PreviousCandle.LowPrice <= context.Ema21 * 1.005m &&
            prevPrice < context.Ema21 &&
            currentPrice > context.Ema21 &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            context.Rsi < 65)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "confirmed_bounce_long",
                StopLoss = null,
                TakeProfit = currentPrice + _quickProfitTarget
            };
        }

        // SHORT ENTRY: Confirmed rejection from 21 EMA resistance
        if (context.PreviousCandle.HighPrice >= context.Ema21 * 0.995m &&
            prevPrice > context.Ema21 &&
            currentPrice < context.Ema21 &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            context.Rsi > 35)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "confirmed_rejection_short",
                StopLoss = null,
                TakeProfit = currentPrice - _quickProfitTarget
            };
        }

        // LONG ENTRY: Extreme RSI oversold
        if (context.Rsi < _rsiOversold &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.ClosePrice - context.CurrentCandle.OpenPrice) > (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "rsi_oversold_confirmed",
                StopLoss = null,
                TakeProfit = currentPrice + _quickProfitTarget
            };
        }

        // SHORT ENTRY: Extreme RSI overbought
        if (context.Rsi > _rsiOverbought &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.OpenPrice - context.CurrentCandle.ClosePrice) > (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m)
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "rsi_overbought_confirmed",
                StopLoss = null,
                TakeProfit = currentPrice - _quickProfitTarget
            };
        }

        return null;
    }

    public SignalResult? CheckExit(StrategyContext context)
    {
        if (context.CurrentPosition == null)
            return null;

        var position = context.CurrentPosition;
        var currentPrice = context.CurrentCandle.ClosePrice;
        decimal currentProfitLoss;

        // Calculate time in trade
        var timeInTrade = context.CurrentCandle.Timestamp - position.EntryTime;
        var hoursInTrade = (int)timeInTrade.TotalHours;

        // Track if trade has been profitable (for recovery labels)
        if (position.Direction == "BUY")
            currentProfitLoss = (currentPrice - position.EntryPrice) * position.Size * 18.5m;
        else
            currentProfitLoss = (position.EntryPrice - currentPrice) * position.Size * 18.5m;

        if (currentProfitLoss > 0 && !_hasEverBeenProfitable)
        {
            _hasEverBeenProfitable = true;
            _firstProfitableTime = context.CurrentCandle.Timestamp;
        }

        // CHECK FOR SNAPSHOT CHECKPOINTS
        CheckAndCaptureSnapshot(context, currentProfitLoss, hoursInTrade);

        if (position.Direction == "BUY")
        {
            currentProfitLoss = (currentPrice - position.EntryPrice) * position.Size * 18.5m;
            decimal quickProfitThreshold = _quickProfitTarget * position.Size * 18.5m;
            decimal maxLossThreshold = _maxLossForDataCollection * position.Size * 18.5m;

            // === PROFIT TAKING (SAME AS PRODUCTION) ===

            // 1. QUICK PROFIT
            if (currentProfitLoss >= quickProfitThreshold)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "quick_profit"
                };
            }

            // 2. BREAKEVEN PROTECTION
            if (position.BreakevenActivated && currentProfitLoss < _breakevenStop)
            {
                if (currentProfitLoss >= -0.10m)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "breakeven_stop"
                    };
                }
            }

            if (position.BreakevenActivated && currentProfitLoss >= _breakevenStop)
            {
                // EMA cross exit
                if (currentPrice < context.Ema21 && currentProfitLoss >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "ema21_cross_down"
                    };
                }

                // Trailing stop
                var trailStop = position.HighestPrice * (1 - _trailingStopPercent);
                if (currentPrice < trailStop && currentProfitLoss >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "trailing_stop"
                    };
                }
            }

            // === DATA COLLECTION EXITS (EXTENDED) ===

            // Exit 1: Max loss reached ($2 = 2x normal)
            if (currentProfitLoss <= -maxLossThreshold)
            {
                _logger.LogInformation("DATA EXIT: Trade {Dir} hit max loss ${PL} after {Hours}h - this trade did NOT recover",
                    position.Direction, currentProfitLoss, hoursInTrade);
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "data_max_loss_no_recovery"
                };
            }

            // Exit 2: Max time in trade (7 days)
            if (hoursInTrade >= _maxHoursInTrade)
            {
                _logger.LogInformation("DATA EXIT: Trade {Dir} held for {Hours}h with P/L ${PL} - timeout",
                    position.Direction, hoursInTrade, currentProfitLoss);
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = currentProfitLoss < 0 ? "data_timeout_still_losing" : "data_timeout_recovered"
                };
            }

            // Exit 3: EXTREME moves (flash crash protection)
            // If loss velocity > $5/hour, exit immediately
            if (hoursInTrade > 0)
            {
                var lossVelocity = Math.Abs(currentProfitLoss) / hoursInTrade;
                if (currentProfitLoss < 0 && lossVelocity > 5m)
                {
                    _logger.LogWarning("DATA EXIT: Flash crash detected - velocity ${Velocity}/hour",
                        lossVelocity);
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "data_flash_crash"
                    };
                }
            }
        }
        else // SELL
        {
            currentProfitLoss = (position.EntryPrice - currentPrice) * position.Size * 18.5m;
            decimal quickProfitThreshold = _quickProfitTarget * position.Size * 18.5m;
            decimal maxLossThreshold = _maxLossForDataCollection * position.Size * 18.5m;

            // === PROFIT TAKING (SAME AS PRODUCTION) ===

            if (currentProfitLoss >= quickProfitThreshold)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "quick_profit"
                };
            }

            if (position.BreakevenActivated && currentProfitLoss < _breakevenStop)
            {
                if (currentProfitLoss >= -0.10m)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "breakeven_stop"
                    };
                }
            }

            if (position.BreakevenActivated && currentProfitLoss >= _breakevenStop)
            {
                if (currentPrice > context.Ema21)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "ema21_cross_up"
                    };
                }

                var trailStop = position.LowestPrice * (1 + _trailingStopPercent);
                if (currentPrice > trailStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "trailing_stop"
                    };
                }
            }

            // === DATA COLLECTION EXITS (EXTENDED) ===

            if (currentProfitLoss <= -maxLossThreshold)
            {
                _logger.LogInformation("DATA EXIT: Trade {Dir} hit max loss ${PL} after {Hours}h - this trade did NOT recover",
                    position.Direction, currentProfitLoss, hoursInTrade);
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "data_max_loss_no_recovery"
                };
            }

            if (hoursInTrade >= _maxHoursInTrade)
            {
                _logger.LogInformation("DATA EXIT: Trade {Dir} held for {Hours}h with P/L ${PL} - timeout",
                    position.Direction, hoursInTrade, currentProfitLoss);
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = currentProfitLoss < 0 ? "data_timeout_still_losing" : "data_timeout_recovered"
                };
            }

            if (hoursInTrade > 0)
            {
                var lossVelocity = Math.Abs(currentProfitLoss) / hoursInTrade;
                if (currentProfitLoss < 0 && lossVelocity > 5m)
                {
                    _logger.LogWarning("DATA EXIT: Flash crash detected - velocity ${Velocity}/hour",
                        lossVelocity);
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "data_flash_crash"
                    };
                }
            }
        }

        return null;
    }

    /// <summary>
    /// Captures snapshots at key P/L checkpoints for ML training data.
    /// Each snapshot records current technical state + whether trade eventually recovered.
    /// </summary>
    private void CheckAndCaptureSnapshot(StrategyContext context, decimal currentProfitLoss, int hoursInTrade)
    {
        // Check each checkpoint to see if we've crossed it and haven't captured it yet
        foreach (var checkpoint in _snapshotCheckpoints)
        {
            // Only capture if we've reached this loss level and haven't captured it yet
            if (currentProfitLoss <= checkpoint && !_capturedCheckpoints.Contains(checkpoint))
            {
                _capturedCheckpoints.Add(checkpoint);

                var position = context.CurrentPosition;
                if (position == null) continue;

                // Calculate derived features
                var priceEmaRatio = context.Ema21 > 0 ? (context.CurrentCandle.ClosePrice - context.Ema21) / context.Ema21 * 100 : 0;
                var rsiDirection = context.Rsi < 30 ? "oversold" : (context.Rsi > 70 ? "overbought" : "neutral");
                var macdTrend = context.MacdHistogram > 0 ? "bullish" : (context.MacdHistogram < 0 ? "bearish" : "neutral");

                // Create snapshot data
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
                    SnapshotMaxDrawdown = currentProfitLoss, // Current drawdown at this point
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

                // Save to database if collector is available
                if (_snapshotCollector != null)
                {
                    try
                    {
                        _snapshotCollector.SaveSnapshotAsync(snapshot).Wait();
                        _logger.LogInformation("Snapshot saved to DB: Trade={TradeId}, Checkpoint=${Checkpoint}, P/L=${PL:F2}",
                            _currentTradeId, checkpoint, currentProfitLoss);
                    }
                    catch (Exception ex)
                    {
                        _logger.LogError(ex, "Failed to save snapshot for trade {TradeId} at checkpoint {Checkpoint}",
                            _currentTradeId, checkpoint);
                    }
                }
                else
                {
                    // Fallback to logging only
                    _logger.LogWarning(
                        "SNAPSHOT CAPTURED: Checkpoint=${Checkpoint} | Current P/L=${PL:F2} | " +
                        "Time in trade={Hours}h | RSI={RSI:F1} | Price/EMA21={PriceEmaRatio:F4} | " +
                        "Has been profitable={WasGreen} | Direction={Dir}",
                        checkpoint, currentProfitLoss, hoursInTrade,
                        context.Rsi, priceEmaRatio, _hasEverBeenProfitable, position.Direction
                    );
                }
            }
        }
    }
}
