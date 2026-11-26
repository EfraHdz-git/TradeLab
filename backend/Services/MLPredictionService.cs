using System.Text.Json.Serialization;
using TradeLab.Exceptions;

namespace TradeLab.Services;

/// <summary>
/// Service for interfacing with Python ML service for trade predictions
/// </summary>
public class MLPredictionService
{
    private readonly HttpClient _httpClient;
    private readonly ILogger<MLPredictionService> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly string _mlServiceUrl;
    private readonly string _mlHealthCheckUrl;

    // Static flag to ensure we only send one critical error email
    private static bool _mlFailureEmailSent = false;
    private static readonly object _emailLock = new object();

    public MLPredictionService(
        ILogger<MLPredictionService> logger,
        IConfiguration configuration,
        EmailNotificationService emailService)
    {
        _logger = logger;
        _configuration = configuration;
        _emailService = emailService;
        _mlServiceUrl = _configuration["MLService:Url"] ?? "http://localhost:5020/api/ml";
        _mlHealthCheckUrl = _configuration["MLService:HealthCheckUrl"] ?? "http://localhost:5020/health";

        _httpClient = new HttpClient
        {
            Timeout = TimeSpan.FromSeconds(60)  // Increased for ML model loading (MFE Entry can take 30-60s on first request)
        };
    }

    /// <summary>
    /// Sends a one-time critical error notification when ML service fails
    /// </summary>
    private async Task SendMLFailureEmailAsync(string errorTitle, string errorMessage, string stackTrace)
    {
        lock (_emailLock)
        {
            if (_mlFailureEmailSent)
            {
                return;
            }
            _mlFailureEmailSent = true;
        }

        try
        {
            await _emailService.SendCriticalErrorNotificationAsync(
                errorTitle,
                errorMessage,
                "ML Prediction Service",
                stackTrace,
                $"ML Service URL: {_mlServiceUrl}\nAll trading operations have been halted to prevent losses.");

            _logger.LogCritical("Critical ML service failure email sent. Trading operations halted.");
        }
        catch (Exception emailEx)
        {
            _logger.LogError(emailEx, "Failed to send ML service failure notification email");
        }
    }

    /// <summary>
    /// Calls ML model to determine if trade should be taken
    /// FAIL-STOP behavior: throws exception if ML service fails to prevent bad trades
    /// </summary>
    public async Task<MLPrediction> ShouldTakeTradeAsync(
        string direction,
        decimal ema9,
        decimal ema21,
        decimal ema50,
        decimal rsi,
        decimal price,
        string entryReason,
        DateTime entryTime)
    {
        try
        {
            var request = new MLPredictionRequest
            {
                Direction = direction,
                Ema9 = ema9,
                Ema21 = ema21,
                Ema50 = ema50,
                Rsi = rsi,
                Price = price,
                EntryReason = entryReason,
                HourOfDay = entryTime.Hour,
                DayOfWeek = (int)entryTime.DayOfWeek + 1 // SQL Server WEEKDAY starts at 1 (Sunday)
            };

            _logger.LogDebug("Calling ML service for prediction: {Direction} at {Price}", direction, price);

            var response = await _httpClient.PostAsJsonAsync(
                $"{_mlServiceUrl}/predict",
                request);

            if (response.IsSuccessStatusCode)
            {
                var prediction = await response.Content.ReadFromJsonAsync<MLPrediction>();

                if (prediction != null)
                {
                    _logger.LogInformation(
                        "ML Prediction: {Result} (Confidence: {Confidence:P2}, Model: {ModelAvailable})",
                        prediction.ShouldTrade ? "TAKE" : "SKIP",
                        prediction.Confidence,
                        prediction.ModelAvailable);

                    return prediction;
                }

                // Null response - critical failure
                var errorMsg = "ML service returned null prediction response";
                _logger.LogCritical(errorMsg);
                await SendMLFailureEmailAsync(
                    "ML Service Null Response",
                    errorMsg,
                    $"Request: {System.Text.Json.JsonSerializer.Serialize(request)}");
                throw new MLServiceException(errorMsg, _mlServiceUrl, "UNKNOWN");
            }
            else
            {
                // Non-success status code - critical failure
                var errorContent = await response.Content.ReadAsStringAsync();
                var errorMsg = $"ML service returned {response.StatusCode}: {errorContent}";
                _logger.LogCritical(errorMsg);
                await SendMLFailureEmailAsync(
                    $"ML Service Error ({response.StatusCode})",
                    errorMsg,
                    $"Request: {System.Text.Json.JsonSerializer.Serialize(request)}");
                throw new MLServiceException(errorMsg, _mlServiceUrl, "UNKNOWN", (int)response.StatusCode);
            }
        }
        catch (TaskCanceledException ex)
        {
            var errorMsg = "ML service request timeout - service not responding";
            _logger.LogCritical(ex, errorMsg);
            await SendMLFailureEmailAsync(
                "ML Service Timeout",
                errorMsg,
                ex.StackTrace ?? "No stack trace");
            throw new MLServiceException(errorMsg, ex);
        }
        catch (MLServiceException)
        {
            // Re-throw ML service exceptions (already logged and emailed)
            throw;
        }
        catch (Exception ex)
        {
            var errorMsg = $"Critical error calling ML service: {ex.Message}";
            _logger.LogCritical(ex, errorMsg);
            await SendMLFailureEmailAsync(
                "ML Service Critical Error",
                errorMsg,
                ex.StackTrace ?? "No stack trace");
            throw new MLServiceException(errorMsg, ex);
        }
    }

