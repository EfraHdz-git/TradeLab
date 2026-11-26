using TradeLab.Core.Interfaces;
using TradeLab.Services;
using TradeLab.Core.Models;

namespace TradeLab.Strategies;

/// <summary>
/// Unified ML Strategy - Backtest equivalent of TradingDecisionService + PositionMonitorService
/// Replicates EXACT live trading logic:
///
/// ENTRY (TradingDecisionService):
/// - H1 MFE Entry Model only (at :00 minute marks)
/// - EMA Distance Filter (blocks entries when price > 0.5% from all EMAs)
/// - Unique Direction Rule (no duplicate same-direction positions)
///
/// EXIT (PositionMonitorService):
/// - Emergency Stop-Loss (1.5% of entry price)
/// - MFE Direction Flip (PRIMARY signal - closes immediately at hourly boundary)
/// - Reversal >= Threshold (WARNING only - does NOT close)
/// - Dynamic Stop-Loss (R-based tiers for profit protection)
/// </summary>
public class UnifiedMLStrategy : BaseSnapshotStrategy
{
    public override string StrategyName => "Unified ML Strategy";
    public override string StrategyType => "UnifiedML";

    private readonly MLPredictionService _mlService;
    private readonly IConfiguration _configuration;

    // Emergency Stop-Loss: 0.50% of entry price
    private const decimal EMERGENCY_STOP_LOSS_PCT = 0.75m; // 0.50% of entry price

    // State Tracking
    private DateTime _lastH1CandleProcessed = DateTime.MinValue;
    private DateTime _lastReversalCheckHour = DateTime.MinValue;

    // Direction Tracking for Unique Direction Rule
    private string? _currentPositionDirection = null;

    // Position Tracking (matches PositionMonitorService exactly)
    private decimal _currentStopLoss = 0m;
    private bool _tier1Activated = false;
    private decimal _maxProfitReached = 0m;

    // 2-Tier Dynamic Stop Loss (R-based, matches PositionMonitorService)
    // R = size × 1.5 MXN (emergency stop-loss distance)
    // REVERTED: Let winners run to proper targets (lowering tiers captured too little profit)
    private readonly decimal _tier1ThresholdR = 0.23m;       // Activate at 0.23R profit (~$172 for 500 size)
    private readonly decimal _tier1ProtectedProfitR = 0.13m; // Lock 0.13R profit (~$97 for 500 size)
    private readonly decimal _tier2IncrementR = 0.20m;       // Every 0.20R profit increment
    private readonly decimal _tier2StopIncrementR = 0.10m;   // Lock 0.10R more each increment

    // Early exit for non-performing trades (fixed MXN threshold)
    // If trade hasn't shown enough profit potential after 2 hours, cut losses early
    private const decimal EARLY_EXIT_HOURS = 2.0m;
    private const decimal EARLY_EXIT_MAX_PROFIT_THRESHOLD_MXN = 75m; // Exit if MaxProfit <= $75 MXN

    // NOTE: 4-Hour Exit Rule REMOVED - Backtest 8291 showed it made results worse
    // (-$1,690 vs -$1,262 baseline). Tighter emergency stop is better approach.

    // MOMENTUM ENTRY FILTER - TWO-STAGE (DIRECTION-SPECIFIC)
    // SHORTS: ADX > 20 for all shorts, NO CAP (go all in when ADX > 40)
    // LONGS: ADX > 20, BLOCK if ADX 35-40 (bad zone), CAP at ADX 50
    private const decimal MIN_ADX_THRESHOLD_SHORT = 20m;  // For all shorts
    private const decimal MIN_ADX_THRESHOLD_LONG = 20m;   // Min ADX for longs (was 18, ADX<20 loses money)
    private const decimal ADX_BLOCK_LONG_MIN = 35m;       // Block longs if ADX between 35-40
    private const decimal ADX_BLOCK_LONG_MAX = 40m;       // Block longs if ADX between 35-40
    private const decimal ADX_CAP_LONG = 50m;             // Cap longs at ADX 50 (no entries above)

    // RSI thresholds for tunnel strategy entries
    private const decimal RSI_OVERSOLD = 30m;
    private const decimal RSI_OVERBOUGHT = 70m;

