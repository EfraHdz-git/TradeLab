using TradeLab.Core.Models;
using TradeLab.Core.Interfaces;

namespace TradeLab.Strategies
{
    /// <summary>
    /// 8-Ballin LONG ONLY Strategy with Trailing Stop
    ///
    /// Entry Logic:
    /// - RSI between 35-65 (neutral zone)
    /// - LONG ONLY: Price breaks above recent 5-bar high + positive 3-bar momentum
    /// - SHORT trades are DISABLED based on analysis showing they lose money
    ///
    /// Exit Logic:
    /// - Profit target: $2000 for US100, $0.16 for Natural Gas
    /// - Trailing stop: 15% trail activated after $500 profit (protects green-to-red losses)
    /// - Momentum reversal: Only used before trailing stop activates
    ///
    /// Analysis Results:
    /// - SHORT trades removed: +$18,871 improvement (from -$18,716 to +$155)
    /// - Green-to-red problem: 44% of losers gave back avg $285 profit
    /// - Trailing stop targets those 171 trades to protect profits
    /// </summary>
    public class EightBallinLongOnlyStrategy : IStrategy
    {
        private readonly ILogger<EightBallinLongOnlyStrategy> _logger;

        // RSI SETTINGS
        private readonly int _rsiLength = 14;
        private readonly decimal _rsiLowerBand = 35m;
        private readonly decimal _rsiUpperBand = 65m;

        // LOOKBACK AND MOMENTUM SETTINGS
        private readonly int _lookbackPeriod = 5;
        private readonly int _momentumPeriod = 3;

        // EXIT SETTINGS - Epic-specific
        private readonly decimal _profitTarget;
        private readonly decimal _pointValue;
        private readonly string _epic;

        // TRAILING STOP SETTINGS
        private readonly decimal _trailingStopPercent = 0.15m; // 15% trailing stop
        private readonly decimal _trailingStopActivationDollar = 500m; // Activate after $500 profit

        // FIXED STOP LOSS SETTINGS
        private readonly decimal _fixedStopLoss = 300m; // Hard stop at -$300 to cut losers fast

        // BEARISH ENGULFING PATTERN SETTINGS
        private readonly decimal _bearishEngulfingMinSize = 1.2m; // Red candle must be 20% larger than green

        public string StrategyName => "8-Ballin Long Only with Trailing Stop";
        public string StrategyType => "EightBallinLongOnly";

        public EightBallinLongOnlyStrategy(ILogger<EightBallinLongOnlyStrategy> logger, string epic)
        {
            _logger = logger;
            _epic = epic;

            // Configure profit targets based on instrument
            if (epic == "US100")
            {
                _profitTarget = 2000m;    // $2000 profit target for US100
                _pointValue = 10m;         // $10 per point per contract
                _logger.LogInformation("8-Ballin LONG ONLY Strategy initialized for US100: Profit Target = ${Target}", _profitTarget);
            }
            else if (epic == "NATURALGAS")
            {
                _profitTarget = 0.16m;     // $0.16 profit target for Natural Gas
                _pointValue = 10m;         // $10 per point per contract
                _logger.LogInformation("8-Ballin LONG ONLY Strategy initialized for NATURALGAS: Profit Target = ${Target}", _profitTarget);
            }
            else
            {
                // Default fallback
                _profitTarget = 100m;
                _pointValue = 10m;
                _logger.LogWarning("8-Ballin LONG ONLY Strategy initialized for unknown epic {Epic}: Using default profit target ${Target}", epic, _profitTarget);
            }
        }