    /// <summary>
    /// Calls ensemble ML models to determine if trade should be taken
    /// Uses Random Forest + XGBoost + Neural Network voting
    /// FAIL-STOP behavior: throws exception if ML service fails to prevent bad trades
    /// </summary>
    public async Task<MLEnsemblePrediction> ShouldTakeTradeEnsembleAsync(
        string direction,
        decimal ema9,
        decimal ema21,
        decimal ema50,
        decimal rsi,
        decimal price,
        string entryReason,
        DateTime entryTime,
        string resolution,
        decimal? atr = null,
        decimal? bbUpper = null,
        decimal? bbLower = null,
        decimal? bbWidth = null,
        decimal? macd = null,
        decimal? macdSignal = null,
        decimal? adx = null,
        decimal? volume = null,
        decimal? volumeSma = null)
    {
        try
        {
            // Map resolution to ML timeframe
            var timeframe = resolution switch
            {
                "HOUR" => "HOUR",
                "MINUTE_15" => "MINUTE_15",
                _ => "HOUR" // Default to HOUR for unknown resolutions
            };

            var request = new MLEnsemblePredictionRequest
            {
                Direction = direction,
                Ema9 = ema9,
                Ema21 = ema21,
                Ema50 = ema50,
                Rsi = rsi,
                Price = price,
                EntryReason = entryReason,
                HourOfDay = entryTime.Hour,
                DayOfWeek = (int)entryTime.DayOfWeek + 1,
                Atr = atr,
                BbUpper = bbUpper,
                BbLower = bbLower,
                BbWidth = bbWidth,
                Macd = macd,
                MacdSignal = macdSignal,
                Adx = adx,
                Volume = volume,
                VolumeSma = volumeSma
            };

            _logger.LogDebug("Calling ML ensemble service for prediction: {Direction} at {Price} using {Timeframe} model",
                direction, price, timeframe);

            // Call ML service with dynamic timeframe
            var newRequest = new
            {
                features = new
                {
                    entry_ema9 = (double)request.Ema9,
                    entry_ema21 = (double)request.Ema21,
                    entry_ema50 = (double)request.Ema50,
                    entry_rsi = (double)request.Rsi,
                    entry_atr = (double)(request.Atr ?? 0),
                    entry_bb_upper = (double)(request.BbUpper ?? 0),
                    entry_bb_middle = (double)request.Price,
                    entry_bb_lower = (double)(request.BbLower ?? 0),
                    entry_bb_width = (double)(request.BbWidth ?? 0),
                    entry_macd = (double)(request.Macd ?? 0),
                    entry_macd_signal = (double)(request.MacdSignal ?? 0),
                    entry_macd_histogram = (double)(request.Macd ?? 0) - (double)(request.MacdSignal ?? 0),
                    entry_adx = (double)(request.Adx ?? 0),
                    entry_volume = (double)(request.Volume ?? 0),
                    entry_volume_sma = (double)(request.VolumeSma ?? 0),
                    entry_volume_ratio = request.VolumeSma > 0 ? (double)request.Volume / (double)request.VolumeSma : 0,
                    hour_of_day = request.HourOfDay,
                    day_of_week = request.DayOfWeek
                }
            };

            var response = await _httpClient.PostAsJsonAsync(
                $"{_mlServiceUrl}/predict/{timeframe}",
                newRequest);

            if (response.IsSuccessStatusCode)
            {
                // New ML service returns: { approved, ensemble_probability, individual_probabilities: { random_forest, xgboost, neural_network } }
                var result = await response.Content.ReadFromJsonAsync<MLServiceResponse>();

                if (result != null)
                {
                    var prediction = new MLEnsemblePrediction
                    {
                        ShouldTrade = result.Approved,
                        EnsembleConfidence = result.EnsembleProbability,
                        RfPrediction = result.IndividualProbabilities.RandomForest >= 0.5m,
                        RfConfidence = result.IndividualProbabilities.RandomForest,
                        XgbPrediction = result.IndividualProbabilities.Xgboost >= 0.5m,
                        XgbConfidence = result.IndividualProbabilities.Xgboost,
                        NnPrediction = result.IndividualProbabilities.NeuralNetwork >= 0.5m,
                        NnConfidence = result.IndividualProbabilities.NeuralNetwork,
                        ModelsAgreeCount = (result.IndividualProbabilities.RandomForest >= 0.5m ? 1 : 0) +
                                         (result.IndividualProbabilities.Xgboost >= 0.5m ? 1 : 0) +
                                         (result.IndividualProbabilities.NeuralNetwork >= 0.5m ? 1 : 0),
                        ModelAvailable = true,
                        ModelVersion = result.Timeframe
                    };

                    _logger.LogInformation(
                        "ML Ensemble Prediction: {Result} (Confidence: {Confidence:P2}, Consensus: {Consensus}/3, RF:{RF}, XGB:{XGB}, NN:{NN})",
                        prediction.ShouldTrade ? "TAKE" : "SKIP",
                        prediction.EnsembleConfidence,
                        prediction.ModelsAgreeCount,
                        prediction.RfPrediction ? "Y" : "N",
                        prediction.XgbPrediction ? "Y" : "N",
                        prediction.NnPrediction ? "Y" : "N");

                    return prediction;
                }

                // Null response - critical failure
                var errorMsg = $"ML ensemble service returned null response for {timeframe}";
                _logger.LogCritical(errorMsg);
                await SendMLFailureEmailAsync(
                    "ML Ensemble Service Null Response",
                    errorMsg,
                    $"Timeframe: {timeframe}\nRequest: {System.Text.Json.JsonSerializer.Serialize(newRequest)}");
                throw new MLServiceException(errorMsg, _mlServiceUrl, timeframe);
            }
            else
            {
                // Non-success status code - critical failure
                var errorContent = await response.Content.ReadAsStringAsync();
                var errorMsg = $"ML ensemble service returned {response.StatusCode} for {timeframe}: {errorContent}";
                _logger.LogCritical(errorMsg);
                await SendMLFailureEmailAsync(
                    $"ML Ensemble Service Error ({response.StatusCode})",
                    errorMsg,
                    $"Timeframe: {timeframe}\nRequest: {System.Text.Json.JsonSerializer.Serialize(newRequest)}");
                throw new MLServiceException(errorMsg, _mlServiceUrl, timeframe, (int)response.StatusCode);
            }
        }
        catch (TaskCanceledException ex)
        {
            var errorMsg = $"ML ensemble service request timeout for {resolution} - service not responding";
            _logger.LogCritical(ex, errorMsg);
            await SendMLFailureEmailAsync(
                "ML Ensemble Service Timeout",
                errorMsg,
                ex.StackTrace ?? "No stack trace");
            throw new MLServiceException(errorMsg, ex);
        }
        catch (MLServiceException)
        {
            // Re-throw ML service exceptions (already logged and emailed)
            throw;
        }
        catch (Exception ex)
        {
            var errorMsg = $"Critical error calling ML ensemble service for {resolution}: {ex.Message}";
            _logger.LogCritical(ex, errorMsg);
            await SendMLFailureEmailAsync(
                "ML Ensemble Service Critical Error",
                errorMsg,
                ex.StackTrace ?? "No stack trace");
            throw new MLServiceException(errorMsg, ex);
        }
    }

