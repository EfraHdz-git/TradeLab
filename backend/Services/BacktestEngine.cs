using System.Data;
using Dapper;
using Microsoft.Data.SqlClient;
using TradeLab.Core.Models;
using TradeLab.Core.DTOs;
using TradeLab.Core.Interfaces;
using TradeLab.Strategies;

namespace TradeLab.Services;

public interface IBacktestEngine
{
    Task<BacktestResultResponse> RunBacktestAsync(BacktestRunRequest request, IStrategy strategy);
}

public class BacktestEngine : IBacktestEngine
{
    private readonly IMarketDataService _marketDataService;
    private readonly IIndicatorService _indicatorService;
    private readonly MLPredictionService _mlService;
    private readonly ILogger<BacktestEngine> _logger;
    private readonly IConfiguration _configuration;
    private readonly ISnapshotDataCollector _snapshotCollector;
    private readonly string _connectionString;

    public BacktestEngine(
        IMarketDataService marketDataService,
        IIndicatorService indicatorService,
        MLPredictionService mlService,
        ILogger<BacktestEngine> logger,
        IConfiguration configuration,
        ISnapshotDataCollector snapshotCollector)
    {
        _marketDataService = marketDataService;
        _indicatorService = indicatorService;
        _mlService = mlService;
        _logger = logger;
        _configuration = configuration;
        _snapshotCollector = snapshotCollector;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    public async Task<BacktestResultResponse> RunBacktestAsync(BacktestRunRequest request, IStrategy strategy)
    {
        _logger.LogInformation("Starting backtest for strategy {Strategy} on {Epic} from {From} to {To}",
            strategy.StrategyName, request.Epic, request.FromDate, request.ToDate);

        // Set position size based on epic if using default
        if (request.PositionSize == 1)
        {
            request.PositionSize = request.Epic.ToUpper() == "NATURALGAS" ? 1000 : 1;
            _logger.LogInformation("Position size set to {PositionSize} for {Epic}", request.PositionSize, request.Epic);
        }

        // Check if ML service is available when ML is requested
        if (request.UseML || request.UseMlExitPrediction || request.UseMlReversalPrediction)
        {
            var mlFeatures = new List<string>();
            if (request.UseML) mlFeatures.Add("entry filtering");
            if (request.UseMlExitPrediction) mlFeatures.Add("exit prediction");
            if (request.UseMlReversalPrediction) mlFeatures.Add("profit reversal prediction");
            var mlType = string.Join(", ", mlFeatures);

            _logger.LogInformation("ML {Type} requested, checking ML service availability...", mlType);
            var isMLAvailable = await _mlService.CheckMLServiceAvailabilityAsync();

            if (!isMLAvailable)
            {
                var errorMessage = $"ML {mlType} was requested but the ML service is not available on port 5012. Please either start the ML service or disable ML options to run the backtest without ML.";
                _logger.LogError(errorMessage);
                throw new InvalidOperationException(errorMessage);
            }

            _logger.LogInformation("ML service is available and ready for {Type}", mlType);
        }

        // Create backtest run record
        var backtestId = await CreateBacktestRunAsync(request);

        try
        {
            // 1. Fetch historical candles
            var candles = await _marketDataService.GetHistoricalCandlesAsync(
                request.Epic, request.Resolution, request.FromDate, request.ToDate);

            if (candles.Count == 0)
            {
                throw new InvalidOperationException($"No historical data found for {request.Epic} in the specified date range");
            }

            _logger.LogInformation("Loaded {Count} candles for backtesting", candles.Count);

            // 2. Load higher timeframe data for confirmation (4-hour and daily)
            var candles4h = await _marketDataService.GetHistoricalCandlesAsync(
                request.Epic, "HOUR_4", request.FromDate, request.ToDate);
            var candlesDaily = await _marketDataService.GetHistoricalCandlesAsync(
                request.Epic, "DAY", request.FromDate, request.ToDate);

            _logger.LogInformation("Loaded HTF candles: 4H={Count4h}, Daily={CountDaily}",
                candles4h.Count, candlesDaily.Count);

            // 3. Calculate indicators for all timeframes
            var ema9 = _indicatorService.CalculateEMA(candles, 9);
            var ema21 = _indicatorService.CalculateEMA(candles, 21);
            var ema50 = _indicatorService.CalculateEMA(candles, 50);
            var rsi = _indicatorService.CalculateRSI(candles, 14);
            var adx = _indicatorService.CalculateADX(candles, 14);

            // Higher timeframe indicators (4-hour)
            var ema9_4h = _indicatorService.CalculateEMA(candles4h, 9);
            var ema21_4h = _indicatorService.CalculateEMA(candles4h, 21);
            var ema50_4h = _indicatorService.CalculateEMA(candles4h, 50);

            // Higher timeframe indicators (daily)
            var ema9_daily = _indicatorService.CalculateEMA(candlesDaily, 9);
            var ema21_daily = _indicatorService.CalculateEMA(candlesDaily, 21);
            var ema50_daily = _indicatorService.CalculateEMA(candlesDaily, 50);

            // Advanced indicators for ML exit prediction (calculate upfront for all candles)
            var atr = _indicatorService.CalculateATR(candles, 14);
            var bb = _indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = _indicatorService.CalculateMACD(candles, 12, 26, 9);
            var volumeSma = _indicatorService.CalculateVolumeSMA(candles, 20);

            _logger.LogInformation("Calculated indicators: EMA9={Count1}, EMA21={Count2}, EMA50={Count3}, RSI={Count4}, ADX={Count5}, ATR={Count6}, BB={Count7}, MACD={Count8}",
                ema9.Count, ema21.Count, ema50.Count, rsi.Count, adx.Count, atr.Count, bb.Count, macd.Count);

            // 3. Run strategy simulation
            var trades = new List<BacktestTrade>();
            BacktestPosition? currentPosition = null;
            var equity = request.InitialCapital;
            var peakEquity = equity;
            var maxDrawdown = 0m;
            var tradeNumber = 1;

            // Track profitable snapshots for profit reversal ML model
            var profitableSnapshots = new List<(int TradeId, int CandleIndex, decimal ProfitLoss, DateTime Time, StrategyContext Context)>();

            // Start after warmup period (need 50 candles for 50-EMA)
            for (int i = 50; i < candles.Count; i++)
            {
                // Progress logging every 10,000 candles
                if (i % 10000 == 0)
                {
                    var progress = (decimal)(i - 50) / (candles.Count - 50) * 100;
                    _logger.LogInformation("Progress: {Current}/{Total} candles ({Progress:F1}%) - {Trades} trades so far",
                        i, candles.Count, progress, trades.Count);
                }

                var candle = candles[i];

                // Skip if indicators not available for this candle
                if (!ema9.ContainsKey(candle.Timestamp) ||
                    !ema21.ContainsKey(candle.Timestamp) ||
                    !ema50.ContainsKey(candle.Timestamp) ||
                    !rsi.ContainsKey(candle.Timestamp))
                {
                    continue;
                }

                // ADX may not be available for early candles (needs more warmup)
                decimal adxValue = adx.ContainsKey(candle.Timestamp) ? adx[candle.Timestamp] : 0;

                // Find the most recent 4-hour and daily candle for this hourly timestamp
                var candle4h = candles4h.LastOrDefault(c => c.Timestamp <= candle.Timestamp);
                var candleDaily = candlesDaily.LastOrDefault(c => c.Timestamp <= candle.Timestamp);

                // Prepare historical candles list (last 50 candles for BOS/swing detection)
                var historicalCandles = new List<HistoricalCandle>();
                int lookback = Math.Min(50, i); // Take up to 50 candles or whatever is available
                for (int j = i - lookback; j < i; j++)
                {
                    historicalCandles.Add(candles[j]);
                }

                // Extract advanced indicator values for current candle
                decimal currentAtr = atr.ContainsKey(candle.Timestamp) ? atr[candle.Timestamp] : 0;
                decimal currentBbUpper = 0, currentBbMiddle = 0, currentBbLower = 0, currentBbWidth = 0;
                if (bb.ContainsKey(candle.Timestamp))
                {
                    currentBbUpper = bb[candle.Timestamp].Upper;
                    currentBbMiddle = bb[candle.Timestamp].Middle;
                    currentBbLower = bb[candle.Timestamp].Lower;
                    currentBbWidth = bb[candle.Timestamp].Width;
                }

                decimal currentMacd = 0, currentMacdSignal = 0, currentMacdHistogram = 0;
                if (macd.ContainsKey(candle.Timestamp))
                {
                    currentMacd = macd[candle.Timestamp].MACD;
                    currentMacdSignal = macd[candle.Timestamp].Signal;
                    currentMacdHistogram = macd[candle.Timestamp].Histogram;
                }

                decimal? currentVolumeSma = volumeSma.ContainsKey(candle.Timestamp) ? volumeSma[candle.Timestamp] : null;

                var context = new StrategyContext
                {
                    CurrentCandle = candle,
                    PreviousCandle = i > 0 ? candles[i - 1] : null,
                    Ema9 = ema9[candle.Timestamp],
                    Ema21 = ema21[candle.Timestamp],
                    Ema50 = ema50[candle.Timestamp],
                    Rsi = rsi[candle.Timestamp],
                    Adx = adxValue,
                    CurrentPosition = currentPosition,
                    CandleIndex = i,
                    Resolution = request.Resolution, // For ML predictions
                    // Advanced indicators for ML exit prediction
                    Atr = currentAtr,
                    BbUpper = currentBbUpper,
                    BbMiddle = currentBbMiddle,
                    BbLower = currentBbLower,
                    BbWidth = currentBbWidth,
                    Macd = currentMacd,
                    MacdSignal = currentMacdSignal,
                    MacdHistogram = currentMacdHistogram,
                    Volume = candle.Volume,
                    VolumeSma = currentVolumeSma,
                    // Higher timeframe EMAs (4-hour)
                    Htf4hEma9 = candle4h != null && ema9_4h.ContainsKey(candle4h.Timestamp) ? ema9_4h[candle4h.Timestamp] : null,
                    Htf4hEma21 = candle4h != null && ema21_4h.ContainsKey(candle4h.Timestamp) ? ema21_4h[candle4h.Timestamp] : null,
                    Htf4hEma50 = candle4h != null && ema50_4h.ContainsKey(candle4h.Timestamp) ? ema50_4h[candle4h.Timestamp] : null,
                    // Higher timeframe EMAs (daily)
                    HtfDailyEma9 = candleDaily != null && ema9_daily.ContainsKey(candleDaily.Timestamp) ? ema9_daily[candleDaily.Timestamp] : null,
                    HtfDailyEma21 = candleDaily != null && ema21_daily.ContainsKey(candleDaily.Timestamp) ? ema21_daily[candleDaily.Timestamp] : null,
                    HtfDailyEma50 = candleDaily != null && ema50_daily.ContainsKey(candleDaily.Timestamp) ? ema50_daily[candleDaily.Timestamp] : null,
                    // Historical candles for BOS/Swing detection
                    HistoricalCandles = historicalCandles
                };

                // Check exit first if we have a position
                if (currentPosition != null)
                {
                    // Track max profit/drawdown at current candle
                    decimal currentProfitLoss;
                    if (currentPosition.Direction == "BUY")
                    {
                        currentProfitLoss = (candle.ClosePrice - currentPosition.EntryPrice) * request.PositionSize * 18.62m;
                    }
                    else // SELL
                    {
                        currentProfitLoss = (currentPosition.EntryPrice - candle.ClosePrice) * request.PositionSize * 18.62m;
                    }

                    // Update max profit (if current P/L is higher than previous max)
                    if (currentProfitLoss > currentPosition.MaxProfit)
                    {
                        currentPosition.MaxProfit = currentProfitLoss;

                        // Capture indicators at peak profit for Profit Reversal ML Model
                        currentPosition.PeakTime = candle.Timestamp;
                        currentPosition.PeakPrice = candle.ClosePrice;
                        currentPosition.PeakEma9 = context.Ema9;
                        currentPosition.PeakEma21 = context.Ema21;
                        currentPosition.PeakEma50 = context.Ema50;
                        currentPosition.PeakRsi = context.Rsi;
                        currentPosition.PeakAtr = context.Atr;
                        currentPosition.PeakBbUpper = context.BbUpper;
                        currentPosition.PeakBbMiddle = context.BbMiddle;
                        currentPosition.PeakBbLower = context.BbLower;
                        currentPosition.PeakBbWidth = context.BbWidth;
                        currentPosition.PeakMacd = context.Macd;
                        currentPosition.PeakMacdSignal = context.MacdSignal;
                        currentPosition.PeakMacdHistogram = context.MacdHistogram;
                        currentPosition.PeakAdx = context.Adx;
                        currentPosition.PeakVolume = context.Volume;
                        currentPosition.PeakVolumeSma = context.VolumeSma;
                    }

                    // Update max drawdown (if current P/L is lower than previous worst)
                    if (currentProfitLoss < currentPosition.MaxDrawdown)
                        currentPosition.MaxDrawdown = currentProfitLoss;

                    // Capture profitable snapshots for profit reversal ML model
                    if (currentProfitLoss > 0)
                    {
                        profitableSnapshots.Add((tradeNumber, i, currentProfitLoss, candle.Timestamp, context));
                    }

                    // Update highest/lowest price for trailing stop calculation
                    if (currentPosition.Direction == "BUY")
                    {
                        if (candle.HighPrice > currentPosition.HighestPrice)
                            currentPosition.HighestPrice = candle.HighPrice;
                    }
                    else // SELL
                    {
                        if (candle.LowPrice < currentPosition.LowestPrice)
                            currentPosition.LowestPrice = candle.LowPrice;
                    }

                    // Activate breakeven protection once profit hits $0.15
                    if (!currentPosition.BreakevenActivated && currentProfitLoss >= 0.15m)
                    {
                        currentPosition.BreakevenActivated = true;
                        _logger.LogDebug("Breakeven activated for trade #{TradeNumber} at {Time}, P/L: ${ProfitLoss}",
                            tradeNumber, candle.Timestamp, currentProfitLoss);
                    }

                    var exitSignal = strategy.CheckExit(context);

                    if (exitSignal != null)
                    {
                        // Close position
                        var trade = ClosePosition(backtestId, tradeNumber, currentPosition, candle, exitSignal.Reason, request.PositionSize, candles);
                        trades.Add(trade);

                        // Update snapshot labels for snapshot-based strategies
                        if (strategy is NaturalGasTunnelDataCollectorStrategy dataCollectorStrategy)
                        {
                            dataCollectorStrategy.UpdateSnapshotLabels(
                                tradeNumber,
                                trade.ProfitLoss ?? 0,
                                exitSignal.Reason,
                                candle.Timestamp,
                                currentPosition.EntryTime
                            );
                        }
                        else if (strategy is BaseSnapshotStrategy baseSnapshotStrategy)
                        {
                            baseSnapshotStrategy.UpdateSnapshotLabels(
                                tradeNumber,
                                trade.ProfitLoss ?? 0,
                                exitSignal.Reason,
                                candle.Timestamp,
                                currentPosition.EntryTime
                            );
                        }

                        // Update equity
                        equity += trade.ProfitLoss ?? 0;

                        // Track drawdown
                        if (equity > peakEquity)
                            peakEquity = equity;

                        var currentDrawdown = peakEquity - equity;
                        if (currentDrawdown > maxDrawdown)
                            maxDrawdown = currentDrawdown;

                        currentPosition = null;
                        tradeNumber++;
                    }
                }

                // Check entry if we don't have a position
                if (currentPosition == null)
                {
                    var entrySignal = strategy.CheckEntry(context);

                    if (entrySignal != null)
                    {
                        // Extract advanced indicator values from context (already calculated upfront)
                        decimal? entryAtr = currentAtr > 0 ? currentAtr : null;
                        decimal? entryBbUpper = currentBbUpper > 0 ? currentBbUpper : null;
                        decimal? entryBbMiddle = currentBbMiddle > 0 ? currentBbMiddle : null;
                        decimal? entryBbLower = currentBbLower > 0 ? currentBbLower : null;
                        decimal? entryBbWidth = currentBbWidth > 0 ? currentBbWidth : null;
                        decimal? entryMacd = currentMacd != 0 ? currentMacd : null;
                        decimal? entryMacdSignal = currentMacdSignal != 0 ? currentMacdSignal : null;
                        decimal? entryMacdHistogram = currentMacdHistogram != 0 ? currentMacdHistogram : null;
                        decimal? entryVolumeSma = currentVolumeSma;
                        decimal? entryVolumeRatio = null;
                        if (entryVolumeSma.HasValue && entryVolumeSma.Value > 0)
                        {
                            entryVolumeRatio = candle.Volume / entryVolumeSma.Value;
                        }

                        // ML Filter - if enabled, check if trade should be taken
                        bool? mlApproved = null;
                        decimal? mlConfidence = null;
                        string? mlModelVersion = null;

                        if (request.UseML)
                        {
                            try
                            {
                                var direction = entrySignal.SignalType == "ENTRY_LONG" ? "BUY" : "SELL";
                                var mlPrediction = await _mlService.ShouldTakeTradeEnsembleAsync(
                                    direction,
                                    context.Ema9,
                                    context.Ema21,
                                    context.Ema50,
                                    context.Rsi,
                                    candle.ClosePrice,
                                    entrySignal.Reason,
                                    candle.Timestamp,
                                    request.Resolution,
                                    entryAtr,
                                    entryBbUpper,
                                    entryBbLower,
                                    entryBbWidth,
                                    entryMacd,
                                    entryMacdSignal,
                                    adxValue,
                                    candle.Volume,
                                    entryVolumeSma
                                );

                                mlApproved = mlPrediction.ShouldTrade;
                                mlConfidence = mlPrediction.EnsembleConfidence;
                                mlModelVersion = mlPrediction.ModelVersion;

                                if (!mlPrediction.ShouldTrade)
                                {
                                    _logger.LogDebug("ML Filter REJECTED trade at {Time}: {Direction} {Reason} (Confidence: {Confidence:P2})",
                                        candle.Timestamp, direction, entrySignal.Reason, mlPrediction.EnsembleConfidence);
                                    continue; // Skip this trade
                                }

                                _logger.LogDebug("ML Filter APPROVED trade at {Time}: {Direction} {Reason} (Confidence: {Confidence:P2})",
                                    candle.Timestamp, direction, entrySignal.Reason, mlPrediction.EnsembleConfidence);
                            }
                            catch (Exception ex)
                            {
                                _logger.LogWarning(ex, "ML prediction failed for backtest, proceeding with trade");
                                mlApproved = null; // Continue with trade if ML service fails
                            }
                        }

                        // Open position - use dynamic position size from signal if provided
                        decimal positionSize = entrySignal.PositionSize ?? request.PositionSize;

                        currentPosition = new BacktestPosition
                        {
                            Direction = entrySignal.SignalType == "ENTRY_LONG" ? "BUY" : "SELL",
                            EntryTime = candle.Timestamp,
                            EntryPrice = candle.ClosePrice, // Enter at close
                            EntryReason = entrySignal.Reason,
                            Size = positionSize,
                            StopLoss = entrySignal.StopLoss,
                            TakeProfit = entrySignal.TakeProfit,
                            EntryEma9 = context.Ema9,
                            EntryEma21 = context.Ema21,
                            EntryEma50 = context.Ema50,
                            EntryRsi = context.Rsi,
                            HighestPrice = candle.HighPrice,
                            LowestPrice = candle.LowPrice,
                            MaxProfit = 0,  // Start at 0
                            MaxDrawdown = 0,  // Start at 0
                            // Advanced indicators for ML
                            EntryAtr = entryAtr,
                            EntryBbUpper = entryBbUpper,
                            EntryBbMiddle = entryBbMiddle,
                            EntryBbLower = entryBbLower,
                            EntryBbWidth = entryBbWidth,
                            EntryMacd = entryMacd,
                            EntryMacdSignal = entryMacdSignal,
                            EntryMacdHistogram = entryMacdHistogram,
                            EntryAdx = adxValue,
                            EntryVolume = candle.Volume,
                            EntryVolumeSma = entryVolumeSma,
                            EntryVolumeRatio = entryVolumeRatio,
                            // ML tracking
                            MlApproved = mlApproved,
                            MlConfidence = mlConfidence,
                            MlModelVersion = mlModelVersion
                        };

                        _logger.LogDebug("Opened {Direction} position at {Time} @ {Price}",
                            currentPosition.Direction, currentPosition.EntryTime, currentPosition.EntryPrice);

                        // Set snapshot context for snapshot-based strategies
                        if (strategy is NaturalGasTunnelDataCollectorStrategy dataCollectorStrategy)
                        {
                            dataCollectorStrategy.SetSnapshotContext(backtestId, tradeNumber);
                        }
                        else if (strategy is BaseSnapshotStrategy baseSnapshotStrategy)
                        {
                            baseSnapshotStrategy.SetSnapshotContext(backtestId, tradeNumber);
                        }
                    }
                }
            }

            // Close any open position at the end
            if (currentPosition != null)
            {
                var lastCandle = candles[^1];
                var trade = ClosePosition(backtestId, tradeNumber, currentPosition, lastCandle, "backtest_end", request.PositionSize, candles);
                trades.Add(trade);
                equity += trade.ProfitLoss ?? 0;
            }

            // 4. Calculate performance metrics
            var metrics = CalculateMetrics(trades, request.InitialCapital, maxDrawdown);

            // 5. Save trades to database
            await SaveTradesAsync(trades);

            // 5.5. Post-process profitable snapshots to calculate forward-looking reversal labels
            if (profitableSnapshots.Count > 0)
            {
                _logger.LogInformation("Post-processing {Count} profitable snapshots for reversal labels...", profitableSnapshots.Count);
                await PostProcessProfitableSnapshotsAsync(backtestId, profitableSnapshots, candles, request.PositionSize);
            }

            // 6. Update backtest run with results
            await UpdateBacktestRunAsync(backtestId, metrics);

            _logger.LogInformation("Backtest completed: {TotalTrades} trades, Win Rate: {WinRate}%, P/L: ${ProfitLoss}",
                metrics.TotalTrades, metrics.WinRate, metrics.TotalProfitLoss);

            // 7. Check if ML was requested but failed
            string? mlStatus = null;
            string? mlWarning = null;

            if (request.UseML)
            {
                var tradesWithoutML = trades.Count(t => t.MlApproved == null);
                if (tradesWithoutML > 0)
                {
                    mlStatus = "failed";
                    mlWarning = $"ML service was unavailable. All {tradesWithoutML} trades were allowed by default without ML filtering. Please start the ML service on port 5012 and re-run the backtest for accurate ML predictions.";
                    _logger.LogWarning("ML filtering was requested but ML service failed for all {Count} trades", tradesWithoutML);
                }
                else
                {
                    mlStatus = "active";
                    _logger.LogInformation("ML filtering successfully applied to all trades");
                }
            }

            // 8. Return results
            return new BacktestResultResponse
            {
                BacktestId = backtestId,
                Status = "completed",
                TotalTrades = metrics.TotalTrades,
                WinningTrades = metrics.WinningTrades,
                LosingTrades = metrics.LosingTrades,
                TotalProfitLoss = metrics.TotalProfitLoss,
                WinRate = metrics.WinRate,
                SharpeRatio = metrics.SharpeRatio,
                MaxDrawdown = metrics.MaxDrawdown,
                MaxDrawdownPercent = metrics.MaxDrawdownPercent,
                Trades = trades.Select(t => new BacktestTradeDto
                {
                    TradeNumber = t.TradeNumber,
                    Direction = t.Direction,
                    EntryTime = t.EntryTime,
                    EntryPrice = t.EntryPrice,
                    ExitTime = t.ExitTime,
                    ExitPrice = t.ExitPrice,
                    ExitReason = t.ExitReason,
                    Size = t.Size,
                    ProfitLoss = t.ProfitLoss,
                    ProfitLossPercent = t.ProfitLossPercent,
                    EntryEma9 = t.EntryEma9,
                    EntryEma21 = t.EntryEma21,
                    EntryEma50 = t.EntryEma50,
                    EntryRsi = t.EntryRsi,
                    MaxProfitReached = t.MaxProfitReached,
                    MaxDrawdown = t.MaxDrawdown
                }).ToList(),
                StartedAt = DateTime.UtcNow,
                CompletedAt = DateTime.UtcNow,
                MLStatus = mlStatus,
                MLWarning = mlWarning
            };
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Backtest failed");
            await UpdateBacktestRunAsync(backtestId, null, "failed", ex.Message);
            throw;
        }
    }

    /// <summary>
    /// Captures exit technical indicators at the point of trade closure for ML exit prediction training
    /// </summary>
    private void CaptureExitIndicators(BacktestTrade trade, List<HistoricalCandle> candles, HistoricalCandle exitCandle)
    {
        if (candles.Count < 50)
        {
            _logger.LogWarning("Not enough candles to calculate exit indicators for trade #{TradeNumber}", trade.TradeNumber);
            return;
        }

        try
        {
            // Find the exit candle index in the full candles list
            var exitIndex = candles.FindIndex(c => c.Timestamp == exitCandle.Timestamp);
            if (exitIndex < 0 || exitIndex < 50)
            {
                _logger.LogWarning("Exit candle not found or too early in history for trade #{TradeNumber}", trade.TradeNumber);
                return;
            }

            // Get candles up to and including the exit candle
            var candlesUpToExit = candles.Take(exitIndex + 1).ToList();

            // Calculate all exit indicators
            var rsi = _indicatorService.CalculateRSI(candlesUpToExit, 14);
            var ema9 = _indicatorService.CalculateEMA(candlesUpToExit, 9);
            var ema21 = _indicatorService.CalculateEMA(candlesUpToExit, 21);
            var ema50 = _indicatorService.CalculateEMA(candlesUpToExit, 50);
            var atr = _indicatorService.CalculateATR(candlesUpToExit, 14);
            var bb = _indicatorService.CalculateBollingerBands(candlesUpToExit, 20, 2);
            var macd = _indicatorService.CalculateMACD(candlesUpToExit, 12, 26, 9);
            var adx = _indicatorService.CalculateADX(candlesUpToExit, 14);

            // Store exit indicators in trade object
            if (rsi.ContainsKey(exitCandle.Timestamp))
                trade.ExitRsi = rsi[exitCandle.Timestamp];

            if (ema9.ContainsKey(exitCandle.Timestamp))
                trade.ExitEma9 = ema9[exitCandle.Timestamp];

            if (ema21.ContainsKey(exitCandle.Timestamp))
                trade.ExitEma21 = ema21[exitCandle.Timestamp];

            if (ema50.ContainsKey(exitCandle.Timestamp))
                trade.ExitEma50 = ema50[exitCandle.Timestamp];

            if (atr.ContainsKey(exitCandle.Timestamp))
                trade.ExitAtr = atr[exitCandle.Timestamp];

            if (bb.ContainsKey(exitCandle.Timestamp))
            {
                trade.ExitBbUpper = bb[exitCandle.Timestamp].Upper;
                trade.ExitBbMiddle = bb[exitCandle.Timestamp].Middle;
                trade.ExitBbLower = bb[exitCandle.Timestamp].Lower;
                trade.ExitBbWidth = bb[exitCandle.Timestamp].Upper - bb[exitCandle.Timestamp].Lower;
            }

            if (macd.ContainsKey(exitCandle.Timestamp))
            {
                trade.ExitMacd = macd[exitCandle.Timestamp].MACD;
                trade.ExitMacdSignal = macd[exitCandle.Timestamp].Signal;
                trade.ExitMacdHistogram = macd[exitCandle.Timestamp].Histogram;
            }

            if (adx.ContainsKey(exitCandle.Timestamp))
                trade.ExitAdx = adx[exitCandle.Timestamp];

            _logger.LogDebug("Captured exit indicators for trade #{TradeNumber}: RSI={Rsi}, EMA21={Ema21}",
                trade.TradeNumber, trade.ExitRsi, trade.ExitEma21);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error capturing exit indicators for trade #{TradeNumber}", trade.TradeNumber);
        }
    }

    private BacktestTrade ClosePosition(int backtestId, int tradeNumber, BacktestPosition position,
        HistoricalCandle exitCandle, string? exitReason, decimal contractSize, List<HistoricalCandle> candles)
    {
        var exitPrice = exitCandle.ClosePrice;

        // Calculate P/L (Natural Gas MXN account: 18.62 per point per contract)
        decimal profitLoss;
        if (position.Direction == "BUY")
        {
            profitLoss = (exitPrice - position.EntryPrice) * contractSize * 18.62m;
        }
        else // SELL
        {
            profitLoss = (position.EntryPrice - exitPrice) * contractSize * 18.62m;
        }

        var profitLossPercent = ((exitPrice - position.EntryPrice) / position.EntryPrice) * 100;
        if (position.Direction == "SELL")
            profitLossPercent = -profitLossPercent;

        var trade = new BacktestTrade
        {
            BacktestId = backtestId,
            TradeNumber = tradeNumber,
            Direction = position.Direction,
            EntryTime = position.EntryTime,
            EntryPrice = position.EntryPrice,
            EntryReason = position.EntryReason,
            ExitTime = exitCandle.Timestamp,
            ExitPrice = exitPrice,
            ExitReason = exitReason,
            Size = position.Size,
            ProfitLoss = profitLoss,
            ProfitLossPercent = profitLossPercent,
            EntryEma9 = position.EntryEma9,
            EntryEma21 = position.EntryEma21,
            EntryEma50 = position.EntryEma50,
            EntryRsi = position.EntryRsi,
            // Advanced indicators for ML
            EntryAtr = position.EntryAtr,
            EntryBbUpper = position.EntryBbUpper,
            EntryBbMiddle = position.EntryBbMiddle,
            EntryBbLower = position.EntryBbLower,
            EntryBbWidth = position.EntryBbWidth,
            EntryMacd = position.EntryMacd,
            EntryMacdSignal = position.EntryMacdSignal,
            EntryMacdHistogram = position.EntryMacdHistogram,
            EntryAdx = position.EntryAdx,
            EntryVolume = position.EntryVolume,
            EntryVolumeSma = position.EntryVolumeSma,
            EntryVolumeRatio = position.EntryVolumeRatio,
            MaxProfitReached = position.MaxProfit,
            MaxDrawdown = position.MaxDrawdown,
            // ML tracking
            MlApproved = position.MlApproved,
            MlConfidence = position.MlConfidence,
            MlModelVersion = position.MlModelVersion,
            // Peak profit indicators for Profit Reversal ML Model
            PeakTime = position.PeakTime,
            PeakPrice = position.PeakPrice,
            PeakEma9 = position.PeakEma9,
            PeakEma21 = position.PeakEma21,
            PeakEma50 = position.PeakEma50,
            PeakRsi = position.PeakRsi,
            PeakAtr = position.PeakAtr,
            PeakBbUpper = position.PeakBbUpper,
            PeakBbMiddle = position.PeakBbMiddle,
            PeakBbLower = position.PeakBbLower,
            PeakBbWidth = position.PeakBbWidth,
            PeakMacd = position.PeakMacd,
            PeakMacdSignal = position.PeakMacdSignal,
            PeakMacdHistogram = position.PeakMacdHistogram,
            PeakAdx = position.PeakAdx,
            PeakVolume = position.PeakVolume,
            PeakVolumeSma = position.PeakVolumeSma,
            DrawdownFromPeak = position.MaxProfit - profitLoss, // How much we gave back from peak
            CreatedAt = DateTime.UtcNow
        };

        // Capture exit indicators for ML exit prediction training
        CaptureExitIndicators(trade, candles, exitCandle);

        return trade;
    }

    private BacktestMetrics CalculateMetrics(List<BacktestTrade> trades, decimal initialCapital, decimal maxDrawdown)
    {
        var winningTrades = trades.Count(t => t.ProfitLoss > 0);
        var losingTrades = trades.Count(t => t.ProfitLoss < 0);
        var totalProfitLoss = trades.Sum(t => t.ProfitLoss ?? 0);
        var winRate = trades.Count > 0 ? (decimal)winningTrades / trades.Count * 100 : 0;

        // Calculate Sharpe Ratio (simplified - assumes daily returns)
        decimal? sharpeRatio = null;
        if (trades.Count > 1)
        {
            var returns = trades.Select(t => t.ProfitLoss ?? 0).ToList();
            var avgReturn = returns.Average();
            var stdDev = CalculateStdDev(returns);
            if (stdDev > 0)
                sharpeRatio = avgReturn / stdDev * (decimal)Math.Sqrt(252); // Annualized
        }

        var maxDrawdownPercent = initialCapital > 0 ? (maxDrawdown / initialCapital) * 100 : 0;

        return new BacktestMetrics
        {
            TotalTrades = trades.Count,
            WinningTrades = winningTrades,
            LosingTrades = losingTrades,
            TotalProfitLoss = totalProfitLoss,
            WinRate = winRate,
            SharpeRatio = sharpeRatio,
            MaxDrawdown = maxDrawdown,
            MaxDrawdownPercent = maxDrawdownPercent
        };
    }

    private decimal CalculateStdDev(List<decimal> values)
    {
        var avg = values.Average();
        var sumOfSquares = values.Sum(v => (v - avg) * (v - avg));
        return (decimal)Math.Sqrt((double)(sumOfSquares / values.Count));
    }

    private async Task<int> CreateBacktestRunAsync(BacktestRunRequest request)
    {
        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            INSERT INTO backtest_runs
            (user_id, strategy_id, epic, resolution, from_date, to_date, initial_capital, position_size, status, started_at)
            VALUES
            (@UserId, @StrategyId, @Epic, @Resolution, @FromDate, @ToDate, @InitialCapital, @PositionSize, 'running', GETUTCDATE());
            SELECT CAST(SCOPE_IDENTITY() as int);";

        var backtestId = await connection.ExecuteScalarAsync<int>(sql, new
        {
            UserId = request.UserId,
            StrategyId = request.StrategyId,
            Epic = request.Epic,
            Resolution = request.Resolution,
            FromDate = request.FromDate,
            ToDate = request.ToDate,
            InitialCapital = request.InitialCapital,
            PositionSize = request.PositionSize
        });
        return backtestId;
    }

    private async Task UpdateBacktestRunAsync(int backtestId, BacktestMetrics? metrics, string status = "completed", string? errorMessage = null)
    {
        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            UPDATE backtest_runs
            SET status = @Status,
                total_trades = @TotalTrades,
                winning_trades = @WinningTrades,
                losing_trades = @LosingTrades,
                total_profit_loss = @TotalProfitLoss,
                win_rate = @WinRate,
                sharpe_ratio = @SharpeRatio,
                max_drawdown = @MaxDrawdown,
                max_drawdown_percent = @MaxDrawdownPercent,
                completed_at = GETUTCDATE(),
                error_message = @ErrorMessage
            WHERE backtest_id = @BacktestId";

        await connection.ExecuteAsync(sql, new
        {
            BacktestId = backtestId,
            Status = status,
            TotalTrades = metrics?.TotalTrades,
            WinningTrades = metrics?.WinningTrades,
            LosingTrades = metrics?.LosingTrades,
            TotalProfitLoss = metrics?.TotalProfitLoss,
            WinRate = metrics?.WinRate,
            SharpeRatio = metrics?.SharpeRatio,
            MaxDrawdown = metrics?.MaxDrawdown,
            MaxDrawdownPercent = metrics?.MaxDrawdownPercent,
            ErrorMessage = errorMessage
        });
    }

    private async Task SaveTradesAsync(List<BacktestTrade> trades)
    {
        if (trades.Count == 0) return;

        _logger.LogInformation("Saving {TradeCount} trades to database", trades.Count);

        // Log ML-filtered trades
        var mlFilteredTrades = trades.Where(t => t.MlApproved != null).ToList();
        if (mlFilteredTrades.Any())
        {
            _logger.LogInformation("ML Filtered Trades: {MlCount} of {TotalCount}", mlFilteredTrades.Count, trades.Count);

            foreach (var trade in mlFilteredTrades)
            {
                _logger.LogInformation("Trade #{TradeNumber}: ML_Approved={MlApproved}, ML_Confidence={MlConfidence}, ML_Version={MlVersion}",
                    trade.TradeNumber,
                    trade.MlApproved,
                    trade.MlConfidence,
                    trade.MlModelVersion);
            }
        }
        else
        {
            _logger.LogInformation("No ML-filtered trades in this backtest");
        }

        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            INSERT INTO backtest_trades
            (backtest_id, trade_number, direction, entry_time, entry_price, entry_reason, exit_time, exit_price, exit_reason,
             size, profit_loss, profit_loss_percent, entry_ema9, entry_ema21, entry_ema50, entry_rsi,
             entry_atr, entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
             entry_macd, entry_macd_signal, entry_macd_histogram, entry_adx,
             entry_volume, entry_volume_sma, entry_volume_ratio,
             exit_rsi, exit_ema9, exit_ema21, exit_ema50,
             exit_atr, exit_bb_upper, exit_bb_middle, exit_bb_lower, exit_bb_width,
             exit_macd, exit_macd_signal, exit_macd_histogram, exit_adx,
             max_profit_reached, max_drawdown, ml_approved, ml_confidence, ml_model_version,
             peak_time, peak_price, peak_ema9, peak_ema21, peak_ema50, peak_rsi,
             peak_atr, peak_bb_upper, peak_bb_middle, peak_bb_lower, peak_bb_width,
             peak_macd, peak_macd_signal, peak_macd_histogram, peak_adx,
             peak_volume, peak_volume_sma, drawdown_from_peak, created_at)
            VALUES
            (@BacktestId, @TradeNumber, @Direction, @EntryTime, @EntryPrice, @EntryReason, @ExitTime, @ExitPrice, @ExitReason,
             @Size, @ProfitLoss, @ProfitLossPercent, @EntryEma9, @EntryEma21, @EntryEma50, @EntryRsi,
             @EntryAtr, @EntryBbUpper, @EntryBbMiddle, @EntryBbLower, @EntryBbWidth,
             @EntryMacd, @EntryMacdSignal, @EntryMacdHistogram, @EntryAdx,
             @EntryVolume, @EntryVolumeSma, @EntryVolumeRatio,
             @ExitRsi, @ExitEma9, @ExitEma21, @ExitEma50,
             @ExitAtr, @ExitBbUpper, @ExitBbMiddle, @ExitBbLower, @ExitBbWidth,
             @ExitMacd, @ExitMacdSignal, @ExitMacdHistogram, @ExitAdx,
             @MaxProfitReached, @MaxDrawdown, @MlApproved, @MlConfidence, @MlModelVersion,
             @PeakTime, @PeakPrice, @PeakEma9, @PeakEma21, @PeakEma50, @PeakRsi,
             @PeakAtr, @PeakBbUpper, @PeakBbMiddle, @PeakBbLower, @PeakBbWidth,
             @PeakMacd, @PeakMacdSignal, @PeakMacdHistogram, @PeakAdx,
             @PeakVolume, @PeakVolumeSma, @DrawdownFromPeak, @CreatedAt)";

        try
        {
            await connection.ExecuteAsync(sql, trades);
            _logger.LogInformation("Successfully saved {TradeCount} trades to database", trades.Count);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to save trades to database. Trade details:");

            // Log first trade details for debugging
            if (trades.Any())
            {
                var firstTrade = trades.First();
                _logger.LogError("First trade - BacktestId: {BacktestId}, TradeNumber: {TradeNumber}, MlApproved: {MlApproved}, MlConfidence: {MlConfidence}",
                    firstTrade.BacktestId, firstTrade.TradeNumber, firstTrade.MlApproved, firstTrade.MlConfidence);
            }

            throw;
        }
    }

    /// <summary>
    /// Post-processes profitable snapshots to calculate forward-looking profit changes and reversal labels.
    /// For each snapshot, looks ahead 3 and 5 candles to determine if profit is reversing.
    /// </summary>
    private async Task PostProcessProfitableSnapshotsAsync(
        int backtestId,
        List<(int TradeId, int CandleIndex, decimal ProfitLoss, DateTime Time, StrategyContext Context)> snapshots,
        List<HistoricalCandle> candles,
        decimal positionSize)
    {
        try
        {
            // Group snapshots by trade for efficient processing
            var snapshotsByTrade = snapshots.GroupBy(s => s.TradeId).ToDictionary(g => g.Key, g => g.ToList());

            int totalSnapshots = 0;
            int totalReversals3 = 0;
            int totalReversals5 = 0;

            foreach (var tradeGroup in snapshotsByTrade)
            {
                var tradeId = tradeGroup.Key;
                var tradeSnapshots = tradeGroup.Value.OrderBy(s => s.CandleIndex).ToList();

                // Save snapshots to database first
                for (int i = 0; i < tradeSnapshots.Count; i++)
                {
                    var snapshot = tradeSnapshots[i];
                    var context = snapshot.Context;

                    // Create snapshot data
                    var snapshotData = new SnapshotData
                    {
                        BacktestId = backtestId,
                        TradeId = tradeId,
                        SnapshotType = "profitable",
                        SnapshotTime = snapshot.Time,
                        TimeInTradeHours = 0, // Calculate if needed
                        SnapshotProfitLoss = snapshot.ProfitLoss,
                        SnapshotProfitLossPercent = 0, // Calculate if needed
                        SnapshotMaxDrawdown = 0,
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
                        SnapshotVolume = context.Volume,
                        SnapshotVolumeSma = context.VolumeSma,
                        Direction = context.CurrentPosition?.Direction ?? "UNKNOWN",
                        EntryPrice = context.CurrentPosition?.EntryPrice ?? 0,
                        EntryReason = context.CurrentPosition?.EntryReason
                    };

                    await _snapshotCollector.SaveSnapshotAsync(snapshotData);
                }

                // Now calculate forward-looking labels for each snapshot
                for (int i = 0; i < tradeSnapshots.Count; i++)
                {
                    var snapshot = tradeSnapshots[i];
                    var currentCandleIndex = snapshot.CandleIndex;
                    var currentProfitLoss = snapshot.ProfitLoss;

                    // Look ahead 3 candles
                    decimal profitChange3 = 0;
                    bool isReversing3 = false;
                    if (currentCandleIndex + 3 < candles.Count)
                    {
                        var futureCandle3 = candles[currentCandleIndex + 3];
                        var futureProfit3 = CalculateProfitAtCandle(snapshot.Context, futureCandle3, positionSize);
                        profitChange3 = futureProfit3 - currentProfitLoss;

                        // Reversal = profit drops more than 15%
                        if (currentProfitLoss > 0)
                        {
                            var profitChangePercent3 = (profitChange3 / currentProfitLoss);
                            isReversing3 = profitChangePercent3 < -0.15m;
                            if (isReversing3) totalReversals3++;
                        }
                    }

                    // Look ahead 5 candles
                    decimal profitChange5 = 0;
                    bool isReversing5 = false;
                    if (currentCandleIndex + 5 < candles.Count)
                    {
                        var futureCandle5 = candles[currentCandleIndex + 5];
                        var futureProfit5 = CalculateProfitAtCandle(snapshot.Context, futureCandle5, positionSize);
                        profitChange5 = futureProfit5 - currentProfitLoss;

                        // Reversal = profit drops more than 15%
                        if (currentProfitLoss > 0)
                        {
                            var profitChangePercent5 = (profitChange5 / currentProfitLoss);
                            isReversing5 = profitChangePercent5 < -0.15m;
                            if (isReversing5) totalReversals5++;
                        }
                    }

                    // Update database with forward-looking labels
                    await _snapshotCollector.UpdateProfitReversalLabelsAsync(
                        backtestId, tradeId, i, profitChange3, profitChange5, isReversing3, isReversing5);

                    totalSnapshots++;
                }
            }

            _logger.LogInformation(
                "Post-processed {Total} profitable snapshots: {Reversals3} reversals in 3 candles ({Pct3:F1}%), {Reversals5} in 5 candles ({Pct5:F1}%)",
                totalSnapshots, totalReversals3, (decimal)totalReversals3 / totalSnapshots * 100,
                totalReversals5, (decimal)totalReversals5 / totalSnapshots * 100);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error post-processing profitable snapshots for backtest {BacktestId}", backtestId);
            throw;
        }
    }

    /// <summary>
    /// Calculates what the profit/loss would be at a specific candle given the current position.
    /// </summary>
    private decimal CalculateProfitAtCandle(StrategyContext snapshot, HistoricalCandle futureCandle, decimal positionSize)
    {
        if (snapshot.CurrentPosition == null)
            return 0;

        var position = snapshot.CurrentPosition;
        var futurePrice = futureCandle.ClosePrice;

        if (position.Direction == "BUY")
        {
            return (futurePrice - position.EntryPrice) * positionSize * 18.62m;
        }
        else // SELL
        {
            return (position.EntryPrice - futurePrice) * positionSize * 18.62m;
        }
    }

    private class BacktestMetrics
    {
        public int TotalTrades { get; set; }
        public int WinningTrades { get; set; }
        public int LosingTrades { get; set; }
        public decimal TotalProfitLoss { get; set; }
        public decimal WinRate { get; set; }
        public decimal? SharpeRatio { get; set; }
        public decimal MaxDrawdown { get; set; }
        public decimal MaxDrawdownPercent { get; set; }
    }
}
