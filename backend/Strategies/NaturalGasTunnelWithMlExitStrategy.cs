using TradeLab.Core.Interfaces;
using TradeLab.Services;

namespace TradeLab.Strategies;

public class NaturalGasTunnelWithMlExitStrategy : IStrategy
{
    public string StrategyName => "Natural Gas Tunnel Strategy with ML Exit";
    public string StrategyType => "NaturalGasTunnelWithMlExit";

    private readonly ILogger<NaturalGasTunnelWithMlExitStrategy> _logger;
    private readonly IIndicatorService _indicatorService;
    private readonly MLPredictionService _mlService;
    private readonly bool _useMlExitPrediction;
    private readonly bool _useProfitReversalPrediction;

    // OPTIMIZED PARAMETERS V5 - Monitor handles loss exits, strategy handles profit taking
    private readonly decimal _quickProfitTarget = 0.20m; // Take profit at $0.20 (before typical reversal)
    private readonly decimal _breakevenStop = 0.05m; // Lock in $0.05 profit after breakeven triggered
    private readonly decimal _trailingStopPercent = 0.015m; // 1.5% trailing after breakeven

    // TIERED PROFIT PROTECTION - Lock in percentages of peak profit at different levels
    private readonly decimal _tier1Profit = 0.50m;  // At $0.50 profit, lock in 40% ($0.20 minimum)
    private readonly decimal _tier2Profit = 1.00m;  // At $1.00 profit, lock in 50% ($0.50 minimum)
    private readonly decimal _tier3Profit = 2.00m;  // At $2.00 profit, lock in 60% ($1.20 minimum)

    // Entry filters - REQUIRE CONFIRMATION
    private readonly decimal _rsiOversold = 30m;
    private readonly decimal _rsiOverbought = 70m;

    // ML exit thresholds
    private readonly decimal _mlHoldConfidenceThreshold = 0.70m; // 70% confidence to override stop loss
    private readonly decimal _mlExitConfidenceThreshold = 0.60m; // 60% confidence to force exit

    public NaturalGasTunnelWithMlExitStrategy(
        ILogger<NaturalGasTunnelWithMlExitStrategy> logger,
        IIndicatorService indicatorService,
        MLPredictionService mlService,
        bool useMlExitPrediction = true,
        bool useProfitReversalPrediction = false)
    {
        _logger = logger;
        _indicatorService = indicatorService;
        _mlService = mlService;
        _useMlExitPrediction = useMlExitPrediction;
        _useProfitReversalPrediction = useProfitReversalPrediction;
    }