    /// <summary>
    /// Trigger ML model training
    /// </summary>
    public async Task<MLTrainingResult> TrainModelAsync()
    {
        try
        {
            _logger.LogInformation("Triggering ML model training...");

            var response = await _httpClient.PostAsync(
                $"{_mlServiceUrl}/train",
                null);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLTrainingResult>();

                if (result != null && result.Success)
                {
                    _logger.LogInformation(
                        "ML model training completed: Version={Version}, Accuracy={Accuracy:P2}, Samples={Samples}",
                        result.Version,
                        result.Accuracy,
                        result.NSamples);

                    return result;
                }
            }

            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("ML model training failed: {StatusCode}, {Content}",
                response.StatusCode, errorContent);

            return new MLTrainingResult
            {
                Success = false,
                Error = $"Training failed: {response.StatusCode}"
            };
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error triggering ML model training");
            return new MLTrainingResult
            {
                Success = false,
                Error = ex.Message
            };
        }
    }

    /// <summary>
    /// Trigger ensemble ML model training (Random Forest + XGBoost + Neural Network)
    /// </summary>
    public async Task<MLEnsembleTrainingResult> TrainEnsembleAsync()
    {
        try
        {
            _logger.LogInformation("Triggering ML ensemble training...");

            var response = await _httpClient.PostAsync(
                $"{_mlServiceUrl}/train-ensemble/HOUR",
                null);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLEnsembleTrainingResult>();

                if (result != null && result.Success)
                {
                    _logger.LogInformation(
                        "ML ensemble training completed: Version={Version}, Ensemble Acc={EnsembleAccuracy:P2}, Samples={Samples}",
                        result.Version,
                        result.EnsembleAccuracy,
                        result.NSamples);

                    _logger.LogInformation(
                        "Individual model accuracies - RF:{RF:P2}, XGB:{XGB:P2}, NN:{NN:P2}",
                        result.RfAccuracy,
                        result.XgbAccuracy,
                        result.NnAccuracy);

                    return result;
                }
            }

            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("ML ensemble training failed: {StatusCode}, {Content}",
                response.StatusCode, errorContent);

            return new MLEnsembleTrainingResult
            {
                Success = false,
                Error = $"Ensemble training failed: {response.StatusCode}"
            };
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error triggering ML ensemble training");
            return new MLEnsembleTrainingResult
            {
                Success = false,
                Error = ex.Message
            };
        }
    }

    /// <summary>
    /// NEW Exit Model - Calls /exit-model/predict endpoint with 27 features
    /// Returns decision to HOLD (confidence >= 0.32) or EXIT (confidence < 0.32)
    /// This is the FINAL exit model - no fallbacks, full trust
    /// </summary>
    public async Task<MLExitModelPrediction?> PredictExitModelAsync(object exitRequest)
    {
        try
        {
            _logger.LogDebug("Calling NEW ML exit model /exit-model/predict");

            var response = await _httpClient.PostAsJsonAsync(
                $"{_mlServiceUrl}/exit-model/predict",
                exitRequest);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLExitModelResponse>();

                if (result != null)
                {
                    var prediction = new MLExitModelPrediction
                    {
                        Decision = result.Decision,
                        Confidence = result.Confidence,
                        ThresholdUsed = result.ThresholdUsed,
                        ModelVersion = result.ModelVersion,
                        Success = true
                    };

                    _logger.LogInformation(
                        "🤖 ML Exit Model: {Decision} (Confidence: {Confidence:F4}, Threshold: {Threshold:F2}, Model: {Model})",
                        prediction.Decision,
                        prediction.Confidence,
                        prediction.ThresholdUsed,
                        prediction.ModelVersion);

                    return prediction;
                }

                _logger.LogWarning("ML exit model service returned null response");
                return null;
            }
            else
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogWarning("ML exit model service returned {StatusCode}: {Content}",
                    response.StatusCode, errorContent);
                return null;
            }
        }
        catch (TaskCanceledException ex)
        {
            _logger.LogWarning(ex, "ML exit model service request timeout");
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calling ML exit model service");
            return null;
        }
    }

    /// <summary>
    /// Calls profit reversal ML model to determine if we should exit early or let a profitable trade run
    /// Uses ensemble voting (RF + XGB + NN) to predict if trade will HOLD profit or reverse to loss
    /// This is called every minute for profitable trades to override quick profit exits
    /// </summary>
    public async Task<MLProfitReversalPrediction?> PredictProfitReversalAsync(string timeframe, object profitReversalRequest)
    {
        try
        {
            _logger.LogDebug("Calling ML profit reversal service for prediction using {Timeframe} model", timeframe);

            var response = await _httpClient.PostAsJsonAsync(
                $"{_mlServiceUrl}/predict-profit-reversal/{timeframe}",
                profitReversalRequest);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLProfitReversalServiceResponse>();

                if (result != null)
                {
                    var prediction = new MLProfitReversalPrediction
                    {
                        ShouldHold = result.ShouldHold,
                        Confidence = result.Confidence,
                        Success = true,
                        ModelVersion = result.ModelVersion
                    };

                    var votesForExit = 3 - result.VotesForHold;
                    _logger.LogInformation(
                        "ML Profit Reversal Prediction: {Result} (Confidence: {Confidence:P2}, Votes: {ExitVotes} EXIT / {HoldVotes} HOLD)",
                        prediction.ShouldHold ? "HOLD (let it run)" : "EXIT (take profit now)",
                        prediction.Confidence,
                        votesForExit,
                        result.VotesForHold);

                    return prediction;
                }

                _logger.LogWarning("ML profit reversal service returned null response for {Timeframe}", timeframe);
                return null;
            }
            else
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogWarning("ML profit reversal service returned {StatusCode} for {Timeframe}: {Content}",
                    response.StatusCode, timeframe, errorContent);
                return null;
            }
        }
        catch (TaskCanceledException ex)
        {
            _logger.LogWarning(ex, "ML profit reversal service request timeout for {Timeframe}", timeframe);
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calling ML profit reversal service for {Timeframe}", timeframe);
            return null;
        }
    }

    /// <summary>
    /// Calls reversal ML model to predict probability of price reversal for profitable trades
    /// Returns probability (0.0 - 1.0) that the current profit will reverse to a loss
    /// Endpoint: POST /api/ml/predict-reversal
    /// Used in 15-minute cycles to determine if profitable trade should exit
    /// </summary>
    public async Task<MLReversalPrediction?> PredictReversalAsync(object reversalRequest)
    {
        try
        {
            _logger.LogDebug("Calling ML reversal prediction service");

            var response = await _httpClient.PostAsJsonAsync(
                $"{_mlServiceUrl}/predict-reversal",
                reversalRequest);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLReversalServiceResponse>();

                if (result != null)
                {
                    var prediction = new MLReversalPrediction
                    {
                        ProbabilityReversal = result.ProbReversal,
                        ModelVersion = result.ModelVersion,
                        FeaturesUsed = result.FeaturesUsed,
                        Timestamp = result.Timestamp,
                        Success = true
                    };

                    _logger.LogInformation(
                        "🤖 ML Reversal Prediction: Reversal Probability={Prob:P2}, Model={Model}",
                        prediction.ProbabilityReversal,
                        prediction.ModelVersion);

                    return prediction;
                }

                _logger.LogWarning("ML reversal service returned null response");
                return null;
            }
            else
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogWarning("ML reversal service returned {StatusCode}: {Content}",
                    response.StatusCode, errorContent);
                return null;
            }
        }
        catch (TaskCanceledException ex)
        {
            _logger.LogWarning(ex, "ML reversal service request timeout");
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calling ML reversal service");
            return null;
        }
    }

    /// <summary>
    /// MFE Entry Decision - Predicts MFE for both directions and chooses the best one
    /// Returns entry decision with predicted MFE, direction, and confidence
    /// </summary>
    public async Task<MLMfeEntryPrediction?> PredictMfeEntryAsync(
        decimal currentPrice,
        decimal ema9,
        decimal ema21,
        decimal ema50,
        decimal rsi,
        decimal? atr,
        decimal? adx,
        decimal? macd,
        decimal? macdSignal,
        decimal? macdHistogram,
        decimal? bbUpper,
        decimal? bbLower,
        decimal? bbWidth,
        decimal? volume,
        decimal? volumeSma,
        DateTime candleTime)
    {
        try
        {
            // H1 MFE entry expects nested structure with technical_indicators
            var request = new
            {
                current_price = currentPrice,
                technical_indicators = new
                {
                    entry_ema9 = ema9,
                    entry_ema21 = ema21,
                    entry_ema50 = ema50,
                    entry_rsi = rsi,
                    entry_macd = macd ?? 0m,
                    entry_macd_signal = macdSignal ?? 0m,
                    entry_macd_histogram = macdHistogram ?? 0m,
                    entry_bb_upper = bbUpper ?? 0m,
                    entry_bb_middle = currentPrice,  // Use current price as BB middle
                    entry_bb_lower = bbLower ?? 0m,
                    entry_adx = adx ?? 0m,
                    entry_atr = atr ?? 0m,
                    entry_volume = volume ?? 0m
                }
            };

            _logger.LogInformation("Calling MFE entry prediction API...");

            var response = await _httpClient.PostAsJsonAsync($"{_mlServiceUrl}/predict-entry-mfe", request);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLMfeServiceResponse>();

                if (result != null)
                {
                    var prediction = new MLMfeEntryPrediction
                    {
                        Success = result.Success,
                        ShouldEnter = result.ShouldEnter,
                        Direction = result.Direction,
                        PredictedLogMfe = result.PredictedLogMfe,
                        ExpectedMfeDollars = result.ExpectedMfeDollars,
                        ExpectedMfeTicks = result.ExpectedMfeTicks,
                        ThresholdLog = result.ThresholdLog,
                        ConfidenceScore = result.ConfidenceScore,
                        LongPrediction = result.BothPredictions?.Long,
                        ShortPrediction = result.BothPredictions?.Short
                    };

                    _logger.LogInformation(
                        "🤖 MFE H1 Entry Prediction: ShouldEnter={ShouldEnter}, Direction={Direction}, MFE=${Mfe}, Confidence={Conf:P2}",
                        prediction.ShouldEnter, prediction.Direction, prediction.ExpectedMfeDollars, prediction.ConfidenceScore);

                    return prediction;
                }

                _logger.LogWarning("MFE entry service returned null response");
                return null;
            }
            else
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogWarning("MFE entry service returned {StatusCode}: {Content}",
                    response.StatusCode, errorContent);
                return null;
            }
        }
        catch (TaskCanceledException ex)
        {
            _logger.LogWarning(ex, "MFE entry service request timeout");
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calling MFE entry service");
            return null;
        }
    }

    /// <summary>
    /// Predict Event Entry for GASBERT (NATURALGAS) or USOII (US100).
    /// Calls POST /api/ml/predict-event-entry with { instrument }.
    /// All feature engineering + model scoring happens in Python.
    /// </summary>
    public async Task<EventEntryPrediction?> PredictEventEntryAsync(string instrument)
    {
        try
        {
            var request = new { instrument };

            _logger.LogInformation("Calling event-entry prediction API for {Instrument}...", instrument);

            var response = await _httpClient.PostAsJsonAsync($"{_mlServiceUrl}/predict-event-entry", request);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<EventEntryPrediction>();
                if (result != null)
                {
                    _logger.LogInformation(
                        "Event Entry [{Instrument}]: ShouldEnter={ShouldEnter}, Direction={Direction}, Event={EventType}, Score={Score}",
                        instrument, result.ShouldEnter, result.Direction, result.EventType, result.Score);
                    return result;
                }
                _logger.LogWarning("Event-entry service returned null response for {Instrument}", instrument);
                return null;
            }
            else
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogWarning("Event-entry service returned {StatusCode} for {Instrument}: {Content}",
                    response.StatusCode, instrument, errorContent);
                return null;
            }
        }
        catch (TaskCanceledException ex)
        {
            _logger.LogWarning(ex, "Event-entry service timeout for {Instrument}", instrument);
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calling event-entry service for {Instrument}", instrument);
            return null;
        }
    }

    /// <summary>
    /// Predict MFE Entry for MINUTE_15 resolution using binary classifier
    /// Calls /api/ml/predict-entry-mfe-binary-15min endpoint
    /// Returns entry decision based on max(probBuy, probSell) vs threshold
    /// </summary>
    public async Task<MLMfeBinaryEntryPrediction?> PredictMfeEntryBinaryMinute15Async(
        decimal currentPrice,
        decimal ema9,
        decimal ema21,
        decimal ema50,
        decimal rsi,
        decimal? atr,
        decimal? adx,
        decimal? macd,
        decimal? macdSignal,
        decimal? macdHistogram,
        decimal? bbUpper,
        decimal? bbLower,
        decimal? bbWidth,
        decimal? volume,
        decimal? volumeSma,
        DateTime candleTime)
    {
        try
        {
            // CRITICAL: ML service calculates bb_middle = (bb_upper + bb_lower) / 2
            // If both are 0, bb_middle = 0, causing division by zero error
            // Use current price as fallback for BB bands (reasonable approximation when BB not available)
            var request = new
            {
                close = currentPrice,  // M15 binary classifier expects 'close', not 'current_price'
                ema_9 = ema9,
                ema_21 = ema21,
                ema_50 = ema50,
                rsi = rsi,
                atr = atr ?? 0.01m,  // Small non-zero value if ATR not available
                adx = adx ?? 20m,    // Neutral ADX if not available
                macd = macd ?? 0m,
                macd_signal = macdSignal ?? 0m,
                macd_histogram = macdHistogram ?? 0m,
                bb_upper = bbUpper ?? currentPrice * 1.01m,  // Use price +1% if BB not available
                bb_lower = bbLower ?? currentPrice * 0.99m,  // Use price -1% if BB not available
                bb_width = bbWidth ?? (currentPrice * 0.02m), // 2% width if BB not available
                volume = volume ?? 1000m,  // Nominal volume if not available
                volume_sma = volumeSma ?? 1000m,  // Nominal volume SMA if not available
                hour = candleTime.Hour,
                day_of_week = (int)candleTime.DayOfWeek
            };

            _logger.LogInformation("Calling 15-min MFE binary classifier entry prediction API...");
            _logger.LogInformation("M15 Request: close={Close}, ema9={Ema9}, ema21={Ema21}, ema50={Ema50}, rsi={Rsi}, atr={Atr}, adx={Adx}",
                currentPrice, ema9, ema21, ema50, rsi, atr, adx);
            _logger.LogInformation("M15 BB/MACD: bbUpper={BbUpper}, bbLower={BbLower}, bbWidth={BbWidth}, macd={Macd}, macdSignal={MacdSignal}, volume={Volume}",
                bbUpper, bbLower, bbWidth, macd, macdSignal, volume);

            var response = await _httpClient.PostAsJsonAsync(
                $"{_mlServiceUrl}/predict-entry-mfe-binary-15min",
                request);

            if (response.IsSuccessStatusCode)
            {
                var result = await response.Content.ReadFromJsonAsync<MLMfeBinaryServiceResponse>();

                if (result != null)
                {
                    var prediction = new MLMfeBinaryEntryPrediction
                    {
                        ShouldEnter = result.ShouldEnter,
                        Direction = result.Direction,
                        Probability = result.Probability,
                        Threshold = result.Threshold,
                        ConfidenceScore = result.ConfidenceScore,
                        BuyProbability = result.BothPredictions?.Buy ?? 0m,
                        SellProbability = result.BothPredictions?.Sell ?? 0m,
                        ExpectedMfeThreshold = result.ExpectedMfeThreshold,
                        CurrentPrice = result.CurrentPrice,
                        Model = result.Model
                    };

                    _logger.LogInformation(
                        "🤖 MFE M15 Binary Classifier: ShouldEnter={ShouldEnter}, Direction={Direction}, Probability={Prob:P2}, Threshold={Threshold:P2}, BuyProb={BuyProb:P2}, SellProb={SellProb:P2}",
                        prediction.ShouldEnter, prediction.Direction, prediction.Probability, prediction.Threshold,
                        prediction.BuyProbability, prediction.SellProbability);

                    return prediction;
                }

                _logger.LogWarning("15-min MFE binary entry service returned null response");
                return null;
            }
            else
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogWarning("15-min MFE binary entry service returned {StatusCode}: {Content}",
                    response.StatusCode, errorContent);
                return null;
            }
        }
        catch (TaskCanceledException ex)
        {
            _logger.LogWarning(ex, "15-min MFE binary entry service request timeout");
            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calling 15-min MFE binary entry service");
            return null;
        }
    }

    /// <summary>
    /// Get current ML model information
    /// </summary>
    public async Task<MLModelInfo?> GetModelInfoAsync()
    {
        try
        {
            var response = await _httpClient.GetAsync($"{_mlServiceUrl}/model-info");

            if (response.IsSuccessStatusCode)
            {
                return await response.Content.ReadFromJsonAsync<MLModelInfo>();
            }

            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting ML model info");
            return null;
        }
    }

    /// <summary>
    /// Checks if ML service is available
    /// </summary>
    public async Task<bool> CheckMLServiceAvailabilityAsync()
    {
        try
        {
            _logger.LogInformation("Checking ML service health at {Url}", _mlHealthCheckUrl);

            var response = await _httpClient.GetAsync(_mlHealthCheckUrl);
            var isAvailable = response.IsSuccessStatusCode;

            _logger.LogInformation("ML service health check: {Status}", isAvailable ? "Available" : "Unavailable");
            return isAvailable;
        }
        catch (HttpRequestException ex)
        {
            _logger.LogWarning(ex, "ML service is not available - connection refused");
            return false;
        }
        catch (TaskCanceledException)
        {
            _logger.LogWarning("ML service health check timeout");
            return false;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking ML service availability");
            return false;
        }
    }
}

