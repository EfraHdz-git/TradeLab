using TradeLab.Core.Interfaces;
using TradeLab.Services;
using TradeLab.Core.Models;

namespace TradeLab.Strategies;

/// <summary>
/// Unified ML Strategy 15-Minute Version
/// Same logic as UnifiedMLStrategy but operates on 15-minute candles for entries
///
/// KEY DIFFERENCES FROM H1 VERSION:
/// - Entry signals checked every 15 minutes (at :00, :15, :30, :45)
/// - MFE Direction Flip exit STILL runs hourly (at :00 only) - uses H1 model
/// - Dynamic stops and emergency stops work on every candle
///
/// ENTRY (every 15 min):
/// - Rule-based patterns (EMA21 bounce, EMA50 rejection, RSI overbought)
/// - ADX filters and hour filters still apply
/// - Unique Direction Rule (no duplicate same-direction positions)
///
/// EXIT:
/// - Emergency Stop-Loss (0.75% of entry price) - every candle
/// - Early Exit for non-performing trades - every candle
/// - MFE Direction Flip (PRIMARY signal - at HOURLY boundary only)
/// - Dynamic Stop-Loss (R-based tiers) - every candle
/// </summary>
public class UnifiedMLStrategy15Min : BaseSnapshotStrategy
{
    public override string StrategyName => "Unified ML Strategy 15Min";
    public override string StrategyType => "UnifiedML15Min";

    private readonly MLPredictionService _mlService;
    private readonly IConfiguration _configuration;

    // Emergency Stop-Loss: 0.50% of entry price
    private const decimal EMERGENCY_STOP_LOSS_PCT = 0.75m;

    // State Tracking - now tracks 15-min candles
    private DateTime _lastM15CandleProcessed = DateTime.MinValue;
    private DateTime _lastReversalCheckHour = DateTime.MinValue; // Still hourly for MFE flip

    // Direction Tracking for Unique Direction Rule
    private string? _currentPositionDirection = null;

    // Position Tracking
    private decimal _currentStopLoss = 0m;
    private bool _tier1Activated = false;
    private decimal _maxProfitReached = 0m;

    // 2-Tier Dynamic Stop Loss (R-based)
    private readonly decimal _tier1ThresholdR = 0.23m;
    private readonly decimal _tier1ProtectedProfitR = 0.13m;
    private readonly decimal _tier2IncrementR = 0.20m;
    private readonly decimal _tier2StopIncrementR = 0.10m;

    // Early exit for non-performing trades (fixed MXN threshold)
    // If trade hasn't shown enough profit potential after 2 hours, cut losses early
    private const decimal EARLY_EXIT_HOURS = 2.0m;
    private const decimal EARLY_EXIT_MAX_PROFIT_THRESHOLD_MXN = 75m; // Exit if MaxProfit <= $75 MXN

    // MOMENTUM ENTRY FILTER - ADX thresholds
    private const decimal MIN_ADX_THRESHOLD_SHORT = 20m;
    private const decimal MIN_ADX_THRESHOLD_LONG = 20m;
    private const decimal ADX_BLOCK_LONG_MIN = 35m;
    private const decimal ADX_BLOCK_LONG_MAX = 40m;
    private const decimal ADX_CAP_LONG = 50m;

    // RSI thresholds
    private const decimal RSI_OVERSOLD = 30m;
    private const decimal RSI_OVERBOUGHT = 70m;

    // Fixed position size
    private const decimal DEFAULT_POSITION_SIZE = 500m;

    // ADX SWEET SPOT - Best performing range (no longer using multiplier)
    private const decimal ADX_SWEET_SPOT_MIN = 40m;
    private const decimal ADX_SWEET_SPOT_MAX = 50m;

    // HOUR FILTER - Skip losing hours (UTC)
    private static readonly int[] BLOCKED_HOURS_UTC = { 0, 3, 6, 10, 13, 16 };

    public UnifiedMLStrategy15Min(
        ILogger<UnifiedMLStrategy15Min> logger,
        IIndicatorService indicatorService,
        MLPredictionService mlService,
        IConfiguration configuration,
        ISnapshotDataCollector? snapshotCollector = null)
        : base(logger, indicatorService, snapshotCollector)
    {
        _mlService = mlService;
        _configuration = configuration;
    }

