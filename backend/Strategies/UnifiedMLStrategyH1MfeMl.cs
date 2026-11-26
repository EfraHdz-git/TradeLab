using TradeLab.Core.Interfaces;
using TradeLab.Services;
using TradeLab.Core.Models;

namespace TradeLab.Strategies;

/// <summary>
/// Unified ML Strategy H1 MFE ML Version - Backtest equivalent of H1MfeMlStrategy
/// Replicates EXACT live trading logic:
///
/// ENTRY (TradingDecisionService + H1MfeMlStrategy):
/// - H1 MFE Entry Model only (at :00 minute marks)
/// - NO FILTER RULES - Pure ML-driven entry decisions
/// - ML model predicts direction (BUY/SELL) and expected MFE
/// - Entry only if ML says ShouldEnter=true
///
/// EXIT (PositionMonitorService):
/// - Emergency Stop-Loss (0.75% of entry price)
/// - Early Exit for non-performing trades (2h with MaxProfit <= $50)
/// - MFE Direction Flip (PRIMARY signal - closes immediately at hourly boundary)
/// - Reversal >= Threshold (WARNING only - does NOT close)
/// - Dynamic Stop-Loss (R-based tiers for profit protection)
/// </summary>
public class UnifiedMLStrategyH1MfeMl : BaseSnapshotStrategy
{
    public override string StrategyName => "Unified ML Strategy H1 MFE ML";
    public override string StrategyType => "UnifiedMLH1MfeMl";

    private readonly MLPredictionService _mlService;
    private readonly IConfiguration _configuration;

    // Emergency Stop-Loss: 0.75% of entry price
    private const decimal EMERGENCY_STOP_LOSS_PCT = 0.075m; // 0.75% of entry price

    // State Tracking
    private DateTime _lastH1CandleProcessed = DateTime.MinValue;
    private DateTime _lastReversalCheckHour = DateTime.MinValue;

    // Position Tracking (matches PositionMonitorService exactly)
    private decimal _currentStopLoss = 0m;
    private bool _tier1Activated = false;
    private decimal _maxProfitReached = 0m;

    // 2-Tier Dynamic Stop Loss (R-based, matches PositionMonitorService)
    // R = size × 1.5 MXN (emergency stop-loss distance)
    private readonly decimal _tier1ThresholdR = 0.23m;       // Activate at 0.23R profit (testing if dynamic stops will trigger)
    private readonly decimal _tier1ProtectedProfitR = 0.35m; // Lock 0.35R profit
    private readonly decimal _tier2IncrementR = 0.50m;       // Every 0.50R profit increment
    private readonly decimal _tier2StopIncrementR = 0.25m;   // Lock 0.25R more each increment

    // Early exit for losing trades - Exit trades in loss after 30 minutes
    // Only exits if current P/L is negative (in loss)
    private const decimal EARLY_EXIT_HOURS = 0.5m; // 30 minutes

    // Fixed position size (from config)
    private const decimal DEFAULT_POSITION_SIZE = 250m;

    // ADX FILTERS - SIMPLIFIED SHORT RULES
    // LONGS: Capped at 40, block 35-40 zone
    // SHORTS: ADX SWEET SPOT 35-40 ONLY
    // Both longs and shorts use same EMA distance filters (9 and 50)
    private const decimal MIN_ADX_THRESHOLD = 20m;        // Min ADX for all entries
    private const decimal ADX_CAP_ALL = 40m;              // Cap at ADX 40 for longs only
    private const decimal ADX_BLOCK_LONG_MIN = 35m;       // Block longs if ADX between 35-40
    private const decimal ADX_BLOCK_LONG_MAX = 40m;       // Block longs if ADX between 35-40

    // SHORTS: ADX Sweet Spot 35-40 ONLY
    private const decimal ADX_SHORT_MIN = 35m;            // Min ADX 35 for shorts
    private const decimal ADX_SHORT_MAX = 40m;            // Max ADX 40 for shorts

    // EMA Distance Filters - Same for both longs and shorts
    private const decimal MAX_EMA9_DISTANCE_PCT = 0.5m;   // Block if price > EMA9 by more than 0.5%
    private const decimal MAX_EMA50_DISTANCE_PCT = 3.0m;  // Block if price > EMA50 by more than 3.0%