// Request/Response models
public class MLPredictionRequest
{
    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("ema9")]
    public decimal Ema9 { get; set; }

    [JsonPropertyName("ema21")]
    public decimal Ema21 { get; set; }

    [JsonPropertyName("ema50")]
    public decimal Ema50 { get; set; }

    [JsonPropertyName("rsi")]
    public decimal Rsi { get; set; }

    [JsonPropertyName("price")]
    public decimal Price { get; set; }

    [JsonPropertyName("entry_reason")]
    public string EntryReason { get; set; } = string.Empty;

    [JsonPropertyName("hour_of_day")]
    public int HourOfDay { get; set; }

    [JsonPropertyName("day_of_week")]
    public int DayOfWeek { get; set; }
}

public class MLPrediction
{
    [JsonPropertyName("should_trade")]
    public bool ShouldTrade { get; set; }

    [JsonPropertyName("confidence")]
    public decimal Confidence { get; set; }

    [JsonPropertyName("model_available")]
    public bool ModelAvailable { get; set; }

    [JsonPropertyName("model_version")]
    public string? ModelVersion { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }
}

public class MLTrainingResult
{
    [JsonPropertyName("success")]
    public bool Success { get; set; }

    [JsonPropertyName("version")]
    public string? Version { get; set; }

    [JsonPropertyName("accuracy")]
    public decimal Accuracy { get; set; }