    /// <summary>
    /// CheckEntry - Process entry signals every 15 minutes
    /// </summary>
    public override SignalResult? CheckEntry(StrategyContext context)
    {
        ResetSnapshotTracking();

        var currentCandle = context.CurrentCandle;

        // Process each M15 candle once (at :00, :15, :30, :45 minute marks)
        if (currentCandle.Timestamp.Minute % 15 != 0)
        {
            return null;
        }

        if (currentCandle.Timestamp <= _lastM15CandleProcessed)
        {
            return null;
        }

        var signal = ProcessTunnelEntry(context);
        _lastM15CandleProcessed = currentCandle.Timestamp;

        if (signal != null)
        {
            ResetPositionState();
            _currentPositionDirection = signal.SignalType == "ENTRY_LONG" ? "BUY" : "SELL";

            _logger.LogInformation("🎯 M15 Entry: {Signal} at {Price} - {Reason}",
                signal.SignalType, currentCandle.ClosePrice, signal.Reason);
        }

        return signal;
    }

    /// <summary>
    /// Process entry patterns on 15-minute candles
    /// Same patterns as H1 version
    /// </summary>
    private SignalResult? ProcessTunnelEntry(StrategyContext context)
    {
        try
        {
            if (context.PreviousCandle == null)
                return null;

            var candle = context.CurrentCandle;
            var prevCandle = context.PreviousCandle;
            var currentPrice = candle.ClosePrice;
            var prevPrice = prevCandle.ClosePrice;

            string? tunnelSignalType = null;
            string? tunnelReason = null;

            // HOUR FILTER - Skip losing hours
            if (BLOCKED_HOURS_UTC.Contains(candle.Timestamp.Hour))
            {
                return null;
            }

            decimal positionSize = _configuration.GetValue<decimal>("TradingSystem:PositionSize", DEFAULT_POSITION_SIZE);

            // === LONGS: EMA21 Bounce ===
            bool ema21Bounce = prevCandle.LowPrice <= context.Ema21 * 1.005m &&
                               prevPrice < context.Ema21 &&
                               currentPrice > context.Ema21;

            if (ema21Bounce &&
                candle.ClosePrice > candle.OpenPrice &&
                context.Rsi < 65)
            {
                if (context.Adx < MIN_ADX_THRESHOLD_LONG)
                {
                    _logger.LogDebug("🚫 LONG BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD_LONG);
                    return null;
                }

                if (context.Adx >= ADX_BLOCK_LONG_MIN && context.Adx < ADX_BLOCK_LONG_MAX)
                {
                    _logger.LogDebug("🚫 LONG BLOCKED: ADX {Adx:F1} in bad zone 35-40", context.Adx);
                    return null;
                }

                if (context.Adx >= ADX_CAP_LONG)
                {
                    _logger.LogDebug("🚫 LONG BLOCKED: ADX {Adx:F1} >= {Cap:F0} (capped)", context.Adx, ADX_CAP_LONG);
                    return null;
                }

                tunnelSignalType = "ENTRY_LONG";
                tunnelReason = "confirmed_bounce_long_EMA21_M15";

                _logger.LogInformation("✅ [M15_LONG] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                    tunnelReason, positionSize, context.Adx, context.Rsi);

                return new SignalResult
                {
                    SignalType = tunnelSignalType,
                    Reason = tunnelReason,
                    StopLoss = null,
                    TakeProfit = null,
                    PositionSize = positionSize
                };
            }

            // === SHORTS: EMA50 Rejection ===
            bool ema50Rejection = prevCandle.HighPrice >= context.Ema50 * 0.995m &&
                                  prevPrice > context.Ema50 &&
                                  currentPrice < context.Ema50 &&
                                  candle.ClosePrice < candle.OpenPrice &&
                                  context.Rsi > 35;

            if (ema50Rejection)
            {
                if (context.Adx < MIN_ADX_THRESHOLD_SHORT)
                {
                    _logger.LogDebug("🚫 EMA50 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD_SHORT);
                    return null;
                }

                tunnelSignalType = "ENTRY_SHORT";
                tunnelReason = "confirmed_rejection_short_EMA50_M15";

                _logger.LogInformation("✅ [M15_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                    tunnelReason, positionSize, context.Adx, context.Rsi);

                return new SignalResult
                {
                    SignalType = tunnelSignalType,
                    Reason = tunnelReason,
                    StopLoss = null,
                    TakeProfit = null,
                    PositionSize = positionSize
                };
            }

            // === SHORTS: RSI Overbought ===
            if (context.Rsi > RSI_OVERBOUGHT &&
                candle.ClosePrice < candle.OpenPrice &&
                (candle.OpenPrice - candle.ClosePrice) > (candle.HighPrice - candle.LowPrice) * 0.6m)
            {
                if (context.Adx < MIN_ADX_THRESHOLD_SHORT)
                {
                    _logger.LogDebug("🚫 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD_SHORT);
                    return null;
                }

                tunnelSignalType = "ENTRY_SHORT";
                tunnelReason = "rsi_overbought_confirmed_M15";

                _logger.LogInformation("✅ [M15_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                    tunnelReason, positionSize, context.Adx, context.Rsi);

                return new SignalResult
                {
                    SignalType = tunnelSignalType,
                    Reason = tunnelReason,
                    StopLoss = null,
                    TakeProfit = null,
                    PositionSize = positionSize
                };
            }

            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in ProcessTunnelEntry");
        }

        return null;
    }

    /// <summary>
    /// CheckExit - Same priority order as H1 version
    /// MFE Direction Flip still runs at HOURLY boundary only
    /// </summary>
    public override SignalResult? CheckExit(StrategyContext context)
    {
        var position = context.CurrentPosition;
        if (position == null) return null;

        var candle = context.CurrentCandle;
        var currentPrice = candle.ClosePrice;
        bool isLong = position.Direction == "BUY";

        decimal profitLoss = CalculateProfitLoss(position, currentPrice);

        // PRIORITY 1: Emergency Stop-Loss
        var emergencyExit = CheckEmergencyStopLoss(position, candle, currentPrice, profitLoss);
        if (emergencyExit != null) return emergencyExit;

        // PRIORITY 1.5: Early Exit for LOSING trades only (after 30 minutes)
        // Only exit trades that are in loss after 30 minutes
        var tradeAge = candle.Timestamp - position.EntryTime;

        if (tradeAge.TotalHours >= (double)EARLY_EXIT_HOURS && profitLoss < 0)
        {
            _logger.LogWarning("🎯 EARLY EXIT (LOSING TRADE): {Direction} held {Minutes:F0}min | Current P/L=${PL:F2}",
                position.Direction, tradeAge.TotalMinutes, profitLoss);
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "early_exit"
            };
        }

        // PRIORITY 2: Calculate max profit from candle HIGH/LOW
        decimal bestPriceInCandle = isLong ? candle.HighPrice : candle.LowPrice;
        decimal maxProfitInCandle = CalculateProfitLoss(position, bestPriceInCandle);

        if (maxProfitInCandle > _maxProfitReached)
        {
            _maxProfitReached = maxProfitInCandle;
        }

        if (profitLoss > position.MaxProfit)
        {
            position.MaxProfit = profitLoss;
        }
        if (profitLoss < position.MaxDrawdown)
        {
            position.MaxDrawdown = profitLoss;
        }

        TrackSnapshotsInExit(context, profitLoss);

        // PRIORITY 3: Update Dynamic Stops
        if (_maxProfitReached > 0)
        {
            UpdateDynamicStopLoss(position, _maxProfitReached);
        }

        // PRIORITY 4: Check Intraday Stop Hit
        var intradayExit = CheckIntradayStopLossTakeProfit(context, position, candle);
        if (intradayExit != null) return intradayExit;

        // PRIORITY 5: HOURLY MFE Direction Flip (at hour boundary only)
        // KEY: This still runs at :00 only, even though entries are M15
        if (candle.Timestamp.Minute == 0 && profitLoss > 0)
        {
            var mfeFlipExit = CheckHourlyMfeDirectionFlip(context, position, profitLoss);
            if (mfeFlipExit != null) return mfeFlipExit;
        }

        // PRIORITY 6: Check Dynamic Stop at Close
        var stopLossExit = CheckDynamicStopLoss(position, currentPrice, profitLoss);
        if (stopLossExit != null) return stopLossExit;

        return null;
    }

    private SignalResult? CheckEmergencyStopLoss(BacktestPosition position, HistoricalCandle candle, decimal currentPrice, decimal profitLoss)
    {
        decimal entryPrice = position.EntryPrice;
        decimal emergencyStopDistance = entryPrice * EMERGENCY_STOP_LOSS_PCT;

        bool isLong = position.Direction == "BUY";

        if (isLong)
        {
            decimal emergencyStopPrice = entryPrice - emergencyStopDistance;
            if (candle.LowPrice <= emergencyStopPrice)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "emergency_stop"
                };
            }
        }
        else
        {
            decimal emergencyStopPrice = entryPrice + emergencyStopDistance;
            if (candle.HighPrice >= emergencyStopPrice)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "emergency_stop"
                };
            }
        }

        return null;
    }

    private SignalResult? CheckIntradayStopLossTakeProfit(StrategyContext context, BacktestPosition position, HistoricalCandle candle)
    {
        bool isLong = position.Direction == "BUY";

        if (_currentStopLoss != 0)
        {
            if (isLong && candle.LowPrice <= _currentStopLoss)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "dynamic_stop"
                };
            }
            else if (!isLong && candle.HighPrice >= _currentStopLoss)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "dynamic_stop"
                };
            }
        }

        if (position.TakeProfit.HasValue)
        {
            if (isLong && candle.HighPrice >= position.TakeProfit.Value)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "take_profit"
                };
            }
            else if (!isLong && candle.LowPrice <= position.TakeProfit.Value)
            {
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "take_profit"
                };
            }
        }

        return null;
    }

    /// <summary>
    /// Hourly MFE Direction Flip Check - STILL runs at hourly boundary only
    /// Uses H1 MFE model even though entries are M15
    /// </summary>
    private SignalResult? CheckHourlyMfeDirectionFlip(StrategyContext context, BacktestPosition position, decimal profitLoss)
    {
        try
        {
            var candle = context.CurrentCandle;
            var currentHourBoundary = new DateTime(
                candle.Timestamp.Year, candle.Timestamp.Month, candle.Timestamp.Day,
                candle.Timestamp.Hour, 0, 0, DateTimeKind.Utc);

            if (_lastReversalCheckHour >= currentHourBoundary)
            {
                return null;
            }

            _lastReversalCheckHour = currentHourBoundary;

            var midPrice = candle.ClosePrice;

            decimal volumeSma = 0m;
            if (context.HistoricalCandles.Count >= 20)
            {
                var last20 = context.HistoricalCandles.TakeLast(20).ToList();
                volumeSma = last20.Average(c => c.Volume ?? 0m);
            }

            // Call MFE H1 Model (same model as H1 version)
            var mfePrediction = _mlService.PredictMfeEntryAsync(
                midPrice,
                context.Ema9, context.Ema21, context.Ema50,
                context.Rsi, context.Atr, context.Adx,
                context.Macd, context.MacdSignal, context.MacdHistogram,
                context.BbUpper, context.BbLower, context.BbWidth,
                candle.Volume, volumeSma, candle.Timestamp
            ).Result;

            if (mfePrediction == null || !mfePrediction.Success)
            {
                _logger.LogWarning("MFE prediction failed for reversal check");
                return null;
            }

            bool mfeDirectionFlipped = mfePrediction.Direction != position.Direction;

            // Call Reversal Model
            var tradeAge = candle.Timestamp - position.EntryTime;
            var timeInMinutes = (int)tradeAge.TotalMinutes;

            decimal profitPct = position.Direction == "BUY"
                ? ((midPrice - position.EntryPrice) / position.EntryPrice) * 100m
                : ((position.EntryPrice - midPrice) / position.EntryPrice) * 100m;

            decimal maxDrawdownPct = position.EntryPrice > 0 && position.Size > 0
                ? (position.MaxDrawdown / (position.EntryPrice * position.Size)) * 100m
                : 0m;

            var reversalRequest = new
            {
                snapshot = new
                {
                    price = (float)midPrice,
                    ema9 = (float)context.Ema9,
                    ema21 = (float)context.Ema21,
                    ema50 = (float)context.Ema50,
                    rsi = (float)context.Rsi,
                    atr = (float)context.Atr,
                    adx = (float)context.Adx,
                    macd = (float)context.Macd,
                    macd_signal = (float)context.MacdSignal,
                    macd_hist = (float)context.MacdHistogram,
                    bb_upper = (float)context.BbUpper,
                    bb_middle = (float)context.BbMiddle,
                    bb_lower = (float)context.BbLower,
                    volume = (float)(candle.Volume ?? 0m),
                    volume_sma = (float)volumeSma,
                    current_profit_pct = (float)profitPct,
                    max_drawdown_pct = (float)maxDrawdownPct,
                    time_in_trade_minutes = timeInMinutes,
                    entry_price = (float)position.EntryPrice,
                    direction = position.Direction == "BUY" ? 1 : -1
                }
            };

            var reversalPrediction = _mlService.PredictReversalAsync(reversalRequest).Result;

            var reversalThreshold = _configuration.GetValue<decimal>("PositionMonitor:ReversalThreshold", 0.50m);
            bool reversalSignal = reversalPrediction != null && reversalPrediction.ProbabilityReversal >= reversalThreshold;

            if (mfeDirectionFlipped)
            {
                _logger.LogWarning("🔴 HOURLY EXIT (MFE FLIP): {TradeDir} → MFE now favors {MfeDir} | " +
                    "P/L ${PL:F2} | Reversal: {RevProb:P2}",
                    position.Direction, mfePrediction.Direction, profitLoss,
                    reversalPrediction?.ProbabilityReversal ?? 0);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "mfe_flip"
                };
            }
            else if (reversalSignal)
            {
                _logger.LogWarning("🟡 REVERSAL WARNING: {TradeDir} | P/L ${PL:F2} | " +
                    "Reversal: {RevProb:P2} >= {Thresh:P0} | MFE still {MfeDir} (not closing)",
                    position.Direction, profitLoss,
                    reversalPrediction?.ProbabilityReversal ?? 0, reversalThreshold,
                    mfePrediction.Direction);

                return null;
            }
            else
            {
                _logger.LogDebug("✅ HOURLY HOLD: {TradeDir} | P/L ${PL:F2} | MFE: {MfeDir} | Reversal: {RevProb:P2}",
                    position.Direction, profitLoss, mfePrediction.Direction,
                    reversalPrediction?.ProbabilityReversal ?? 0);

                return null;
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in CheckHourlyMfeDirectionFlip");
            return null;
        }
    }

    private void UpdateDynamicStopLoss(BacktestPosition position, decimal profitLoss)
    {
        bool isLong = position.Direction == "BUY";
        decimal entryPrice = position.EntryPrice;

        decimal R_mxn = position.Size * 1.5m;

        var tier1Threshold = _tier1ThresholdR * R_mxn;
        var tier1ProtectedProfit = _tier1ProtectedProfitR * R_mxn;
        var tier2IncrementSize = _tier2IncrementR * R_mxn;
        var tier2StopIncrement = _tier2StopIncrementR * R_mxn;

        decimal newStopLevel = 0m;
        decimal protectedProfit = 0m;

        if (_maxProfitReached >= tier1Threshold && _tier1Activated)
        {
            decimal profitAboveThreshold = _maxProfitReached - tier1Threshold;
            int incrementNumber = (int)Math.Floor(profitAboveThreshold / tier2IncrementSize);

            if (incrementNumber > 0)
            {
                decimal tier2ProtectedProfit = tier1ProtectedProfit + (incrementNumber * tier2StopIncrement);

                if (tier2ProtectedProfit > protectedProfit)
                {
                    protectedProfit = tier2ProtectedProfit;

                    if (isLong)
                    {
                        newStopLevel = entryPrice + (protectedProfit / (position.Size * 18.5m));
                    }
                    else
                    {
                        newStopLevel = entryPrice - (protectedProfit / (position.Size * 18.5m));
                    }

                    if (newStopLevel != _currentStopLoss)
                    {
                        _currentStopLoss = newStopLevel;
                        _logger.LogInformation("🟣 TIER 2 UPDATE: Lock ${Locked:F2} @ ${SL:F4} | P/L=${PL:F2} | Max=${Max:F2}",
                            protectedProfit, _currentStopLoss, profitLoss, _maxProfitReached);
                    }
                }
            }
        }
        else if (profitLoss >= tier1Threshold && !_tier1Activated)
        {
            protectedProfit = tier1ProtectedProfit;
            _tier1Activated = true;

            if (isLong)
            {
                newStopLevel = entryPrice + (protectedProfit / (position.Size * 18.5m));
            }
            else
            {
                newStopLevel = entryPrice - (protectedProfit / (position.Size * 18.5m));
            }

            _currentStopLoss = newStopLevel;
            _logger.LogInformation("🟢 TIER 1 ACTIVATED: Lock ${Locked:F2} @ ${SL:F4} | P/L=${PL:F2}",
                protectedProfit, _currentStopLoss, profitLoss);
        }
    }

    private SignalResult? CheckDynamicStopLoss(BacktestPosition position, decimal currentPrice, decimal profitLoss)
    {
        if (_currentStopLoss == 0) return null;

        bool isLong = position.Direction == "BUY";

        if ((isLong && currentPrice <= _currentStopLoss) ||
            (!isLong && currentPrice >= _currentStopLoss))
        {
            return new SignalResult
            {
                SignalType = "EXIT",
                Reason = "dynamic_stop"
            };
        }

        return null;
    }

    private decimal CalculateProfitLoss(BacktestPosition position, decimal currentPrice)
    {
        bool isLong = position.Direction == "BUY";
        decimal priceDiff = isLong ?
            currentPrice - position.EntryPrice :
            position.EntryPrice - currentPrice;

        return priceDiff * position.Size * 18.5m;
    }

    private void ResetPositionState()
    {
        _currentStopLoss = 0m;
        _tier1Activated = false;
        _maxProfitReached = 0m;
        _lastReversalCheckHour = DateTime.MinValue;
        _currentPositionDirection = null;
    }
}