        public SignalResult? CheckEntry(StrategyContext context)
        {
            // Need at least 200 candles for EMA200 calculation
            if (context.HistoricalCandles == null || context.HistoricalCandles.Count < 200)
            {
                return null;
            }

            var currentCandle = context.CurrentCandle;
            var currentPrice = currentCandle.ClosePrice;

            // ═══════════════════════════════════════════════════════════
            // MARKET REGIME FILTER: **DISABLED FOR TESTING**
            // ═══════════════════════════════════════════════════════════
            // TODO: Fix SMA200 filter - currently blocking all trades
            // decimal sma200 = CalculateSMA(context.HistoricalCandles, 200);
            // if (currentPrice < sma200)
            // {
            //     return null;
            // }

            // CALCULATE RSI
            decimal rsi = CalculateRSI(context.HistoricalCandles, _rsiLength);

            // RSI FILTER: Must be between 35 and 65 (neutral zone)
            if (rsi <= _rsiLowerBand || rsi >= _rsiUpperBand)
            {
                return null; // RSI outside neutral zone
            }

            // CALCULATE RECENT HIGH (5-bar lookback)
            var recentCandles = context.HistoricalCandles.TakeLast(_lookbackPeriod + 1).ToList();
            decimal recentHigh = recentCandles.Take(_lookbackPeriod).Max(c => c.HighPrice);

            // CALCULATE MOMENTUM (3-bar momentum)
            decimal momentum = CalculateMomentum(context.HistoricalCandles, _momentumPeriod);
            bool isUpMomentum = momentum > 0;

            // LONG ENTRY CONDITIONS ONLY
            bool priceAboveRecentHigh = currentPrice > recentHigh;
            bool longEntry = priceAboveRecentHigh && isUpMomentum;

            if (longEntry)
            {
                _logger.LogInformation("8-BALLIN LONG ONLY ENTRY: Price {Price} > Recent High {High}, RSI {RSI}, Momentum {Momentum}",
                    currentPrice, recentHigh, rsi, momentum);

                return new SignalResult
                {
                    SignalType = "ENTRY_LONG",
                    Reason = "breakout_above_recent_high_with_momentum",
                    StopLoss = null, // No stop loss yet (trailing stop ready to implement)
                    TakeProfit = null // Managed dynamically in exit logic
                };
            }

            // SHORT TRADES DISABLED - Analysis shows they lose -$18,747 with 37.62% win rate
            return null;
        }

        public SignalResult? CheckExit(StrategyContext context)
        {
            if (context.CurrentPosition == null)
                return null;

            var position = context.CurrentPosition;
            var currentPrice = context.CurrentCandle.ClosePrice;

            // Only handle LONG positions (no shorts in this strategy)
            if (position.Direction != "BUY")
                return null;

            // CALCULATE PROFIT/LOSS
            decimal priceMovePoints = currentPrice - position.EntryPrice;
            decimal profitDollar = priceMovePoints * position.Size * _pointValue;

            // Get max profit reached (tracked by backtest engine)
            decimal maxProfitReached = position.MaxProfit;

            // ═══════════════════════════════════════════════════════════
            // FAST EXIT CONDITIONS - Check these FIRST to cut losers quick
            // ═══════════════════════════════════════════════════════════

            // EXIT CONDITION 0A: FIXED STOP LOSS (prevents -$733 disasters)
            if (profitDollar <= -_fixedStopLoss)
            {
                _logger.LogInformation("8-BALLIN FIXED STOP LOSS HIT: P/L ${PL}, Stop ${Stop}",
                    profitDollar, -_fixedStopLoss);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "fixed_stop_loss"
                };
            }

            // EXIT CONDITION 0B: BEARISH ENGULFING PATTERN (catches reversals fast)
            if (context.HistoricalCandles != null && context.HistoricalCandles.Count >= 2)
            {
                var prevCandle = context.HistoricalCandles[^2];
                var currentCandle = context.CurrentCandle;

                bool isBearishEngulfing = IsBearishEngulfing(prevCandle, currentCandle);

                if (isBearishEngulfing && profitDollar < _trailingStopActivationDollar)
                {
                    _logger.LogInformation("8-BALLIN BEARISH ENGULFING EXIT: P/L ${PL}, Prev Close {PrevClose}, Curr Close {CurrClose}",
                        profitDollar, prevCandle.ClosePrice, currentCandle.ClosePrice);

                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "bearish_engulfing"
                    };
                }
            }

            // ═══════════════════════════════════════════════════════════
            // NORMAL EXIT CONDITIONS
            // ═══════════════════════════════════════════════════════════

            // EXIT CONDITION 1: PROFIT TARGET HIT
            if (profitDollar >= _profitTarget)
            {
                _logger.LogInformation("8-BALLIN PROFIT TARGET: P/L ${PL}, Target ${Target}",
                    profitDollar, _profitTarget);

                return new SignalResult
                {
                    SignalType = "EXIT",
                    Reason = "profit_target"
                };
            }