    [JsonPropertyName("cv_accuracy")]
    public decimal CvAccuracy { get; set; }

    [JsonPropertyName("n_samples")]
    public int NSamples { get; set; }

    [JsonPropertyName("n_train")]
    public int NTrain { get; set; }

    [JsonPropertyName("n_test")]
    public int NTest { get; set; }

    [JsonPropertyName("win_rate")]
    public decimal WinRate { get; set; }

    [JsonPropertyName("top_features")]
    public List<object[]>? TopFeatures { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }
}

public class MLModelInfo
{
    [JsonPropertyName("model_available")]
    public bool ModelAvailable { get; set; }

    [JsonPropertyName("version")]
    public string? Version { get; set; }

    [JsonPropertyName("trained_at")]
    public string? TrainedAt { get; set; }

    [JsonPropertyName("accuracy")]
    public decimal Accuracy { get; set; }

    [JsonPropertyName("cv_accuracy")]
    public decimal CvAccuracy { get; set; }

    [JsonPropertyName("n_samples")]
    public int NSamples { get; set; }

    [JsonPropertyName("win_rate")]
    public decimal WinRate { get; set; }

    [JsonPropertyName("top_features")]
    public List<object[]>? TopFeatures { get; set; }
}

// Ensemble ML models
public class MLEnsemblePredictionRequest : MLPredictionRequest
{
    [JsonPropertyName("atr")]
    public decimal? Atr { get; set; }