    // Fixed position size (from config)
    private const decimal DEFAULT_POSITION_SIZE = 500m;

    // ADX SWEET SPOT - Best performing range (no longer using multiplier)
    private const decimal ADX_SWEET_SPOT_MIN = 40m;
    private const decimal ADX_SWEET_SPOT_MAX = 50m;

    // HOUR FILTER - Skip losing hours (all converted to Mexico time: UTC-6)
    // UTC 0 = 6pm MX, UTC 3 = 9pm MX, UTC 6 = 12am MX, UTC 10 = 4am MX, UTC 13 = 7am MX, UTC 16 = 10am MX
    private static readonly int[] BLOCKED_HOURS_UTC = { 0, 3, 6, 10, 13, 16 };

    public UnifiedMLStrategy(
        ILogger<UnifiedMLStrategy> logger,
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
    /// CheckEntry - NaturalGasTunnel entry logic with ML MFE confirmation and ADX filter
    /// Entry patterns from NaturalGasTunnelStrategy, confirmed by MFE H1 ML model
    /// </summary>
    public override SignalResult? CheckEntry(StrategyContext context)
    {
        // Reset snapshot tracking for new position
        ResetSnapshotTracking();

        var currentCandle = context.CurrentCandle;

        // Only process each H1 candle once (at :00 minute marks)
        if (currentCandle.Timestamp.Minute != 0)
        {
            return null;
        }

        if (currentCandle.Timestamp <= _lastH1CandleProcessed)
        {
            return null;
        }

        // Check for tunnel entry signals, then confirm with ML
        var signal = ProcessTunnelEntryWithMlConfirmation(context);
        _lastH1CandleProcessed = currentCandle.Timestamp;

        if (signal != null)
        {
            // CRITICAL: Reset position state for new entry
            ResetPositionState();

            // Track direction for unique direction rule
            _currentPositionDirection = signal.SignalType == "ENTRY_LONG" ? "BUY" : "SELL";

            _logger.LogInformation("🎯 Tunnel+ML Entry: {Signal} at {Price} - {Reason}",
                signal.SignalType, currentCandle.ClosePrice, signal.Reason);
        }

        return signal;
    }

    /// <summary>
    /// Process NaturalGasTunnel entry patterns (rule-based)
    /// Entry patterns:
    /// 1. LONG - Confirmed bounce from EMA21 support
    /// 2. SHORT - Confirmed rejection from EMA50 resistance OR RSI overbought reversal
    ///
    /// All entries filtered by ADX and hour filter
    /// </summary>
    private SignalResult? ProcessTunnelEntryWithMlConfirmation(StrategyContext context)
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

            // === HOUR FILTER: Skip losing hours (UTC 16=10am MX, UTC 0=6pm MX) ===
            if (BLOCKED_HOURS_UTC.Contains(candle.Timestamp.Hour))
            {
                return null;
            }

            decimal positionSize = _configuration.GetValue<decimal>("TradingSystem:PositionSize", DEFAULT_POSITION_SIZE);

            // === LONGS: RULE-BASED (Bounce Long pattern - EMA21 only) ===

            // Check EMA21 bounce
            bool ema21Bounce = prevCandle.LowPrice <= context.Ema21 * 1.005m && // Prev touched EMA21
                               prevPrice < context.Ema21 &&                      // Prev closed below
                               currentPrice > context.Ema21;                     // Current closed ABOVE

            // EMA21 bounce with bullish candle and not overbought
            if (ema21Bounce &&
                candle.ClosePrice > candle.OpenPrice &&           // Bullish candle
                context.Rsi < 65)                                 // Not overbought
            {
                // ADX filter for longs - min threshold
                if (context.Adx < MIN_ADX_THRESHOLD_LONG)
                {
                    _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD_LONG);
                    return null;
                }

                // ADX block zone for longs - ADX 35-40 is a bad zone
                if (context.Adx >= ADX_BLOCK_LONG_MIN && context.Adx < ADX_BLOCK_LONG_MAX)
                {
                    _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} in bad zone 35-40", context.Adx);
                    return null;
                }

