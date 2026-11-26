using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Services;
using TradeLab.Core.Interfaces;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class MLController : ControllerBase
{
    private readonly MLPredictionService _mlService;
    private readonly IServiceProvider _serviceProvider;
    private readonly IConfiguration _configuration;
    private readonly ILogger<MLController> _logger;

    public MLController(
        MLPredictionService mlService,
        IServiceProvider serviceProvider,
        IConfiguration configuration,
        ILogger<MLController> logger)
    {
        _mlService = mlService;
        _serviceProvider = serviceProvider;
        _configuration = configuration;
        _logger = logger;
    }

    /// <summary>
    /// Train a new ML model on backtest data
    /// </summary>
    [HttpPost("train")]
    public async Task<IActionResult> TrainModel()
    {
        try
        {
            _logger.LogInformation("ML model training requested");

            var result = await _mlService.TrainModelAsync();

            if (result.Success)
            {
                return Ok(new
                {
                    success = true,
                    message = "Model training completed successfully",
                    version = result.Version,
                    accuracy = result.Accuracy,
                    cv_accuracy = result.CvAccuracy,
                    n_samples = result.NSamples,
                    n_train = result.NTrain,
                    n_test = result.NTest,
                    win_rate = result.WinRate,
                    top_features = result.TopFeatures
                });
            }
            else
            {
                return StatusCode(500, new
                {
                    success = false,
                    message = "Model training failed",
                    error = result.Error
                });
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error during model training");
            return StatusCode(500, new
            {
                success = false,
                message = "An error occurred during model training",
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Get current ML model information
    /// </summary>
    [HttpGet("model-info")]
    public async Task<IActionResult> GetModelInfo()
    {
        try
        {
            var info = await _mlService.GetModelInfoAsync();

            if (info == null)
            {
                return Ok(new
                {
                    model_available = false,
                    message = "No ML model available"
                });
            }

            return Ok(new
            {
                model_available = info.ModelAvailable,
                version = info.Version,
                trained_at = info.TrainedAt,
                accuracy = info.Accuracy,
                cv_accuracy = info.CvAccuracy,
                n_samples = info.NSamples,
                win_rate = info.WinRate,
                top_features = info.TopFeatures
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting model info");
            return StatusCode(500, new
            {
                success = false,
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Test endpoint - Make a prediction with sample data
    /// </summary>
    [HttpPost("test-prediction")]
    public async Task<IActionResult> TestPrediction([FromBody] TestPredictionRequest request)
    {
        try
        {
            var prediction = await _mlService.ShouldTakeTradeAsync(
                request.Direction ?? "BUY",
                request.Ema9,
                request.Ema21,
                request.Ema50,
                request.Rsi,
                request.Price,
                request.EntryReason ?? "test",
                DateTime.UtcNow
            );

            return Ok(new
            {
                should_trade = prediction.ShouldTrade,
                confidence = prediction.Confidence,
                model_available = prediction.ModelAvailable,
                model_version = prediction.ModelVersion,
                recommendation = prediction.ShouldTrade
                    ? $"TAKE the trade (Confidence: {prediction.Confidence:P2})"
                    : $"SKIP the trade (Confidence: {prediction.Confidence:P2})"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error during test prediction");
            return StatusCode(500, new
            {
                success = false,
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Train ensemble ML models (Random Forest + XGBoost + Neural Network)
    /// </summary>
    [HttpPost("train-ensemble")]
    public async Task<IActionResult> TrainEnsemble()
    {
        try
        {
            _logger.LogInformation("ML ensemble training requested");

            var result = await _mlService.TrainEnsembleAsync();

            if (result.Success)
            {
                return Ok(new
                {
                    success = true,
                    message = "Ensemble training completed successfully",
                    version = result.Version,
                    ensemble_accuracy = result.EnsembleAccuracy,
                    ensemble_cv_accuracy = result.EnsembleCvAccuracy,
                    rf_accuracy = result.RfAccuracy,
                    xgb_accuracy = result.XgbAccuracy,
                    nn_accuracy = result.NnAccuracy,
                    n_samples = result.NSamples,
                    n_train = result.NTrain,
                    n_test = result.NTest,
                    win_rate = result.WinRate,
                    training_time = result.TrainingTime
                });
            }
            else
            {
                return StatusCode(500, new
                {
                    success = false,
                    message = "Ensemble training failed",
                    error = result.Error
                });
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error during ensemble training");
            return StatusCode(500, new
            {
                success = false,
                message = "An error occurred during ensemble training",
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Test endpoint - Make an ensemble prediction with sample data
    /// </summary>
    [HttpPost("test-ensemble-prediction")]
    public async Task<IActionResult> TestEnsemblePrediction([FromBody] TestEnsemblePredictionRequest request)
    {
        try
        {
            var prediction = await _mlService.ShouldTakeTradeEnsembleAsync(
                request.Direction ?? "BUY",
                request.Ema9,
                request.Ema21,
                request.Ema50,
                request.Rsi,
                request.Price,
                request.EntryReason ?? "test",
                DateTime.UtcNow,
                request.Resolution ?? "HOUR",
                request.Atr,
                request.BbUpper,
                request.BbLower,
                request.BbWidth,
                request.Macd,
                request.MacdSignal,
                request.Adx,
                request.Volume,
                request.VolumeSma
            );

            return Ok(new
            {
                should_trade = prediction.ShouldTrade,
                ensemble_confidence = prediction.EnsembleConfidence,
                models_agree_count = prediction.ModelsAgreeCount,
                rf_prediction = prediction.RfPrediction,
                rf_confidence = prediction.RfConfidence,
                xgb_prediction = prediction.XgbPrediction,
                xgb_confidence = prediction.XgbConfidence,
                nn_prediction = prediction.NnPrediction,
                nn_confidence = prediction.NnConfidence,
                model_available = prediction.ModelAvailable,
                model_version = prediction.ModelVersion,
                recommendation = prediction.ShouldTrade
                    ? $"TAKE the trade (Ensemble Confidence: {prediction.EnsembleConfidence:P2}, {prediction.ModelsAgreeCount}/3 models agree)"
                    : $"SKIP the trade (Ensemble Confidence: {prediction.EnsembleConfidence:P2}, {prediction.ModelsAgreeCount}/3 models agree)"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error during ensemble test prediction");
            return StatusCode(500, new
            {
                success = false,
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Get H1 MFE ML Entry Prediction - Fetches current market data, calculates indicators, and returns ML prediction
    /// Does NOT place any trades - just returns the prediction for display
    /// </summary>
    [HttpGet("h1-mfe-prediction")]
    public async Task<IActionResult> GetH1MfePrediction()
    {
        try
        {
            _logger.LogInformation("H1 MFE ML prediction requested from frontend");

            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            // Fetch HOUR candles (same as H1MfeMlStrategy)
            var fromDate = DateTime.UtcNow.AddDays(-60);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 50)
            {
                return Ok(new
                {
                    success = false,
                    error = $"Not enough HOUR candles ({candles.Count} < 50)"
                });
            }

            var latestCandle = candles.Last();
            var ts = latestCandle.Timestamp;

            // Calculate all indicators
            var ema9 = indicatorService.CalculateEMA(candles, 9);
            var ema21 = indicatorService.CalculateEMA(candles, 21);
            var ema50 = indicatorService.CalculateEMA(candles, 50);
            var rsi = indicatorService.CalculateRSI(candles, 14);
            var adx = indicatorService.CalculateADX(candles, 14);
            var atr = indicatorService.CalculateATR(candles, 14);
            var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);

            // Validate all indicators exist
            if (!(ema9.ContainsKey(ts) && ema21.ContainsKey(ts) && ema50.ContainsKey(ts) &&
                  rsi.ContainsKey(ts) && adx.ContainsKey(ts) && atr.ContainsKey(ts) &&
                  bb.ContainsKey(ts) && macd.ContainsKey(ts)))
            {
                return Ok(new
                {
                    success = false,
                    error = "Missing indicators for latest candle"
                });
            }

            var ema9Val = ema9[ts];
            var ema21Val = ema21[ts];
            var ema50Val = ema50[ts];
            var rsiVal = rsi[ts];
            var atrVal = atr[ts];
            var adxVal = adx[ts];
            var bbVal = bb[ts];
            var macdVal = macd[ts];
            decimal currentPrice = latestCandle.ClosePrice;

            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;

            // Call MFE ML Model
            var mfePrediction = await _mlService.PredictMfeEntryAsync(
                currentPrice,
                ema9Val, ema21Val, ema50Val, rsiVal, atrVal, adxVal,
                macdVal.MACD, macdVal.Signal, macdVal.Histogram,
                bbVal.Upper, bbVal.Lower, bbVal.Width,
                latestCandle.Volume, volumeSma, latestCandle.Timestamp
            );

            if (mfePrediction == null || !mfePrediction.Success)
            {
                return Ok(new
                {
                    success = false,
                    error = "MFE ML Model call failed"
                });
            }

            // Apply filter checks (same as H1MfeMlStrategy)
            string? blockReason = null;
            bool wouldEnter = mfePrediction.ShouldEnter;

            if (mfePrediction.ShouldEnter && !string.IsNullOrEmpty(mfePrediction.Direction))
            {
                bool isLongEntry = mfePrediction.Direction == "BUY";

                // ADX filters
                if (adxVal < 20m)
                    blockReason = $"ADX {adxVal:F1} < 20 (min threshold)";
                else if (adxVal >= 40m)
                    blockReason = $"ADX {adxVal:F1} >= 40 (disaster zone)";
                else if (isLongEntry && adxVal >= 35m && adxVal < 40m)
                    blockReason = $"LONG blocked: ADX {adxVal:F1} in bad zone 35-40";
                else if (!isLongEntry && (adxVal < 35m || adxVal >= 40m))
                    blockReason = $"SHORT blocked: ADX {adxVal:F1} not in sweet spot 35-40";

                // EMA distance filters
                if (blockReason == null)
                {
                    decimal ema9DistPct = (currentPrice - ema9Val) / currentPrice * 100m;
                    decimal ema50DistPct = (currentPrice - ema50Val) / currentPrice * 100m;

                    if (ema9DistPct > 0.5m)
                        blockReason = $"Price {ema9DistPct:F2}% above EMA9 (max 0.5%)";
                    else if (ema50DistPct > 3.0m)
                        blockReason = $"Price {ema50DistPct:F2}% above EMA50 (max 3.0%)";
                }

                wouldEnter = blockReason == null;
            }

            return Ok(new
            {
                success = true,
                timestamp = DateTime.UtcNow,
                candleTime = latestCandle.Timestamp,
                instrument,
                prediction = new
                {
                    shouldEnter = mfePrediction.ShouldEnter,
                    direction = mfePrediction.Direction,
                    confidence = mfePrediction.ConfidenceScore,
                    expectedMfeDollars = mfePrediction.ExpectedMfeDollars,
                    expectedMfeTicks = mfePrediction.ExpectedMfeTicks
                },
                filters = new
                {
                    adxValue = adxVal,
                    adxPassed = adxVal >= 20m && adxVal < 40m,
                    ema9DistancePct = (currentPrice - ema9Val) / currentPrice * 100m,
                    ema50DistancePct = (currentPrice - ema50Val) / currentPrice * 100m
                },
                indicators = new
                {
                    price = currentPrice,
                    ema9 = ema9Val,
                    ema21 = ema21Val,
                    ema50 = ema50Val,
                    rsi = rsiVal,
                    adx = adxVal,
                    atr = atrVal
                },
                wouldEnter,
                blockReason
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting H1 MFE prediction");
            return StatusCode(500, new
            {
                success = false,
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Get Reversal ML Prediction - Uses current M15 candles to predict reversal probability
    /// Simulates what the position monitor does for open trades
    /// </summary>
    [HttpPost("reversal-prediction")]
    public async Task<IActionResult> GetReversalPrediction([FromBody] ReversalPredictionRequest request)
    {
        try
        {
            _logger.LogInformation("Reversal prediction requested from frontend");

            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            // Fetch M15 candles (same as PositionMonitorService)
            var fromDate = DateTime.UtcNow.AddDays(-30);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(instrument, "MINUTE_15", fromDate, toDate);

            if (candles.Count < 50)
            {
                return Ok(new
                {
                    success = false,
                    error = $"Not enough M15 candles ({candles.Count} < 50)"
                });
            }

            var latestCandle = candles.Last();
            var ts = latestCandle.Timestamp;

            // Calculate all indicators
            var ema9 = indicatorService.CalculateEMA(candles, 9);
            var ema21 = indicatorService.CalculateEMA(candles, 21);
            var ema50 = indicatorService.CalculateEMA(candles, 50);
            var rsi = indicatorService.CalculateRSI(candles, 14);
            var adx = indicatorService.CalculateADX(candles, 14);
            var atr = indicatorService.CalculateATR(candles, 14);
            var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);

            if (!(ema9.ContainsKey(ts) && ema21.ContainsKey(ts) && ema50.ContainsKey(ts) &&
                  rsi.ContainsKey(ts) && adx.ContainsKey(ts) && atr.ContainsKey(ts) &&
                  bb.ContainsKey(ts) && macd.ContainsKey(ts)))
            {
                return Ok(new
                {
                    success = false,
                    error = "Missing indicators for latest M15 candle"
                });
            }

            var ema9Val = ema9[ts];
            var ema21Val = ema21[ts];
            var ema50Val = ema50[ts];
            var rsiVal = rsi[ts];
            var atrVal = atr[ts];
            var adxVal = adx[ts];
            var bbVal = bb[ts];
            var macdVal = macd[ts];
            decimal midPrice = latestCandle.ClosePrice;

            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;

            // Use provided entry price or current price
            decimal entryPrice = request.EntryPrice > 0 ? request.EntryPrice : midPrice;
            string direction = request.Direction ?? "BUY";
            int timeInMinutes = request.TimeInTradeMinutes > 0 ? request.TimeInTradeMinutes : 60;

            // Calculate profit percentage
            decimal profitPct = direction == "BUY"
                ? ((midPrice - entryPrice) / entryPrice) * 100m
                : ((entryPrice - midPrice) / entryPrice) * 100m;

            // Build reversal request (same structure as PositionMonitorService)
            var reversalRequest = new
            {
                snapshot = new
                {
                    price = (float)midPrice,
                    ema9 = (float)ema9Val,
                    ema21 = (float)ema21Val,
                    ema50 = (float)ema50Val,
                    rsi = (float)rsiVal,
                    atr = (float)atrVal,
                    adx = (float)adxVal,
                    macd = (float)macdVal.MACD,
                    macd_signal = (float)macdVal.Signal,
                    macd_hist = (float)macdVal.Histogram,
                    bb_upper = (float)bbVal.Upper,
                    bb_middle = (float)midPrice,
                    bb_lower = (float)bbVal.Lower,
                    volume = (float)(latestCandle.Volume ?? 0m),
                    volume_sma = (float)volumeSma,
                    current_profit_pct = (float)profitPct,
                    max_drawdown_pct = 0f, // Not tracked for manual check
                    time_in_trade_minutes = timeInMinutes,
                    entry_price = (float)entryPrice,
                    direction = direction == "BUY" ? 1 : -1
                }
            };

            var reversalPrediction = await _mlService.PredictReversalAsync(reversalRequest);

            if (reversalPrediction == null || !reversalPrediction.Success)
            {
                return Ok(new
                {
                    success = false,
                    error = "Reversal ML Model call failed"
                });
            }

            var reversalThreshold = _configuration.GetValue<decimal>("PositionMonitor:ReversalThreshold", 0.50m);
            bool wouldExit = reversalPrediction.ProbabilityReversal >= reversalThreshold;

            return Ok(new
            {
                success = true,
                timestamp = DateTime.UtcNow,
                candleTime = latestCandle.Timestamp,
                instrument,
                input = new
                {
                    direction,
                    entryPrice,
                    currentPrice = midPrice,
                    profitPct,
                    timeInTradeMinutes = timeInMinutes
                },
                prediction = new
                {
                    probabilityReversal = reversalPrediction.ProbabilityReversal,
                    threshold = reversalThreshold,
                    modelVersion = reversalPrediction.ModelVersion
                },
                indicators = new
                {
                    price = midPrice,
                    ema9 = ema9Val,
                    ema21 = ema21Val,
                    ema50 = ema50Val,
                    rsi = rsiVal,
                    adx = adxVal,
                    atr = atrVal
                },
                wouldExit,
                exitReason = wouldExit ? $"Reversal probability {reversalPrediction.ProbabilityReversal:P0} >= threshold {reversalThreshold:P0}" : null
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting reversal prediction");
            return StatusCode(500, new
            {
                success = false,
                error = ex.Message
            });
        }
    }
}

public class TestPredictionRequest
{
    public string? Direction { get; set; }
    public decimal Ema9 { get; set; }
    public decimal Ema21 { get; set; }
    public decimal Ema50 { get; set; }
    public decimal Rsi { get; set; }
    public decimal Price { get; set; }
    public string? EntryReason { get; set; }
}

public class TestEnsemblePredictionRequest
{
    public string? Direction { get; set; }
    public string? Resolution { get; set; }
    public decimal Ema9 { get; set; }
    public decimal Ema21 { get; set; }
    public decimal Ema50 { get; set; }
    public decimal Rsi { get; set; }
    public decimal Price { get; set; }
    public string? EntryReason { get; set; }
    public decimal? Atr { get; set; }
    public decimal? BbUpper { get; set; }
    public decimal? BbLower { get; set; }
    public decimal? BbWidth { get; set; }
    public decimal? Macd { get; set; }
    public decimal? MacdSignal { get; set; }
    public decimal? Adx { get; set; }
    public decimal? Volume { get; set; }
    public decimal? VolumeSma { get; set; }
}

public class ReversalPredictionRequest
{
    public long? TradeId { get; set; }
    public string Direction { get; set; } = "BUY";
    public decimal EntryPrice { get; set; }
    public int TimeInTradeMinutes { get; set; } = 60;
}