    [JsonPropertyName("bb_upper")]
    public decimal? BbUpper { get; set; }

    [JsonPropertyName("bb_lower")]
    public decimal? BbLower { get; set; }

    [JsonPropertyName("bb_width")]
    public decimal? BbWidth { get; set; }

    [JsonPropertyName("macd")]
    public decimal? Macd { get; set; }

    [JsonPropertyName("macd_signal")]
    public decimal? MacdSignal { get; set; }

    [JsonPropertyName("adx")]
    public decimal? Adx { get; set; }

    [JsonPropertyName("volume")]
    public decimal? Volume { get; set; }

    [JsonPropertyName("volume_sma")]
    public decimal? VolumeSma { get; set; }
}

public class MLEnsemblePrediction
{
    [JsonPropertyName("should_trade")]
    public bool ShouldTrade { get; set; }

    [JsonPropertyName("ensemble_confidence")]
    public decimal EnsembleConfidence { get; set; }

    [JsonPropertyName("models_agree_count")]
    public int ModelsAgreeCount { get; set; }

    [JsonPropertyName("rf_prediction")]
    public bool RfPrediction { get; set; }

    [JsonPropertyName("rf_confidence")]
    public decimal RfConfidence { get; set; }

    [JsonPropertyName("xgb_prediction")]
    public bool XgbPrediction { get; set; }