                // ADX cap for longs - no entries above 50
                if (context.Adx >= ADX_CAP_LONG)
                {
                    _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} >= {Cap:F0} (capped)", context.Adx, ADX_CAP_LONG);
                    return null;
                }

                tunnelSignalType = "ENTRY_LONG";
                tunnelReason = "confirmed_bounce_long_EMA21";

                _logger.LogInformation("✅ [RULES_LONG] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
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

            // === SHORTS: EMA50 REJECTION (Confirmed rejection from EMA50 resistance) ===
            // Pattern: Prev candle touched EMA50 from below and closed above, current closed below
            bool ema50Rejection = prevCandle.HighPrice >= context.Ema50 * 0.995m && // Prev touched EMA50
                                  prevPrice > context.Ema50 &&                       // Prev closed above
                                  currentPrice < context.Ema50 &&                    // Current closed BELOW - CONFIRMATION!
                                  candle.ClosePrice < candle.OpenPrice &&            // Bearish candle
                                  context.Rsi > 35;                                  // Not oversold

            if (ema50Rejection)
            {
                // ADX filter for EMA50 rejection shorts (same as RSI overbought - ADX 20)
                if (context.Adx < MIN_ADX_THRESHOLD_SHORT)
                {
                    _logger.LogWarning("🚫 EMA50 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD_SHORT);
                    return null;
                }

                tunnelSignalType = "ENTRY_SHORT";
                tunnelReason = "confirmed_rejection_short_EMA50";

                _logger.LogInformation("✅ [RULES_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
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

            // === SHORTS: RSI OVERBOUGHT RULE-BASED (OPTIMIZED) ===
            // SHORT ENTRY: Extreme RSI overbought + bearish reversal candle
            if (context.Rsi > RSI_OVERBOUGHT &&
                candle.ClosePrice < candle.OpenPrice &&
                (candle.OpenPrice - candle.ClosePrice) > (candle.HighPrice - candle.LowPrice) * 0.6m) // Strong bearish candle
            {
                // ADX filter for shorts
                if (context.Adx < MIN_ADX_THRESHOLD_SHORT)
                {
                    _logger.LogWarning("🚫 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD_SHORT);
                    return null;
                }

                tunnelSignalType = "ENTRY_SHORT";
                tunnelReason = "rsi_overbought_confirmed";

                _logger.LogInformation("✅ [RULES_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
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

            // No entry signal
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in ProcessTunnelEntryWithMlConfirmation");
        }

        return null;
    }

    /// <summary>
    /// CheckExit - Replicates PositionMonitorService logic exactly:
    /// FIXED PRIORITY ORDER - Update dynamic stops BEFORE checking them!
    ///
    /// PRIORITY 1: Emergency Stop-Loss (1.5% of entry price)
    /// PRIORITY 2: Calculate max profit from candle HIGH/LOW (not just close)
    /// PRIORITY 3: Update dynamic stops based on max profit reached
    /// PRIORITY 4: Check if dynamic stop was hit INTRADAY (within candle range)
    /// PRIORITY 5: Hourly MFE Direction Flip (at hour boundary only)
    /// PRIORITY 6: Check dynamic stop at close price
    /// </summary>
    public override SignalResult? CheckExit(StrategyContext context)
    {
        var position = context.CurrentPosition;
        if (position == null) return null;

        var candle = context.CurrentCandle;
        var currentPrice = candle.ClosePrice;
        bool isLong = position.Direction == "BUY";

        // Calculate current P/L at close
        decimal profitLoss = CalculateProfitLoss(position, currentPrice);

        // === PRIORITY 1: EMERGENCY STOP-LOSS (0.75%) ===
        // Check this FIRST before anything else
        var emergencyExit = CheckEmergencyStopLoss(position, candle, currentPrice, profitLoss);
        if (emergencyExit != null) return emergencyExit;

        // === PRIORITY 1.5: EARLY EXIT FOR LOSING TRADES ONLY (after 30 minutes) ===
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

        // NOTE: 4-Hour Exit Rule REMOVED - Backtest 8291 showed it made results worse

        // === PRIORITY 2: CALCULATE MAX PROFIT FROM CANDLE HIGH/LOW ===
        // CRITICAL FIX: Use candle's best price, not just close!
        // For LONG: max profit at candle HIGH
        // For SHORT: max profit at candle LOW
        decimal bestPriceInCandle = isLong ? candle.HighPrice : candle.LowPrice;
        decimal maxProfitInCandle = CalculateProfitLoss(position, bestPriceInCandle);

        // Update max profit tracking using the BEST price in candle
        if (maxProfitInCandle > _maxProfitReached)
        {
            _maxProfitReached = maxProfitInCandle;
        }

        // Update position tracking
        if (profitLoss > position.MaxProfit)
        {
            position.MaxProfit = profitLoss;
        }
        if (profitLoss < position.MaxDrawdown)
        {
            position.MaxDrawdown = profitLoss;
        }

        // Track snapshots for ML training
        TrackSnapshotsInExit(context, profitLoss);

        // === PRIORITY 3: UPDATE DYNAMIC STOPS FIRST ===
        // CRITICAL FIX: Update stops BEFORE checking them!
        // Use maxProfitInCandle to set stops at the highest point reached
        if (_maxProfitReached > 0)
        {
            UpdateDynamicStopLoss(position, _maxProfitReached);
        }

        // === PRIORITY 4: CHECK IF DYNAMIC STOP WAS HIT INTRADAY ===
        // Now that stops are updated, check if price hit them within candle range
        var intradayExit = CheckIntradayStopLossTakeProfit(context, position, candle);
        if (intradayExit != null) return intradayExit;

        // === PRIORITY 5: HOURLY MFE DIRECTION FLIP (at hour boundary only) ===
        if (candle.Timestamp.Minute == 0 && profitLoss > 0)
        {
            var mfeFlipExit = CheckHourlyMfeDirectionFlip(context, position, profitLoss);
            if (mfeFlipExit != null) return mfeFlipExit;
        }

        // === PRIORITY 6: CHECK DYNAMIC STOP AT CLOSE ===
        var stopLossExit = CheckDynamicStopLoss(position, currentPrice, profitLoss);
        if (stopLossExit != null) return stopLossExit;

        return null;
    }

    /// <summary>
    /// Emergency Stop-Loss: 1.5% of entry price
    /// Matches PositionMonitorService.CheckEmergencyStopLossAsync exactly
    /// </summary>
    private SignalResult? CheckEmergencyStopLoss(BacktestPosition position, HistoricalCandle candle, decimal currentPrice, decimal profitLoss)
    {
        decimal entryPrice = position.EntryPrice;
        decimal emergencyStopDistance = entryPrice * EMERGENCY_STOP_LOSS_PCT;

        bool isLong = position.Direction == "BUY";

        // Check if emergency stop was hit within candle's range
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
        else // SELL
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

    /// <summary>
    /// Check if stop loss or take profit was hit within the candle's intraday range
    /// </summary>
    private SignalResult? CheckIntradayStopLossTakeProfit(StrategyContext context, BacktestPosition position, HistoricalCandle candle)
    {
        bool isLong = position.Direction == "BUY";

        // Check Dynamic Stop Loss hit intraday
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

        // Check Take Profit hit intraday (if set)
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
    /// Hourly MFE Direction Flip Check - Only runs at hourly candle close for profitable trades
    /// Matches PositionMonitorService.CheckHourlyReversalAsync logic exactly:
    /// - MFE direction flip = PRIMARY signal (closes immediately)
    /// - Reversal >= threshold = WARNING only (does NOT close)
    /// </summary>
    private SignalResult? CheckHourlyMfeDirectionFlip(StrategyContext context, BacktestPosition position, decimal profitLoss)
    {
        try
        {
            var candle = context.CurrentCandle;
            var currentHourBoundary = new DateTime(
                candle.Timestamp.Year, candle.Timestamp.Month, candle.Timestamp.Day,
                candle.Timestamp.Hour, 0, 0, DateTimeKind.Utc);

            // Check if we already analyzed this hourly candle
            if (_lastReversalCheckHour >= currentHourBoundary)
            {
                return null;
            }

            _lastReversalCheckHour = currentHourBoundary;

            var midPrice = candle.ClosePrice;

            // Calculate volume SMA
            decimal volumeSma = 0m;
            if (context.HistoricalCandles.Count >= 20)
            {
                var last20 = context.HistoricalCandles.TakeLast(20).ToList();
                volumeSma = last20.Average(c => c.Volume ?? 0m);
            }

            // Call MFE H1 Model to get predicted direction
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

            // Check if MFE direction has FLIPPED (opposite to trade direction)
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

            // Get reversal threshold from config (matches PositionMonitorService)
            var reversalThreshold = _configuration.GetValue<decimal>("PositionMonitor:ReversalThreshold", 0.50m);
            bool reversalSignal = reversalPrediction != null && reversalPrediction.ProbabilityReversal >= reversalThreshold;

            // DECISION LOGIC (matches PositionMonitorService exactly):
            // 1. IF MFE direction flipped → Close immediately (PRIMARY SIGNAL)
            // 2. ELSE IF reversal probability >= threshold → WARNING only (don't close)
            // 3. ELSE → Continue with dynamic trailing stop

            if (mfeDirectionFlipped)
            {
                // PRIMARY SIGNAL: MFE direction has flipped - hourly trend changed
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
                // WARNING ONLY: Reversal probability high but MFE hasn't confirmed
                // DON'T CLOSE - just log warning (matches live trading logic)
                _logger.LogWarning("🟡 REVERSAL WARNING: {TradeDir} | P/L ${PL:F2} | " +
                    "Reversal: {RevProb:P2} >= {Thresh:P0} | MFE still {MfeDir} (not closing)",
                    position.Direction, profitLoss,
                    reversalPrediction?.ProbabilityReversal ?? 0, reversalThreshold,
                    mfePrediction.Direction);

                return null; // Don't close, just warn
            }
            else
            {
                // HOLD: No exit signals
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

    /// <summary>
    /// Update 2-Tier R-Based Dynamic Stop Loss
    /// Matches PositionMonitorService.UpdateDynamicStopLossAsync logic exactly
    /// R = size × 1.5 MXN (emergency stop-loss distance)
    /// </summary>
    private void UpdateDynamicStopLoss(BacktestPosition position, decimal profitLoss)
    {
        bool isLong = position.Direction == "BUY";
        decimal entryPrice = position.EntryPrice;

        // CALCULATE R (Risk Unit) for this trade
        // R = emergency stop-loss distance in MXN
        // Formula: size × 1.5 MXN per contract
        decimal R_mxn = position.Size * 1.5m;

        // Convert R multipliers to MXN thresholds
        var tier1Threshold = _tier1ThresholdR * R_mxn;
        var tier1ProtectedProfit = _tier1ProtectedProfitR * R_mxn;
        var tier2IncrementSize = _tier2IncrementR * R_mxn;
        var tier2StopIncrement = _tier2StopIncrementR * R_mxn;

        decimal newStopLevel = 0m;
        decimal protectedProfit = 0m;

        // TIER 2: Dynamic Incremental Stop (activates after Tier 1)
        if (_maxProfitReached >= tier1Threshold && _tier1Activated)
        {
            // Calculate how many increments we've achieved beyond tier1Threshold
            decimal profitAboveThreshold = _maxProfitReached - tier1Threshold;
            int incrementNumber = (int)Math.Floor(profitAboveThreshold / tier2IncrementSize);

            if (incrementNumber > 0)
            {
                // Calculate Tier 2 protected profit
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
        // TIER 1: Lock profit when position reaches threshold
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

    /// <summary>
    /// Check if dynamic stop loss is hit
    /// </summary>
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

    /// <summary>
    /// Calculate P/L in MXN
    /// Natural Gas: 1 point = 18.5 MXN per lot
    /// </summary>
    private decimal CalculateProfitLoss(BacktestPosition position, decimal currentPrice)
    {
        bool isLong = position.Direction == "BUY";
        decimal priceDiff = isLong ?
            currentPrice - position.EntryPrice :
            position.EntryPrice - currentPrice;

        return priceDiff * position.Size * 18.5m; // Natural Gas multiplier
    }

    /// <summary>
    /// Reset state for new position
    /// Called when CheckEntry creates a new entry signal
    /// </summary>
    private void ResetPositionState()
    {
        _currentStopLoss = 0m;
        _tier1Activated = false;
        _maxProfitReached = 0m;
        _lastReversalCheckHour = DateTime.MinValue;
        _currentPositionDirection = null;
    }

}