            // EXIT CONDITION 2: TRAILING STOP (Activated after $500 profit)
            if (maxProfitReached >= _trailingStopActivationDollar)
            {
                // Calculate trailing stop level: max profit - (trailing % * max profit)
                decimal trailingStopLevel = maxProfitReached * (1m - _trailingStopPercent);

                // Exit if current profit falls below trailing stop level
                if (profitDollar <= trailingStopLevel)
                {
                    _logger.LogInformation("8-BALLIN TRAILING STOP HIT: Max Profit ${MaxProfit}, Current ${Current}, Stop Level ${StopLevel}, Trail %{Percent}",
                        maxProfitReached, profitDollar, trailingStopLevel, _trailingStopPercent * 100m);

                    return new SignalResult
                    {
                        SignalType = "EXIT",
                        Reason = "trailing_stop"
                    };
                }
            }
            else
            {
                // EXIT CONDITION 3: MOMENTUM REVERSAL (before trailing stop activates)
                // Only use momentum reversal if we haven't reached $500 profit yet
                if (context.HistoricalCandles != null && context.HistoricalCandles.Count >= _momentumPeriod + 1)
                {
                    decimal momentum = CalculateMomentum(context.HistoricalCandles, _momentumPeriod);
                    bool isDownMomentum = momentum < 0;

                    // Exit LONG on down momentum reversal
                    if (isDownMomentum)
                    {
                        _logger.LogInformation("8-BALLIN MOMENTUM REVERSAL (Pre-Trail): Momentum {Momentum}, P/L ${PL}",
                            momentum, profitDollar);

                        return new SignalResult
                        {
                            SignalType = "EXIT",
                            Reason = "momentum_reversal"
                        };
                    }
                }
            }

            return null;
        }

        // ─────────────────────────────────────────────────────────────────
        // HELPER METHODS
        // ─────────────────────────────────────────────────────────────────

        private decimal CalculateRSI(List<HistoricalCandle> candles, int period)
        {
            var recentCandles = candles.TakeLast(period + 1).ToList();
            if (recentCandles.Count < period + 1)
                return 50m;

            decimal gainSum = 0m;
            decimal lossSum = 0m;

            for (int i = 1; i < recentCandles.Count; i++)
            {
                decimal change = recentCandles[i].ClosePrice - recentCandles[i - 1].ClosePrice;
                if (change > 0)
                    gainSum += change;
                else
                    lossSum += Math.Abs(change);
            }

            decimal avgGain = gainSum / period;
            decimal avgLoss = lossSum / period;

            if (avgLoss == 0)
                return 100m;

            decimal rs = avgGain / avgLoss;
            decimal rsi = 100m - (100m / (1m + rs));

            return rsi;
        }

        private decimal CalculateMomentum(List<HistoricalCandle> candles, int period)
        {
            var recentCandles = candles.TakeLast(period + 1).ToList();
            if (recentCandles.Count < period + 1)
                return 0m;

            decimal currentClose = recentCandles[^1].ClosePrice;
            decimal pastClose = recentCandles[0].ClosePrice;

            return currentClose - pastClose;
        }

        /// <summary>
        /// Calculates Simple Moving Average (SMA) for market regime filter
        /// Uses the last 'period' historical candles (not including current candle)
        /// </summary>
        private decimal CalculateSMA(List<HistoricalCandle> candles, int period)
        {
            // Need at least 'period' candles to calculate SMA
            if (candles.Count < period)
                return candles.Last().ClosePrice;

            // Get the last 'period' candles from historical data
            var recentCandles = candles.TakeLast(period).ToList();

            // Calculate and return the simple moving average
            return recentCandles.Average(c => c.ClosePrice);
        }

        /// <summary>
        /// Detects bearish engulfing pattern: current red candle completely engulfs previous green candle
        /// </summary>
        private bool IsBearishEngulfing(HistoricalCandle prevCandle, HistoricalCandle currentCandle)
        {
            // Previous candle must be bullish (green)
            bool prevIsBullish = prevCandle.ClosePrice > prevCandle.OpenPrice;
            if (!prevIsBullish)
                return false;

            // Current candle must be bearish (red)
            bool currentIsBearish = currentCandle.ClosePrice < currentCandle.OpenPrice;
            if (!currentIsBearish)
                return false;

            // Current candle must engulf previous candle completely
            // Current open must be higher than prev close
            // Current close must be lower than prev open
            bool engulfs = currentCandle.OpenPrice > prevCandle.ClosePrice
                        && currentCandle.ClosePrice < prevCandle.OpenPrice;

            if (!engulfs)
                return false;

            // Current candle body must be significantly larger (20% or more)
            decimal prevCandleSize = Math.Abs(prevCandle.ClosePrice - prevCandle.OpenPrice);
            decimal currentCandleSize = Math.Abs(currentCandle.ClosePrice - currentCandle.OpenPrice);

            bool isSignificantlyLarger = currentCandleSize >= (prevCandleSize * _bearishEngulfingMinSize);

            return isSignificantlyLarger;
        }
    }
}