    [JsonPropertyName("xgb_confidence")]
    public decimal XgbConfidence { get; set; }

    [JsonPropertyName("nn_prediction")]
    public bool NnPrediction { get; set; }

    [JsonPropertyName("nn_confidence")]
    public decimal NnConfidence { get; set; }

    [JsonPropertyName("model_available")]
    public bool ModelAvailable { get; set; }

    [JsonPropertyName("model_version")]
    public string? ModelVersion { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }
}

public class MLEnsembleTrainingResult
{
    [JsonPropertyName("success")]
    public bool Success { get; set; }

    [JsonPropertyName("version")]
    public string? Version { get; set; }

    [JsonPropertyName("ensemble_accuracy")]
    public decimal EnsembleAccuracy { get; set; }

    [JsonPropertyName("ensemble_cv_accuracy")]
    public decimal EnsembleCvAccuracy { get; set; }

    [JsonPropertyName("rf_accuracy")]
    public decimal RfAccuracy { get; set; }

    [JsonPropertyName("xgb_accuracy")]
    public decimal XgbAccuracy { get; set; }

    [JsonPropertyName("nn_accuracy")]
    public decimal NnAccuracy { get; set; }

    [JsonPropertyName("n_samples")]
    public int NSamples { get; set; }

    [JsonPropertyName("n_train")]
    public int NTrain { get; set; }

    [JsonPropertyName("n_test")]
    public int NTest { get; set; }

    [JsonPropertyName("win_rate")]
    public decimal WinRate { get; set; }

    [JsonPropertyName("training_time")]
    public decimal TrainingTime { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }
}

// New ML Service Response Models
public class MLServiceResponse
{
    [JsonPropertyName("approved")]
    public bool Approved { get; set; }

    [JsonPropertyName("ensemble_probability")]
    public decimal EnsembleProbability { get; set; }

    [JsonPropertyName("individual_probabilities")]
    public IndividualProbabilities IndividualProbabilities { get; set; } = new();

    [JsonPropertyName("timeframe")]
    public string Timeframe { get; set; } = string.Empty;
}

public class IndividualProbabilities
{
    [JsonPropertyName("random_forest")]
    public decimal RandomForest { get; set; }

    [JsonPropertyName("xgboost")]
    public decimal Xgboost { get; set; }

    [JsonPropertyName("neural_network")]
    public decimal NeuralNetwork { get; set; }
}

// Exit ML models
public class MLExitPrediction
{
    public bool ShouldHold { get; set; }
    public decimal Confidence { get; set; }
    public bool Success { get; set; }
    public string? ModelVersion { get; set; }
    public string? ModelUsed { get; set; }
    public decimal NeuralNetworkProbability { get; set; }
}

public class MLExitServiceResponse
{
    [JsonPropertyName("should_hold")]
    public bool ShouldHold { get; set; }

    [JsonPropertyName("confidence")]
    public decimal Confidence { get; set; }

    [JsonPropertyName("model_used")]
    public string? ModelUsed { get; set; }

    [JsonPropertyName("neural_network_probability")]
    public decimal NeuralNetworkProbability { get; set; }

    [JsonPropertyName("model_version")]
    public string? ModelVersion { get; set; }
}

// Profit Reversal ML models
public class MLProfitReversalPrediction
{
    public bool ShouldHold { get; set; }
    public decimal Confidence { get; set; }
    public bool Success { get; set; }
    public string? ModelVersion { get; set; }
}

public class MLProfitReversalServiceResponse
{
    [JsonPropertyName("should_hold")]
    public bool ShouldHold { get; set; }

    [JsonPropertyName("confidence")]
    public decimal Confidence { get; set; }

    [JsonPropertyName("votes_for_hold")]
    public int VotesForHold { get; set; }

    [JsonPropertyName("model_version")]
    public string? ModelVersion { get; set; }
}

// MFE Entry Prediction models
public class MLMfeEntryPrediction
{
    public bool Success { get; set; }
    public bool ShouldEnter { get; set; }
    public string Direction { get; set; } = string.Empty; // "BUY" or "SELL"
    public decimal PredictedLogMfe { get; set; }
    public decimal ExpectedMfeDollars { get; set; }
    public decimal ExpectedMfeTicks { get; set; }
    public decimal ThresholdLog { get; set; }
    public decimal ConfidenceScore { get; set; }
    public MLMfePredictionDetail? LongPrediction { get; set; }
    public MLMfePredictionDetail? ShortPrediction { get; set; }
}

public class MLMfeServiceResponse
{
    [JsonPropertyName("success")]
    public bool Success { get; set; }