    public SignalResult? CheckEntry(StrategyContext context)
    {
        if (context.PreviousCandle == null)
            return null;

        var currentPrice = context.CurrentCandle.ClosePrice;
        var prevPrice = context.PreviousCandle.ClosePrice;

        // LONG ENTRY: Confirmed bounce from 21 EMA support
        // REQUIRES: Previous candle tested 21 EMA AND current candle closed ABOVE it
        if (context.PreviousCandle.LowPrice <= context.Ema21 * 1.005m && // Prev touched 21 EMA
            prevPrice < context.Ema21 && // Prev closed below
            currentPrice > context.Ema21 && // Current closed ABOVE - CONFIRMATION!
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice && // Bullish candle
            context.Rsi < 65) // Not overbought
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "confirmed_bounce_long",
                StopLoss = null, // NO FIXED STOP
                TakeProfit = currentPrice + _quickProfitTarget
            };
        }

        // SHORT ENTRY: Confirmed rejection from 21 EMA resistance
        // REQUIRES: Previous candle tested 21 EMA AND current candle closed BELOW it
        if (context.PreviousCandle.HighPrice >= context.Ema21 * 0.995m && // Prev touched 21 EMA
            prevPrice > context.Ema21 && // Prev closed above
            currentPrice < context.Ema21 && // Current closed BELOW - CONFIRMATION!
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice && // Bearish candle
            context.Rsi > 35) // Not oversold
        {
            return new SignalResult
            {
                SignalType = "ENTRY_SHORT",
                Reason = "confirmed_rejection_short",
                StopLoss = null, // NO FIXED STOP
                TakeProfit = currentPrice - _quickProfitTarget
            };
        }

        // LONG ENTRY: Extreme RSI oversold + bullish reversal candle
        if (context.Rsi < _rsiOversold &&
            context.CurrentCandle.ClosePrice > context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.ClosePrice - context.CurrentCandle.OpenPrice) > (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m) // Strong bullish candle
        {
            return new SignalResult
            {
                SignalType = "ENTRY_LONG",
                Reason = "rsi_oversold_confirmed",
                StopLoss = null,
                TakeProfit = currentPrice + _quickProfitTarget
            };
        }

        // SHORT ENTRY: Extreme RSI overbought + bearish reversal candle
        if (context.Rsi > _rsiOverbought &&
            context.CurrentCandle.ClosePrice < context.CurrentCandle.OpenPrice &&
            (context.CurrentCandle.OpenPrice - context.CurrentCandle.ClosePrice) > (context.CurrentCandle.HighPrice - context.CurrentCandle.LowPrice) * 0.6m) // Strong bearish candle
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

        if (position.Direction == "BUY")
        {
            // P/L calculation - Capital.com NATURALGAS multiplier is 18.5 (calculated from actual trades)
            currentProfitLoss = (currentPrice - position.EntryPrice) * position.Size * 18.5m;

            // Calculate thresholds based on position size
            decimal quickProfitThreshold = _quickProfitTarget * position.Size * 18.5m;

            // 1. TIERED PROFIT PROTECTION - Lock in percentages of peak profit
            // TIER 3: If peak reached $2.00+, never let it fall below 60% ($1.20)
            if (position.MaxProfit >= _tier3Profit * position.Size * 18.5m)
            {
                var tier3Floor = _tier3Profit * 0.60m * position.Size * 18.5m;
                if (currentProfitLoss < tier3Floor)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "tier3_profit_protection"
                    };
                }
            }
            // TIER 2: If peak reached $1.00+, never let it fall below 50% ($0.50)
            else if (position.MaxProfit >= _tier2Profit * position.Size * 18.5m)
            {
                var tier2Floor = _tier2Profit * 0.50m * position.Size * 18.5m;
                if (currentProfitLoss < tier2Floor)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "tier2_profit_protection"
                    };
                }
            }
            // TIER 1: If peak reached $0.50+, never let it fall below 40% ($0.20)
            else if (position.MaxProfit >= _tier1Profit * position.Size * 18.5m)
            {
                var tier1Floor = _tier1Profit * 0.40m * position.Size * 18.5m;
                if (currentProfitLoss < tier1Floor)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "tier1_profit_protection"
                    };
                }
            }

            // 2. PROFIT REVERSAL ML - Check for profitable trades (used in backtests, PositionMonitor handles live trading)
            // This prevents green-to-red reversals by predicting if trade will continue or reverse
            if (currentProfitLoss > 0 && _useProfitReversalPrediction && position.PeakPrice.HasValue)
            {
                var profitReversalPrediction = CheckProfitReversalPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();

                if (profitReversalPrediction != null)
                {
                    // ML ensemble voting: Trust the decision directly (no thresholds)
                    if (!profitReversalPrediction.ShouldHold)
                    {
                        // ML predicts EXIT - trade will reverse to loss
                        _logger.LogWarning("⚠️ ML PROFIT REVERSAL - EXIT NOW: Trade at P/L ${PL} - ML ensemble predicts reversal to loss (Votes for HOLD: {Votes}/3)",
                            currentProfitLoss, profitReversalPrediction.Success ? "?" : "?");
                        return new SignalResult
                        {
                            SignalType = "EXIT",
                            Reason = "ml_profit_reversal_exit"
                        };
                    }
                    else
                    {
                        // ML predicts HOLD - trade will continue to profit
                        // Log when overriding quick profit
                        if (currentProfitLoss >= quickProfitThreshold)
                        {
                            _logger.LogInformation("🚀 ML PROFIT REVERSAL - LET IT RUN: Trade at P/L ${PL} reached quick profit, but ML ensemble predicts HOLD (Confidence: {Conf}%) - letting trade run",
                                currentProfitLoss, profitReversalPrediction.Confidence * 100);
                        }
                        // Don't exit - let trade continue (skip quick profit check below)
                    }
                }
            }

            // 3. QUICK PROFIT - Take profit and run! (Only if ML didn't already decide)
            if (currentProfitLoss >= quickProfitThreshold)
            {
                // Check if ML profit reversal already decided to HOLD
                if (_useProfitReversalPrediction && position.PeakPrice.HasValue)
                {
                    var profitReversalPrediction = CheckProfitReversalPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();
                    if (profitReversalPrediction != null && profitReversalPrediction.ShouldHold)
                    {
                        // ML says HOLD - don't exit
                        return null;
                    }
                }

                // Either ML not enabled, ML said EXIT, or ML unavailable - take quick profit
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "quick_profit"
                };
            }

            // 3. TRUE BREAKEVEN PROTECTION - Once profit triggered, NEVER exit at a loss
            if (position.BreakevenActivated && currentProfitLoss < _breakevenStop)
            {
                // Check if we're in loss territory - this is where ML exit prediction helps
                if (currentProfitLoss < 0 && _useMlExitPrediction)
                {
                    // Call ML exit prediction synchronously (backtest context)
                    var mlPrediction = CheckMlExitPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();

                    if (mlPrediction != null)
                    {
                        // ML Override: If ML strongly predicts recovery (>70% confidence to HOLD), don't exit
                        if (mlPrediction.ShouldHold && mlPrediction.Confidence >= _mlHoldConfidenceThreshold)
                        {
                            _logger.LogInformation("ML OVERRIDE - HOLDING: Trade at P/L ${PL} - ML predicts recovery with {Conf}% confidence",
                                currentProfitLoss, mlPrediction.Confidence * 100);
                            // Don't exit - ML strongly predicts recovery
                            return null;
                        }

                        // ML suggests EXIT: Exit if confidence is high enough
                        if (!mlPrediction.ShouldHold && mlPrediction.Confidence >= (1 - _mlExitConfidenceThreshold))
                        {
                            _logger.LogInformation("ML EXIT: Trade at P/L ${PL} - ML predicts continued loss with {Conf}% confidence",
                                currentProfitLoss, mlPrediction.Confidence * 100);
                            return new SignalResult
                            {
                                SignalType = "EXIT",
                                Reason = "ml_exit_recommended"
                            };
                        }
                    }
                }

                // CRITICAL FIX: Only exit if we can still lock in profit or true breakeven (>= $0.00)
                // This prevents green-to-red reversals!
                if (currentProfitLoss >= 0m)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "breakeven_stop"
                    };
                }
                // If P/L is negative, let Monitor service handle with ML + technical analysis
            }

            if (position.BreakevenActivated && currentProfitLoss >= _breakevenStop)
            {
                // After breakeven floor is safe, check other trailing exits (only if above $0.05)
                // EMA cross exit - only if we're still above breakeven
                if (currentPrice < context.Ema21 && currentProfitLoss >= _breakevenStop)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "ema21_cross_down"
                    };
                }

                // Tight trailing stop - only if we're still above breakeven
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

            // 3. ML-BASED LOSS EXIT - Check if we should exit based on ML prediction
            if (currentProfitLoss < -0.10m && _useMlExitPrediction)
            {
                var mlPrediction = CheckMlExitPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();

                if (mlPrediction != null && !mlPrediction.ShouldHold)
                {
                    // ML predicts EXIT - check confidence threshold
                    var exitConfidence = 1 - mlPrediction.Confidence;
                    if (exitConfidence >= _mlExitConfidenceThreshold)
                    {
                        _logger.LogInformation("ML LOSS EXIT: Trade at P/L ${PL} - ML predicts continued loss with {Conf}% confidence",
                            currentProfitLoss, exitConfidence * 100);
                        return new SignalResult
                        {
                            SignalType = "EXIT",
                            Reason = "ml_exit_loss_prediction"
                        };
                    }
                }
            }
        }
        else // SELL
        {
            // P/L calculation - Capital.com NATURALGAS multiplier is 18.5 (calculated from actual trades)
            currentProfitLoss = (position.EntryPrice - currentPrice) * position.Size * 18.5m;

            // Calculate thresholds based on position size
            decimal quickProfitThreshold = _quickProfitTarget * position.Size * 18.5m;

            // 1. TIERED PROFIT PROTECTION - Lock in percentages of peak profit
            // TIER 3: If peak reached $2.00+, never let it fall below 60% ($1.20)
            if (position.MaxProfit >= _tier3Profit * position.Size * 18.5m)
            {
                var tier3Floor = _tier3Profit * 0.60m * position.Size * 18.5m;
                if (currentProfitLoss < tier3Floor)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "tier3_profit_protection"
                    };
                }
            }
            // TIER 2: If peak reached $1.00+, never let it fall below 50% ($0.50)
            else if (position.MaxProfit >= _tier2Profit * position.Size * 18.5m)
            {
                var tier2Floor = _tier2Profit * 0.50m * position.Size * 18.5m;
                if (currentProfitLoss < tier2Floor)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "tier2_profit_protection"
                    };
                }
            }
            // TIER 1: If peak reached $0.50+, never let it fall below 40% ($0.20)
            else if (position.MaxProfit >= _tier1Profit * position.Size * 18.5m)
            {
                var tier1Floor = _tier1Profit * 0.40m * position.Size * 18.5m;
                if (currentProfitLoss < tier1Floor)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "tier1_profit_protection"
                    };
                }
            }

            // 2. PROFIT REVERSAL ML - Check for profitable trades (used in backtests, PositionMonitor handles live trading)
            // This prevents green-to-red reversals by predicting if trade will continue or reverse
            if (currentProfitLoss > 0 && _useProfitReversalPrediction && position.PeakPrice.HasValue)
            {
                var profitReversalPrediction = CheckProfitReversalPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();

                if (profitReversalPrediction != null)
                {
                    // ML ensemble voting: Trust the decision directly (no thresholds)
                    if (!profitReversalPrediction.ShouldHold)
                    {
                        // ML predicts EXIT - trade will reverse to loss
                        _logger.LogWarning("⚠️ ML PROFIT REVERSAL - EXIT NOW: Trade at P/L ${PL} - ML ensemble predicts reversal to loss (Votes for HOLD: {Votes}/3)",
                            currentProfitLoss, profitReversalPrediction.Success ? "?" : "?");
                        return new SignalResult
                        {
                            SignalType = "EXIT",
                            Reason = "ml_profit_reversal_exit"
                        };
                    }
                    else
                    {
                        // ML predicts HOLD - trade will continue to profit
                        // Log when overriding quick profit
                        if (currentProfitLoss >= quickProfitThreshold)
                        {
                            _logger.LogInformation("🚀 ML PROFIT REVERSAL - LET IT RUN: Trade at P/L ${PL} reached quick profit, but ML ensemble predicts HOLD (Confidence: {Conf}%) - letting trade run",
                                currentProfitLoss, profitReversalPrediction.Confidence * 100);
                        }
                        // Don't exit - let trade continue (skip quick profit check below)
                    }
                }
            }

            // 3. QUICK PROFIT - Take profit and run! (Only if ML didn't already decide)
            if (currentProfitLoss >= quickProfitThreshold)
            {
                // Check if ML profit reversal already decided to HOLD
                if (_useProfitReversalPrediction && position.PeakPrice.HasValue)
                {
                    var profitReversalPrediction = CheckProfitReversalPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();
                    if (profitReversalPrediction != null && profitReversalPrediction.ShouldHold)
                    {
                        // ML says HOLD - don't exit
                        return null;
                    }
                }

                // Either ML not enabled, ML said EXIT, or ML unavailable - take quick profit
                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "quick_profit"
                };
            }

            // 3. TRUE BREAKEVEN PROTECTION - Once profit triggered, NEVER exit at a loss
            if (position.BreakevenActivated && currentProfitLoss < _breakevenStop)
            {
                // Check if we're in loss territory - this is where ML exit prediction helps
                if (currentProfitLoss < 0 && _useMlExitPrediction)
                {
                    // Call ML exit prediction synchronously (backtest context)
                    var mlPrediction = CheckMlExitPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();

                    if (mlPrediction != null)
                    {
                        // ML Override: If ML strongly predicts recovery (>70% confidence to HOLD), don't exit
                        if (mlPrediction.ShouldHold && mlPrediction.Confidence >= _mlHoldConfidenceThreshold)
                        {
                            _logger.LogInformation("ML OVERRIDE - HOLDING: Trade at P/L ${PL} - ML predicts recovery with {Conf}% confidence",
                                currentProfitLoss, mlPrediction.Confidence * 100);
                            // Don't exit - ML strongly predicts recovery
                            return null;
                        }

                        // ML suggests EXIT: Exit if confidence is high enough
                        if (!mlPrediction.ShouldHold && mlPrediction.Confidence >= (1 - _mlExitConfidenceThreshold))
                        {
                            _logger.LogInformation("ML EXIT: Trade at P/L ${PL} - ML predicts continued loss with {Conf}% confidence",
                                currentProfitLoss, mlPrediction.Confidence * 100);
                            return new SignalResult
                            {
                                SignalType = "EXIT",
                                Reason = "ml_exit_recommended"
                            };
                        }
                    }
                }

                // CRITICAL FIX: Only exit if we can still lock in profit or true breakeven (>= $0.00)
                // This prevents green-to-red reversals!
                if (currentProfitLoss >= 0m)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "breakeven_stop"
                    };
                }
                // If P/L is negative, let Monitor service handle with ML + technical analysis
            }

            if (position.BreakevenActivated && currentProfitLoss >= _breakevenStop)
            {
                // After breakeven floor is safe, check other trailing exits (only if above $0.05)
                // EMA cross exit - only if we're still above breakeven
                if (currentPrice > context.Ema21)
                {
                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "ema21_cross_up"
                    };
                }

                // Tight trailing stop - only if we're still above breakeven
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

            // 3. ML-BASED LOSS EXIT - Check if we should exit based on ML prediction
            if (currentProfitLoss < -0.10m && _useMlExitPrediction)
            {
                var mlPrediction = CheckMlExitPredictionAsync(context, currentProfitLoss).GetAwaiter().GetResult();

                if (mlPrediction != null && !mlPrediction.ShouldHold)
                {
                    // ML predicts EXIT - check confidence threshold
                    var exitConfidence = 1 - mlPrediction.Confidence;
                    if (exitConfidence >= _mlExitConfidenceThreshold)
                    {
                        _logger.LogInformation("ML LOSS EXIT: Trade at P/L ${PL} - ML predicts continued loss with {Conf}% confidence",
                            currentProfitLoss, exitConfidence * 100);
                        return new SignalResult
                        {
                            SignalType = "EXIT",
                            Reason = "ml_exit_loss_prediction"
                        };
                    }
                }
            }
        }

        return null;
    }

    private async Task<MLExitPrediction?> CheckMlExitPredictionAsync(StrategyContext context, decimal currentPL)
    {
        try
        {
            if (context.CurrentPosition == null)
                return null;

            var position = context.CurrentPosition;
            var currentCandle = context.CurrentCandle;

            // Calculate loss duration
            var lossDurationHours = (currentCandle.Timestamp - position.EntryTime).TotalHours;

            // Calculate loss velocity (loss per hour)
            var lossVelocity = lossDurationHours > 0 ? Math.Abs(currentPL) / (decimal)lossDurationHours : 0;

            // Get ATR from context (now always available from rich StrategyContext)
            var currentAtr = context.Atr;

            // Prepare exit prediction request with all 44 features
            var exitRequest = new
            {
                // Trade state features
                direction = position.Direction,
                entry_time = position.EntryTime.ToString("o"),
                entry_price = position.EntryPrice,
                exit_price = currentCandle.ClosePrice,
                size = position.Size,
                current_pl_mxn = currentPL,
                max_drawdown = currentPL, // In backtest, current PL is the drawdown
                loss_duration_hours = lossDurationHours,
                loss_velocity = lossVelocity,

                // Entry indicators (from position - stored at entry time)
                entry_ema9 = position.EntryEma9,
                entry_ema21 = position.EntryEma21,
                entry_ema50 = position.EntryEma50,
                entry_rsi = position.EntryRsi,
                entry_atr = position.EntryAtr ?? currentAtr,
                entry_bb_upper = position.EntryBbUpper ?? 0,
                entry_bb_middle = position.EntryBbMiddle ?? 0,
                entry_bb_lower = position.EntryBbLower ?? 0,
                entry_bb_width = position.EntryBbWidth ?? 0,
                entry_macd = position.EntryMacd ?? 0,
                entry_macd_signal = position.EntryMacdSignal ?? 0,
                entry_macd_histogram = position.EntryMacdHistogram ?? 0,
                entry_adx = position.EntryAdx ?? 25,
                entry_volume = position.EntryVolume ?? 0,
                entry_volume_sma = position.EntryVolumeSma ?? 0,
                entry_volume_ratio = position.EntryVolumeRatio ?? 1,

                // Current/Exit indicators (from rich StrategyContext)
                exit_rsi = context.Rsi,
                exit_ema9 = context.Ema9,
                exit_ema21 = context.Ema21,
                exit_ema50 = context.Ema50,
                exit_atr = context.Atr,
                exit_bb_upper = context.BbUpper,
                exit_bb_middle = context.BbMiddle,
                exit_bb_lower = context.BbLower,
                exit_bb_width = context.BbWidth,
                exit_macd = context.Macd,
                exit_macd_signal = context.MacdSignal,
                exit_macd_histogram = context.MacdHistogram,
                exit_adx = context.Adx,
                exit_volume = context.Volume ?? 0,
                exit_volume_sma = context.VolumeSma ?? 0,
                exit_volume_ratio = (context.Volume.HasValue && context.VolumeSma.HasValue && context.VolumeSma.Value > 0)
                    ? context.Volume.Value / context.VolumeSma.Value : 1,

                // Engineered features (changes between entry and exit)
                ema9_change = context.Ema9 - position.EntryEma9,
                ema21_change = context.Ema21 - position.EntryEma21,
                bb_width_change = context.BbWidth - (position.EntryBbWidth ?? 0),
                max_profit_reached = position.MaxProfit,

                // Market context
                market_hour = currentCandle.Timestamp.Hour,
                day_of_week = (int)currentCandle.Timestamp.DayOfWeek,

                // Entry reason (encoded)
                entry_reason = position.EntryReason ?? "unknown"
            };

            // NOTE: Old exit model removed - backtests no longer use ML exit predictions
            // Use rule-based exits instead
            _logger.LogWarning("ML exit prediction not available for backtests - using rule-based exits");
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "⚠️ ML EXIT PREDICTION FAILED - Falling back to rule-based exit logic. ML exit prediction was enabled but is not working! Error: {Message}", ex.Message);
            return null; // Fail gracefully - use rule-based exits
        }
    }

    /// <summary>
    /// Check profit reversal ML prediction for profitable trades
    /// Predicts whether to HOLD (let trade run) or EXIT (take profit now)
    /// Called during backtests when checking exits for profitable trades
    /// </summary>
    private async Task<MLProfitReversalPrediction?> CheckProfitReversalPredictionAsync(StrategyContext context, decimal currentPL)
    {
        try
        {
            if (context.CurrentPosition == null)
                return null;

            var position = context.CurrentPosition;

            // Require peak indicators
            if (!position.PeakPrice.HasValue || !position.PeakEma9.HasValue)
            {
                return null;
            }

            // Prepare profit reversal prediction request with peak indicators
            var profitReversalRequest = new
            {
                // Profit metrics
                max_profit_reached = position.MaxProfit,

                // Peak indicators (captured at moment of peak profit)
                peak_price = position.PeakPrice.Value,
                peak_ema9 = position.PeakEma9.Value,
                peak_ema21 = position.PeakEma21.Value,
                peak_ema50 = position.PeakEma50.Value,
                peak_rsi = position.PeakRsi ?? 50m,
                peak_atr = position.PeakAtr ?? context.Atr,
                peak_bb_upper = position.PeakBbUpper ?? 0,
                peak_bb_middle = position.PeakBbMiddle ?? 0,
                peak_bb_lower = position.PeakBbLower ?? 0,
                peak_bb_width = position.PeakBbWidth ?? 0,
                peak_macd = position.PeakMacd ?? 0,
                peak_macd_signal = position.PeakMacdSignal ?? 0,
                peak_macd_histogram = position.PeakMacdHistogram ?? 0,
                peak_adx = position.PeakAdx ?? 25,

                // Entry context
                entry_price = position.EntryPrice,
                entry_rsi = position.EntryRsi,
                direction = position.Direction,

                // Market context
                timeframe = context.Resolution,
                entry_reason = position.EntryReason ?? "unknown"
            };

            // Map resolution to timeframe
            var timeframe = context.Resolution switch
            {
                "HOUR" => "HOUR",
                "MINUTE_15" => "MINUTE_15",
                _ => "HOUR"
            };

            var prediction = await _mlService.PredictProfitReversalAsync(timeframe, profitReversalRequest);
            return prediction;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "⚠️ ML PROFIT REVERSAL PREDICTION FAILED - Falling back to rule-based profit exits. Error: {Message}", ex.Message);
            return null; // Fail gracefully - use rule-based exits
        }
    }

}