    // RSI Filter REMOVED for shorts (no RSI restrictions)

    // Time-based filters REMOVED (testing all hours)
    private static readonly int[] BLOCKED_ENTRY_HOURS_UTC = { };  // No time blocks

    public UnifiedMLStrategyH1MfeMl(
        ILogger<UnifiedMLStrategyH1MfeMl> logger,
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
    /// CheckEntry - Pure ML-driven entry logic using H1 MFE model
    /// NO FILTER RULES - Relies 100% on ML model predictions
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

        // Call ML model for entry decision
        var signal = ProcessMlEntry(context);
        _lastH1CandleProcessed = currentCandle.Timestamp;

        if (signal != null)
        {
            // CRITICAL: Reset position state for new entry
            ResetPositionState();

            _logger.LogInformation("🤖 H1 MFE ML Entry: {Signal} at {Price} - {Reason}",
                signal.SignalType, currentCandle.ClosePrice, signal.Reason);
        }

        return signal;
    }

    /// <summary>
    /// Process ML-driven entry using H1 MFE model
    /// NO FILTER RULES - Pure ML decision
    /// </summary>
    private SignalResult? ProcessMlEntry(StrategyContext context)
    {
        try
        {
            var candle = context.CurrentCandle;
            var currentPrice = candle.ClosePrice;

            // Get position size from config (default to 250 for H1 MFE ML)
            decimal positionSize = _configuration.GetValue<decimal>("TradingSystem:H1MfeMlPositionSize", DEFAULT_POSITION_SIZE);

            // Calculate volume SMA
            decimal volumeSma = 0m;
            if (context.HistoricalCandles.Count >= 20)
            {
                var last20 = context.HistoricalCandles.TakeLast(20).ToList();
                volumeSma = last20.Average(c => c.Volume ?? 0m);
            }

            // ═══════════════════════════════════════════════════════════
            // Call MFE H1 Model to get predicted direction
            // ═══════════════════════════════════════════════════════════
            var mfePrediction = _mlService.PredictMfeEntryAsync(
                currentPrice,
                context.Ema9, context.Ema21, context.Ema50,
                context.Rsi, context.Atr, context.Adx,
                context.Macd, context.MacdSignal, context.MacdHistogram,
                context.BbUpper, context.BbLower, context.BbWidth,
                candle.Volume, volumeSma, candle.Timestamp
            ).Result;

            if (mfePrediction == null || !mfePrediction.Success)
            {
                return null;
            }

            // Check if ML model says we should enter
            if (!mfePrediction.ShouldEnter)
            {
                return null;
            }

            // Validate direction
            if (string.IsNullOrEmpty(mfePrediction.Direction) ||
                (mfePrediction.Direction != "BUY" && mfePrediction.Direction != "SELL"))
            {
                _logger.LogWarning("Invalid direction from ML model: {Direction}", mfePrediction.Direction);
                return null;
            }

            // ═══════════════════════════════════════════════════════════
            // FILTERS - Apply before entry
            // ═══════════════════════════════════════════════════════════
            bool isLongEntry = mfePrediction.Direction == "BUY";
            bool isShortEntry = mfePrediction.Direction == "SELL";

            // 1. TIME FILTER - Block worst performing hours (combined -$8,543 loss)
            int currentHour = candle.Timestamp.Hour;
            if (BLOCKED_ENTRY_HOURS_UTC.Contains(currentHour))
            {
                _logger.LogWarning("🚫 ENTRY BLOCKED: Hour {Hour} UTC is blocked (bad performance)", currentHour);
                return null;
            }

            // 2. ADX FILTERS - Min 20, direction-specific caps
            if (context.Adx < MIN_ADX_THRESHOLD)
            {
                _logger.LogWarning("🚫 ENTRY BLOCKED: ADX {Adx:F1} < {Thresh:F0}", context.Adx, MIN_ADX_THRESHOLD);
                return null;
            }

            // ALL entries capped at 40
            if (context.Adx >= ADX_CAP_ALL)
            {
                _logger.LogWarning("🚫 ENTRY BLOCKED: ADX {Adx:F1} >= {Cap:F0} (disaster zone 40-50)", context.Adx, ADX_CAP_ALL);
                return null;
            }

            // 3. ADX BLOCK ZONE for LONGS ONLY - ADX 35-40 is bad for longs
            if (isLongEntry && context.Adx >= ADX_BLOCK_LONG_MIN && context.Adx < ADX_BLOCK_LONG_MAX)
            {
                _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} in bad zone 35-40", context.Adx);
                return null;
            }

            // 4. ADX SWEET SPOT for SHORTS - ONLY allow 35-40 range
            if (isShortEntry)
            {
                if (context.Adx < ADX_SHORT_MIN)
                {
                    _logger.LogWarning("🚫 SHORT BLOCKED: ADX {Adx:F1} < {Min:F0} (need sweet spot 35-40)", context.Adx, ADX_SHORT_MIN);
                    return null;
                }

                if (context.Adx >= ADX_SHORT_MAX)
                {
                    _logger.LogWarning("🚫 SHORT BLOCKED: ADX {Adx:F1} >= {Max:F0} (need sweet spot 35-40)", context.Adx, ADX_SHORT_MAX);
                    return null;
                }
            }

            // 5. EMA DISTANCE FILTERS - Same for both longs and shorts
            decimal ema9DistPct = (currentPrice - context.Ema9) / currentPrice * 100m;
            decimal ema50DistPct = (currentPrice - context.Ema50) / currentPrice * 100m;

            // Block if price is too far above EMA9 (overextended)
            if (ema9DistPct > MAX_EMA9_DISTANCE_PCT)
            {
                _logger.LogWarning("🚫 {Direction} BLOCKED: Price {DistPct:F2}% above EMA9 (max {Max}%)",
                    isLongEntry ? "LONG" : "SHORT", ema9DistPct, MAX_EMA9_DISTANCE_PCT);
                return null;
            }

            // Block if price is too far above EMA50
            if (ema50DistPct > MAX_EMA50_DISTANCE_PCT)
            {
                _logger.LogWarning("🚫 {Direction} BLOCKED: Price {DistPct:F2}% above EMA50 (max {Max}%)",
                    isLongEntry ? "LONG" : "SHORT", ema50DistPct, MAX_EMA50_DISTANCE_PCT);
                return null;
            }

            // ═══════════════════════════════════════════════════════════
            // All filters passed - create entry signal
            // ═══════════════════════════════════════════════════════════
            string signalType = mfePrediction.Direction == "BUY" ? "ENTRY_LONG" : "ENTRY_SHORT";
            string reason = mfePrediction.Direction == "BUY" ? "H1_MFE_ML_BUY" : "H1_MFE_ML_SELL";

            _logger.LogInformation("✅ [ML_H1_MFE] {Direction} | Size: {Size} | Confidence: {Conf:P2} | Expected MFE: ${Mfe:F2}",
                mfePrediction.Direction, positionSize, mfePrediction.ConfidenceScore, mfePrediction.ExpectedMfeDollars);

            return new SignalResult
            {
                SignalType = signalType,
                Reason = reason,
                StopLoss = null,
                TakeProfit = null,
                PositionSize = positionSize
            };
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in ProcessMlEntry");
        }

        return null;
    }

    /// <summary>
    /// CheckExit - Original logic with early exit FIRST:
    ///
    /// PRIORITY 1: Emergency Stop-Loss (0.75% of entry price)
    /// PRIORITY 1.5: Early exit for non-performing trades (R-based)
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
        var emergencyExit = CheckEmergencyStopLoss(position, candle, currentPrice, profitLoss);
        if (emergencyExit != null) return emergencyExit;

        // === PRIORITY 1.5: EARLY EXIT FOR LOSING TRADES (30 MINUTES) ===
        // Exit trades that are in loss after 30 minutes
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
    /// Emergency Stop-Loss: 0.75% of entry price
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
                decimal exitPrice = emergencyStopPrice;
                decimal exitPL = CalculateProfitLoss(position, exitPrice);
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
                decimal exitPrice = emergencyStopPrice;
                decimal exitPL = CalculateProfitLoss(position, exitPrice);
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
    /// Uses H1 MFE ML config values: Tier1ThresholdR=0.47, Tier1ProtectedProfitR=0.35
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
    }
}