    [JsonPropertyName("should_enter")]
    public bool ShouldEnter { get; set; }

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("predicted_log_mfe")]
    public decimal PredictedLogMfe { get; set; }

    [JsonPropertyName("expected_mfe_dollars")]
    public decimal ExpectedMfeDollars { get; set; }

    [JsonPropertyName("expected_mfe_ticks")]
    public decimal ExpectedMfeTicks { get; set; }

    [JsonPropertyName("threshold_log")]
    public decimal ThresholdLog { get; set; }

    [JsonPropertyName("confidence_score")]
    public decimal ConfidenceScore { get; set; }

    [JsonPropertyName("both_predictions")]
    public MLMfeBothPredictions? BothPredictions { get; set; }
}

public class MLMfeBothPredictions
{
    [JsonPropertyName("long")]
    public MLMfePredictionDetail? Long { get; set; }

    [JsonPropertyName("short")]
    public MLMfePredictionDetail? Short { get; set; }
}

public class MLMfePredictionDetail
{
    [JsonPropertyName("log_mfe")]
    public decimal LogMfe { get; set; }

    [JsonPropertyName("mfe_dollars")]
    public decimal MfeDollars { get; set; }

    [JsonPropertyName("mfe_ticks")]
    public decimal MfeTicks { get; set; }
}

// MFE Binary Classifier Entry Prediction models
public class MLMfeBinaryEntryPrediction
{
    public bool ShouldEnter { get; set; }
    public string Direction { get; set; } = string.Empty; // "BUY" or "SELL"
    public decimal Probability { get; set; }
    public decimal Threshold { get; set; }
    public decimal ConfidenceScore { get; set; }
    public decimal BuyProbability { get; set; }
    public decimal SellProbability { get; set; }
    public decimal ExpectedMfeThreshold { get; set; }
    public decimal CurrentPrice { get; set; }
    public string Model { get; set; } = string.Empty;
}

public class MLMfeBinaryServiceResponse
{
    [JsonPropertyName("should_enter")]
    public bool ShouldEnter { get; set; }

    [JsonPropertyName("direction")]
    public string Direction { get; set; } = string.Empty;

    [JsonPropertyName("probability")]
    public decimal Probability { get; set; }

    [JsonPropertyName("threshold")]
    public decimal Threshold { get; set; }

    [JsonPropertyName("confidence_score")]
    public decimal ConfidenceScore { get; set; }

    [JsonPropertyName("both_predictions")]
    public MLMfeBinaryProbabilities? BothPredictions { get; set; }

    [JsonPropertyName("expected_mfe_threshold")]
    public decimal ExpectedMfeThreshold { get; set; }

    [JsonPropertyName("current_price")]
    public decimal CurrentPrice { get; set; }

    [JsonPropertyName("model")]
    public string Model { get; set; } = string.Empty;
}

public class MLMfeBinaryProbabilities
{
    [JsonPropertyName("buy")]
    public decimal Buy { get; set; }

    [JsonPropertyName("sell")]
    public decimal Sell { get; set; }
}

// Reversal Prediction models
public class MLReversalPrediction
{
    public decimal ProbabilityReversal { get; set; }
    public string? ModelVersion { get; set; }
    public int FeaturesUsed { get; set; }
    public string? Timestamp { get; set; }
    public bool Success { get; set; }
}

public class MLReversalServiceResponse
{
    [JsonPropertyName("prob_reversal")]
    public decimal ProbReversal { get; set; }

    [JsonPropertyName("model_version")]
    public string? ModelVersion { get; set; }

    [JsonPropertyName("features_used")]
    public int FeaturesUsed { get; set; }

    [JsonPropertyName("timestamp")]
    public string? Timestamp { get; set; }
}

// NEW Exit Model - Final exit model with 27 features
public class MLExitModelPrediction
{
    public string Decision { get; set; } = string.Empty;  // "HOLD" or "EXIT"
    public decimal Confidence { get; set; }
    public decimal ThresholdUsed { get; set; }
    public string? ModelVersion { get; set; }
    public bool Success { get; set; }
}

public class MLExitModelResponse
{
    [JsonPropertyName("decision")]
    public string Decision { get; set; } = string.Empty;

    [JsonPropertyName("confidence")]
    public decimal Confidence { get; set; }

    [JsonPropertyName("threshold_used")]
    public decimal ThresholdUsed { get; set; }

    [JsonPropertyName("model_version")]
    public string? ModelVersion { get; set; }
}

// ═══════════════════════════════════════════════════════════════
// Event Entry Prediction (GASBERT / USOII)
// ═══════════════════════════════════════════════════════════════
public class EventEntryPrediction
{
    [JsonPropertyName("success")]
    public bool Success { get; set; }

    [JsonPropertyName("instrument")]
    public string? Instrument { get; set; }

    [JsonPropertyName("model")]
    public string? Model { get; set; }

    [JsonPropertyName("should_enter")]
    public bool ShouldEnter { get; set; }

    [JsonPropertyName("direction")]
    public string? Direction { get; set; }

    [JsonPropertyName("event_type")]
    public string? EventType { get; set; }

    [JsonPropertyName("score")]
    public double? Score { get; set; }

    [JsonPropertyName("threshold_used")]
    public double? ThresholdUsed { get; set; }

    [JsonPropertyName("regression_value")]
    public double? RegressionValue { get; set; }

    [JsonPropertyName("entry_price")]
    public double? EntryPrice { get; set; }

    [JsonPropertyName("latest_candle_time")]
    public string? LatestCandleTime { get; set; }

    [JsonPropertyName("reason")]
    public string? Reason { get; set; }

    [JsonPropertyName("detected_events")]
    public List<string>? DetectedEvents { get; set; }
}
