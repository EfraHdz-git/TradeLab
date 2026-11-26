using TradeLab.Core.Interfaces;
using TradeLab.Core.Models;
using Microsoft.AspNetCore.SignalR;
using Dapper;
using Microsoft.Data.SqlClient;

namespace TradeLab.Services;

/// <summary>
/// Simple Trade model for open positions
/// </summary>
public class Trade
{
    public long TradeId { get; set; }
    public string? CapitalDealId { get; set; }
    public string Direction { get; set; } = string.Empty;
    public decimal EntryPrice { get; set; }
    public DateTime EntryTime { get; set; }
    public decimal Size { get; set; }
}

/// <summary>
/// Simplified live trading service that works exactly like backtest
/// - Fetches hour and 15-min candles from Capital.com every 15 minutes
/// - Calculates indicators once (like backtest)
/// - Runs strategy analysis on latest complete candle
/// - No WebSocket complexity, clean and simple
/// </summary>
public class LiveTradingService : BackgroundService
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<LiveTradingService> _logger;
    private readonly IConfiguration _configuration;
    private readonly ConfigurationService _configService;
    private readonly EmailNotificationService _emailService;
    private readonly TradeEventHub _tradeEventHub;
    private readonly string _connectionString;

    // Track last analyzed candle to avoid duplicate analysis
    private DateTime _lastAnalyzedHourCandle = DateTime.MinValue;
    private DateTime _lastAnalyzedMinute15Candle = DateTime.MinValue;

    public LiveTradingService(
        IServiceProvider serviceProvider,
        ILogger<LiveTradingService> logger,
        IConfiguration configuration,
        ConfigurationService configService,
        EmailNotificationService emailService,
        TradeEventHub tradeEventHub)
    {
        _serviceProvider = serviceProvider;
        _logger = logger;
        _configuration = configuration;
        _configService = configService;
        _emailService = emailService;
        _tradeEventHub = tradeEventHub;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        // Load settings from dynamic configuration
        var enabled = _configService.Get("LiveTrading.Enabled", true);
        if (!enabled)
        {
            _logger.LogInformation("LiveTrading is DISABLED in configuration");
            return;
        }

        var instruments = _configService.Get<List<string>>("LiveTrading.Instruments", new List<string> { "NATURALGAS" });
        var timeframes = _configService.Get<List<LiveTradingTimeframeConfig>>("LiveTrading.Timeframes", new List<LiveTradingTimeframeConfig>());

        _logger.LogInformation("=== LiveTradingService Starting ===");
        _logger.LogInformation("Instruments: {Instruments}", string.Join(", ", instruments));
        _logger.LogInformation("Timeframes: {Timeframes}", string.Join(", ", timeframes.Select(t => $"{t.Resolution} (Strategy {t.StrategyId})")));
        _logger.LogInformation("Analysis frequency: Synchronized to 15-minute intervals (:00, :15, :30, :45)");

        // Wait until the next 15-minute interval (:00, :15, :30, :45)
        await WaitUntilNext15MinuteIntervalAsync(stoppingToken);

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                var currentTime = DateTime.UtcNow;
                _logger.LogInformation("=== Analysis triggered at {Time} UTC ===", currentTime.ToString("HH:mm:ss"));

                // Check if market is open before analyzing
                if (!IsMarketOpen())
                {
                    _logger.LogInformation("Market is CLOSED. Waiting until next 15-minute interval...");
                    await WaitUntilNext15MinuteIntervalAsync(stoppingToken);
                    continue;
                }

                _logger.LogInformation("=== Market is OPEN - Starting Analysis Cycle ===");

                // Fetch latest candles from Capital.com and run analysis
                await RunAllAnalysesAsync(instruments, timeframes);

                _logger.LogInformation("=== Analysis Cycle Completed - Waiting until next 15-minute interval ===");
                await WaitUntilNext15MinuteIntervalAsync(stoppingToken);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error in LiveTradingService main loop");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "LiveTradingService Error",
                    ex.Message,
                    "LiveTradingService.ExecuteAsync",
                    ex.StackTrace,
                    null);
                await Task.Delay(TimeSpan.FromMinutes(1), stoppingToken);
            }
        }
    }

    /// <summary>
    /// Waits until the next 15-minute interval (:00, :15, :30, :45)
    /// This ensures analysis runs synchronized with when Capital.com publishes new candles
    /// </summary>
    private async Task WaitUntilNext15MinuteIntervalAsync(CancellationToken stoppingToken)
    {
        var now = DateTime.UtcNow;
        var currentMinute = now.Minute;
        var currentSecond = now.Second;

        // Calculate minutes until next 15-minute mark
        int minutesUntilNext15 = 15 - (currentMinute % 15);
        if (minutesUntilNext15 == 0 && currentSecond < 5)
        {
            // We're within 5 seconds of a 15-minute mark, wait for the next one
            minutesUntilNext15 = 15;
        }

        // Calculate exact wait time (subtract current seconds to align to :00 seconds)
        var waitTime = TimeSpan.FromMinutes(minutesUntilNext15) - TimeSpan.FromSeconds(currentSecond);

        // Add 5 seconds buffer to ensure candle is fully published
        waitTime = waitTime.Add(TimeSpan.FromSeconds(5));

        var nextRunTime = now.Add(waitTime);
        _logger.LogInformation("Next analysis scheduled for {Time} UTC (waiting {Minutes}m {Seconds}s)",
            nextRunTime.ToString("HH:mm:ss"),
            (int)waitTime.TotalMinutes,
            waitTime.Seconds);

        await Task.Delay(waitTime, stoppingToken);
    }

    private bool IsMarketOpen()
    {
        try
        {
            // NATURALGAS trading hours (Capital.com):
            // Mon-Thu: 22:00 UTC - 22:00 UTC next day (1 hour maintenance 22:00-23:00)
            // Friday: 22:00 UTC - 22:00 UTC Saturday
            // Sunday: 23:00 UTC - Monday 22:00 UTC

            var utcNow = DateTime.UtcNow;
            var utcHour = utcNow.Hour;
            var dayOfWeek = utcNow.DayOfWeek;

            var timezone = TimeZoneInfo.FindSystemTimeZoneById("Central Standard Time (Mexico)");
            var currentTimeInTz = TimeZoneInfo.ConvertTimeFromUtc(utcNow, timezone);

            _logger.LogDebug("Market hours check - UTC: {UtcTime} ({DayOfWeek}), Mexico: {MexicoTime}",
                utcNow.ToString("HH:mm:ss"), dayOfWeek, currentTimeInTz.ToString("HH:mm:ss"));

            // Saturday: Always closed
            if (dayOfWeek == DayOfWeek.Saturday)
            {
                _logger.LogDebug("Market CLOSED - Saturday");
                return false;
            }

            // Sunday: Opens at 23:00 UTC (5 PM Mexico)
            if (dayOfWeek == DayOfWeek.Sunday)
            {
                var isOpen = utcHour >= 23;
                _logger.LogDebug("Market {Status} - Sunday, current hour: {Hour} UTC (opens at 23:00 UTC)",
                    isOpen ? "OPEN" : "CLOSED", utcHour);
                return isOpen;
            }

            // Friday: Closes at 19:00 UTC (1 PM Mexico) - early close due to broker margin increases
            if (dayOfWeek == DayOfWeek.Friday)
            {
                var isOpen = utcHour < 19;
                _logger.LogDebug("Market {Status} - Friday, current hour: {Hour} UTC (closes at 19:00 UTC)",
                    isOpen ? "OPEN" : "CLOSED", utcHour);
                return isOpen;
            }

            // Monday-Thursday: Maintenance break 22:00-23:00 UTC
            if (utcHour == 22)
            {
                _logger.LogDebug("Market CLOSED - Maintenance hour (22:00-23:00 UTC)");
                return false;
            }

            _logger.LogDebug("Market OPEN - Weekday trading hours");
            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking if market is open. Assuming market is closed.");
            return false;
        }
    }

    private async Task RunAllAnalysesAsync(List<string> instruments, List<LiveTradingTimeframeConfig> timeframes)
    {
        if (!timeframes.Any())
        {
            _logger.LogWarning("No timeframe configurations found in LiveTrading settings");
            return;
        }

        // Step 1: Fetch fresh candles from Capital.com for all resolutions
        await FetchLatestCandlesAsync(instruments, timeframes);

        // Step 2: Analyze each timeframe with its configured strategy
        foreach (var timeframeConfig in timeframes)
        {
            foreach (var epic in instruments)
            {
                try
                {
                    using var scope = _serviceProvider.CreateScope();
                    var strategy = GetStrategyInstance(scope, timeframeConfig.StrategyId, epic);

                    if (strategy == null)
                    {
                        _logger.LogError("Failed to instantiate strategy ID {StrategyId}", timeframeConfig.StrategyId);
                        continue;
                    }

                    _logger.LogInformation("Analyzing {Epic} {Resolution} with strategy {StrategyName}",
                        epic, timeframeConfig.Resolution, strategy.StrategyName);

                    await AnalyzeTimeframeAsync(epic, timeframeConfig.Resolution, strategy, timeframeConfig);
                }
                catch (Exception ex)
                {
                    _logger.LogError(ex, "Error analyzing {Epic} {Resolution}", epic, timeframeConfig.Resolution);
                }
            }
        }
    }

    /// <summary>
    /// Fetches latest candles from Capital.com API for all configured instruments and resolutions
    /// </summary>
    private async Task FetchLatestCandlesAsync(List<string> instruments, List<LiveTradingTimeframeConfig> timeframes)
    {
        _logger.LogInformation("Fetching latest candles from Capital.com...");

        using var scope = _serviceProvider.CreateScope();
        var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();
        var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();

        // Authenticate
        var apiKey = _configuration["CapitalCom:ApiKey"];
        var identifier = _configuration["CapitalCom:Identifier"];
        var password = _configuration["CapitalCom:Password"];

        if (string.IsNullOrEmpty(apiKey) || string.IsNullOrEmpty(identifier) || string.IsNullOrEmpty(password))
        {
            _logger.LogError("Capital.com credentials not found in appsettings.json");
            return;
        }

        var authenticated = await capitalComService.AuthenticateAsync(apiKey, identifier, password);
        if (!authenticated)
        {
            _logger.LogError("Failed to authenticate with Capital.com");
            return;
        }

        var cst = capitalComService.GetAuthToken();
        var securityToken = capitalComService.GetSecurityToken();

        // Fetch last 2 days of candles for each instrument and resolution
        var fromDate = DateTime.UtcNow.AddDays(-2);
        var toDate = DateTime.UtcNow;

        // Get unique resolutions from timeframes config
        var resolutions = timeframes.Select(t => t.Resolution).Distinct().ToList();

        foreach (var epic in instruments)
        {
            foreach (var resolution in resolutions)
            {
                try
                {
                    _logger.LogInformation("Fetching {Epic} {Resolution} candles from {From} to {To}",
                        epic, resolution, fromDate.ToString("yyyy-MM-dd HH:mm"), toDate.ToString("yyyy-MM-dd HH:mm"));

                    await marketDataService.FetchAndStoreHistoricalDataAsync(
                        epic, resolution, fromDate, toDate, cst!, securityToken!);

                    _logger.LogInformation("Successfully fetched {Epic} {Resolution} candles", epic, resolution);
                }
                catch (Exception ex)
                {
                    _logger.LogError(ex, "Error fetching {Epic} {Resolution} candles", epic, resolution);
                }
            }
        }

        _logger.LogInformation("Candle fetching completed");
    }

    private async Task AnalyzeTimeframeAsync(string epic, string resolution, IStrategy strategy,
        LiveTradingTimeframeConfig timeframeConfig)
    {
        _logger.LogInformation("Analyzing {Epic} {Resolution}...", epic, resolution);

        using var scope = _serviceProvider.CreateScope();
        var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
        var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();
        var mlService = scope.ServiceProvider.GetRequiredService<MLPredictionService>();
        var hubContext = scope.ServiceProvider.GetRequiredService<TradingAnalysisHub>();

        // Fetch historical candles from database (last 60 days for HOUR, 5 days for MINUTE_15)
        var daysToFetch = resolution == "MINUTE_15" ? 5 : 60;
        var fromDate = DateTime.UtcNow.AddDays(-daysToFetch);
        var toDate = DateTime.UtcNow;

        var candles = await marketDataService.GetHistoricalCandlesAsync(epic, resolution, fromDate, toDate);

        if (candles.Count < 50)
        {
            _logger.LogWarning("Not enough candles ({Count}) for {Resolution} analysis. Need at least 50.", candles.Count, resolution);
            await BroadcastEvent(hubContext, epic, resolution, "ERROR", "Not enough historical data", null);
            return;
        }

        _logger.LogInformation("Loaded {Count} candles for {Resolution}", candles.Count, resolution);

        // Get the latest COMPLETE candle
        var latestCandle = candles[^1];
        var candleTime = latestCandle.Timestamp;

        // Check if we already analyzed this candle (avoid duplicate analysis)
        if (resolution == "HOUR" && candleTime <= _lastAnalyzedHourCandle)
        {
            _logger.LogDebug("Already analyzed HOUR candle {Time}, skipping", candleTime);
            return;
        }
        if (resolution == "MINUTE_15" && candleTime <= _lastAnalyzedMinute15Candle)
        {
            _logger.LogDebug("Already analyzed MINUTE_15 candle {Time}, skipping", candleTime);
            return;
        }

        await BroadcastEvent(hubContext, epic, resolution, "CANDLE_RECEIVED", $"Analyzing candle at {candleTime:yyyy-MM-dd HH:mm:ss}", null);

        // Calculate indicators (exactly like backtest does - calculate once for all candles)
        var ema9 = indicatorService.CalculateEMA(candles, 9);
        var ema21 = indicatorService.CalculateEMA(candles, 21);
        var ema50 = indicatorService.CalculateEMA(candles, 50);
        var rsi = indicatorService.CalculateRSI(candles, 14);
        var adx = indicatorService.CalculateADX(candles, 14);

        _logger.LogInformation("Calculated indicators: EMA9={Count1}, EMA21={Count2}, EMA50={Count3}, RSI={Count4}, ADX={Count5}",
            ema9.Count, ema21.Count, ema50.Count, rsi.Count, adx.Count);

        // Check if indicators are available for the latest candle
        if (!ema9.ContainsKey(candleTime) || !ema21.ContainsKey(candleTime) ||
            !ema50.ContainsKey(candleTime) || !rsi.ContainsKey(candleTime))
        {
            _logger.LogWarning("Indicators not available for latest candle {Time}", candleTime);
            await BroadcastEvent(hubContext, epic, resolution, "ERROR", "Indicators not calculated for latest candle", null);
            return;
        }

        // Check if we have an open position for this epic/resolution
        var openTrade = await GetOpenTradeForEpicAndResolutionAsync(epic, resolution);

        if (openTrade != null)
        {
            _logger.LogInformation("Found open {Direction} position for {Epic} {Resolution}, checking exit...",
                openTrade.Direction, epic, resolution);

            // Check exit
            await CheckExitSignal(epic, resolution, latestCandle, candles, ema9, ema21, ema50, rsi, adx,
                openTrade, strategy, hubContext, indicatorService);
        }
        else
        {
            _logger.LogInformation("No open position for {Epic} {Resolution}, checking entry...", epic, resolution);

            // Check entry
            await CheckEntrySignal(epic, resolution, latestCandle, candles, ema9, ema21, ema50, rsi, adx,
                strategy, timeframeConfig, hubContext, mlService, indicatorService);
        }

        // Update last analyzed candle timestamp
        if (resolution == "HOUR")
            _lastAnalyzedHourCandle = candleTime;
        else
            _lastAnalyzedMinute15Candle = candleTime;
    }

    private async Task CheckEntrySignal(
        string epic,
        string resolution,
        HistoricalCandle latestCandle,
        List<HistoricalCandle> candles,
        Dictionary<DateTime, decimal> ema9,
        Dictionary<DateTime, decimal> ema21,
        Dictionary<DateTime, decimal> ema50,
        Dictionary<DateTime, decimal> rsi,
        Dictionary<DateTime, decimal> adx,
        IStrategy strategy,
        LiveTradingTimeframeConfig timeframeConfig,
        TradingAnalysisHub hubContext,
        MLPredictionService mlService,
        IIndicatorService indicatorService)
    {
        // ONLY HOUR resolution is enabled - uses MFE-based entry (pure ML)
        // MINUTE_15 resolution is DISABLED - no trading until 15min MFE model is ready

        if (resolution == "HOUR")
        {
            await CheckEntrySignalMFE(epic, resolution, latestCandle, candles, ema9, ema21, ema50, rsi, adx,
                timeframeConfig, hubContext, mlService, indicatorService);
        }
        else
        {
            _logger.LogInformation("MINUTE_15 trading is DISABLED - Only HOUR resolution is active");
            await BroadcastEvent(hubContext, epic, resolution, "DISABLED", "MINUTE_15 trading disabled - waiting for 15min MFE model", null);
            // Do nothing - MINUTE_15 trading is disabled
        }
    }

    /// <summary>
    /// MFE-based entry logic for HOUR resolution
    /// Uses ML to predict MFE for both LONG and SHORT, chooses best direction
    /// </summary>
    private async Task CheckEntrySignalMFE(
        string epic,
        string resolution,
        HistoricalCandle latestCandle,
        List<HistoricalCandle> candles,
        Dictionary<DateTime, decimal> ema9,
        Dictionary<DateTime, decimal> ema21,
        Dictionary<DateTime, decimal> ema50,
        Dictionary<DateTime, decimal> rsi,
        Dictionary<DateTime, decimal> adx,
        LiveTradingTimeframeConfig timeframeConfig,
        TradingAnalysisHub hubContext,
        MLPredictionService mlService,
        IIndicatorService indicatorService)
    {
        await BroadcastEvent(hubContext, epic, resolution, "MFE_ANALYZING", "Analyzing HOUR entry with MFE prediction model", null);

        try
        {
            var adxValue = adx.ContainsKey(latestCandle.Timestamp) ? adx[latestCandle.Timestamp] : 0;

            // Calculate additional indicators for MFE model
            var atr = indicatorService.CalculateATR(candles, 14);
            var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);

            decimal? entryAtr = atr.ContainsKey(latestCandle.Timestamp) ? atr[latestCandle.Timestamp] : null;
            decimal? bbUpper = bb.ContainsKey(latestCandle.Timestamp) ? bb[latestCandle.Timestamp].Upper : null;
            decimal? bbLower = bb.ContainsKey(latestCandle.Timestamp) ? bb[latestCandle.Timestamp].Lower : null;
            decimal? bbWidth = bb.ContainsKey(latestCandle.Timestamp) ? bb[latestCandle.Timestamp].Width : null;
            decimal? macdValue = macd.ContainsKey(latestCandle.Timestamp) ? macd[latestCandle.Timestamp].MACD : null;
            decimal? macdSignal = macd.ContainsKey(latestCandle.Timestamp) ? macd[latestCandle.Timestamp].Signal : null;
            decimal? macdHistogram = macdValue.HasValue && macdSignal.HasValue ? macdValue.Value - macdSignal.Value : null;

            // Call MFE Entry Prediction - predicts BOTH LONG and SHORT, chooses best direction
            var mfePrediction = await mlService.PredictMfeEntryAsync(
                latestCandle.ClosePrice,
                ema9[latestCandle.Timestamp],
                ema21[latestCandle.Timestamp],
                ema50[latestCandle.Timestamp],
                rsi[latestCandle.Timestamp],
                entryAtr,
                adxValue,
                macdValue,
                macdSignal,
                macdHistogram,
                bbUpper,
                bbLower,
                bbWidth,
                latestCandle.Volume,
                null, // volume SMA
                latestCandle.Timestamp
            );

            if (mfePrediction == null || !mfePrediction.Success)
            {
                _logger.LogWarning("MFE prediction failed or service unavailable for {Epic} HOUR", epic);
                await BroadcastEvent(hubContext, epic, resolution, "MFE_ERROR", "MFE prediction service failed", null);
                return;
            }

            if (!mfePrediction.ShouldEnter)
            {
                _logger.LogInformation("MFE model says NO ENTRY: Predicted MFE=${Mfe} < Threshold for {Epic} HOUR",
                    mfePrediction.ExpectedMfeDollars, epic);

                await BroadcastEvent(hubContext, epic, resolution, "MFE_NO_SIGNAL",
                    $"MFE below threshold: ${mfePrediction.ExpectedMfeDollars:F2} < $54 (4.0 log)", new
                {
                    predicted_mfe_dollars = mfePrediction.ExpectedMfeDollars,
                    predicted_mfe_ticks = mfePrediction.ExpectedMfeTicks,
                    threshold_log = mfePrediction.ThresholdLog,
                    confidence = mfePrediction.ConfidenceScore,
                    long_mfe = mfePrediction.LongPrediction?.MfeDollars,
                    short_mfe = mfePrediction.ShortPrediction?.MfeDollars
                });
                return;
            }

            // MFE model approves entry!
            var direction = mfePrediction.Direction; // "BUY" or "SELL" from model
            var entryReason = $"mfe_entry_h1_{direction.ToLower()}_${mfePrediction.ExpectedMfeDollars:F0}";

            _logger.LogInformation("MFE HOUR model APPROVED: {Direction} with predicted MFE=${Mfe} (Confidence: {Conf:P2}) for {Epic}",
                direction, mfePrediction.ExpectedMfeDollars, mfePrediction.ConfidenceScore, epic);

            await BroadcastEvent(hubContext, epic, resolution, "MFE_APPROVED",
                $"MFE approved {direction} - Expected MFE: ${mfePrediction.ExpectedMfeDollars:F2}", new
            {
                direction = direction,
                predicted_mfe_dollars = mfePrediction.ExpectedMfeDollars,
                predicted_mfe_ticks = mfePrediction.ExpectedMfeTicks,
                confidence = mfePrediction.ConfidenceScore,
                long_mfe = mfePrediction.LongPrediction?.MfeDollars,
                short_mfe = mfePrediction.ShortPrediction?.MfeDollars
            });

            // Get position size from config
            if (!timeframeConfig.PositionSizes.TryGetValue(epic, out var positionSize))
            {
                _logger.LogWarning("No position size configured for {Epic} in HOUR timeframe, skipping trade", epic);
                return;
            }

            // Create a dummy ML ensemble prediction for backward compatibility
            var mlPrediction = new MLEnsemblePrediction
            {
                ShouldTrade = true,
                EnsembleConfidence = mfePrediction.ConfidenceScore,
                ModelsAgreeCount = 1,
                RfPrediction = true,
                RfConfidence = mfePrediction.ConfidenceScore,
                XgbPrediction = true,
                XgbConfidence = mfePrediction.ConfidenceScore,
                NnPrediction = true,
                NnConfidence = mfePrediction.ConfidenceScore,
                ModelAvailable = true,
                ModelVersion = "mfe_hour_neural_network"
            };

            // Place the trade
            await PlaceLiveTradeAsync(
                epic,
                resolution,
                direction,
                latestCandle.ClosePrice,
                entryReason,
                null, // No stop loss from strategy
                null, // No take profit from strategy
                ema9[latestCandle.Timestamp],
                ema21[latestCandle.Timestamp],
                ema50[latestCandle.Timestamp],
                rsi[latestCandle.Timestamp],
                entryAtr,
                bbUpper,
                bbLower,
                bbWidth,
                macdValue,
                macdSignal,
                adxValue,
                latestCandle.Volume,
                null,
                null,
                mlPrediction,
                positionSize,
                timeframeConfig.BacktestRunId,
                timeframeConfig.StrategyId,
                hubContext);

            _logger.LogInformation("MFE HOUR trade placed: {Direction} {Epic} @ {Price} (Expected MFE: ${Mfe})",
                direction, epic, latestCandle.ClosePrice, mfePrediction.ExpectedMfeDollars);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error during MFE HOUR prediction or trade placement");
            await BroadcastEvent(hubContext, epic, resolution, "ERROR", $"Error: {ex.Message}", new { errorMessage = ex.Message });
            await _emailService.SendCriticalErrorNotificationAsync(
                "Error During MFE HOUR Entry Decision",
                ex.Message,
                "LiveTradingService.CheckEntrySignalMFE",
                ex.StackTrace,
                $"Epic: {epic}, Resolution: HOUR");
        }
    }

    private async Task CheckExitSignal(
        string epic,
        string resolution,
        HistoricalCandle latestCandle,
        List<HistoricalCandle> candles,
        Dictionary<DateTime, decimal> ema9,
        Dictionary<DateTime, decimal> ema21,
        Dictionary<DateTime, decimal> ema50,
        Dictionary<DateTime, decimal> rsi,
        Dictionary<DateTime, decimal> adx,
        Trade openTrade,
        IStrategy strategy,
        TradingAnalysisHub hubContext,
        IIndicatorService indicatorService)
    {
        var candleIndex = candles.Count - 1;
        var previousCandle = candleIndex > 0 ? candles[candleIndex - 1] : null;
        var historicalCandles = candles.Skip(Math.Max(0, candles.Count - 50)).ToList();
        var adxValue = adx.ContainsKey(latestCandle.Timestamp) ? adx[latestCandle.Timestamp] : 0;

        var currentPosition = new BacktestPosition
        {
            Direction = openTrade.Direction,
            EntryTime = openTrade.EntryTime,
            EntryPrice = openTrade.EntryPrice,
            Size = openTrade.Size,
            StopLoss = null,
            TakeProfit = null
        };

        var context = new StrategyContext
        {
            CurrentCandle = latestCandle,
            PreviousCandle = previousCandle,
            Ema9 = ema9[latestCandle.Timestamp],
            Ema21 = ema21[latestCandle.Timestamp],
            Ema50 = ema50[latestCandle.Timestamp],
            Rsi = rsi[latestCandle.Timestamp],
            Adx = adxValue,
            CurrentPosition = currentPosition,
            CandleIndex = candleIndex,
            HistoricalCandles = historicalCandles
        };

        var exitSignal = strategy.CheckExit(context);

        if (exitSignal == null)
        {
            _logger.LogDebug("No exit signal for {Epic} {Resolution}", epic, resolution);
            return;
        }

        _logger.LogInformation("Exit signal detected: {Reason}", exitSignal.Reason);

        // Calculate all exit indicators for ML exit prediction training
        var atr = indicatorService.CalculateATR(candles, 14);
        var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
        var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);

        decimal? exitAtr = atr.ContainsKey(latestCandle.Timestamp) ? atr[latestCandle.Timestamp] : null;
        decimal? exitBbUpper = null, exitBbMiddle = null, exitBbLower = null, exitBbWidth = null;
        if (bb.ContainsKey(latestCandle.Timestamp))
        {
            exitBbUpper = bb[latestCandle.Timestamp].Upper;
            exitBbMiddle = bb[latestCandle.Timestamp].Middle;
            exitBbLower = bb[latestCandle.Timestamp].Lower;
            exitBbWidth = exitBbUpper - exitBbLower;
        }

        decimal? exitMacd = null, exitMacdSignal = null, exitMacdHistogram = null;
        if (macd.ContainsKey(latestCandle.Timestamp))
        {
            exitMacd = macd[latestCandle.Timestamp].MACD;
            exitMacdSignal = macd[latestCandle.Timestamp].Signal;
            exitMacdHistogram = macd[latestCandle.Timestamp].Histogram;
        }

        decimal? exitAdx = adx.ContainsKey(latestCandle.Timestamp) ? adx[latestCandle.Timestamp] : null;

        // Close the trade
        await CloseLiveTradeAsync(
            openTrade.TradeId,
            openTrade.CapitalDealId!,
            epic,
            resolution,
            latestCandle.ClosePrice,
            exitSignal.Reason!,
            context.Ema9,
            context.Ema21,
            context.Ema50,
            context.Rsi,
            exitAtr,
            exitBbUpper,
            exitBbMiddle,
            exitBbLower,
            exitBbWidth,
            exitMacd,
            exitMacdSignal,
            exitMacdHistogram,
            exitAdx,
            hubContext);

        _logger.LogInformation("Trade closed: {DealId} - {Reason}", openTrade.CapitalDealId, exitSignal.Reason);
    }

    private async Task<Trade?> GetOpenTradeForEpicAndResolutionAsync(string epic, string resolution)
    {
        using var connection = new SqlConnection(_connectionString);

        var trade = await connection.QueryFirstOrDefaultAsync<Trade>(
            @"SELECT trade_id AS TradeId, capital_deal_id AS CapitalDealId, direction AS Direction,
                     entry_price AS EntryPrice, entry_time AS EntryTime, size AS Size
              FROM trades
              WHERE instrument = @Epic AND timeframe = @Resolution AND status = 'OPEN'",
            new { Epic = epic, Resolution = resolution });

        return trade;
    }

    private async Task PlaceLiveTradeAsync(string epic, string resolution, string direction, decimal currentPrice,
        string entryReason, decimal? stopLoss, decimal? takeProfit,
        decimal entryEma9, decimal entryEma21, decimal entryEma50, decimal entryRsi,
        decimal? entryAtr, decimal? entryBbUpper, decimal? entryBbLower, decimal? entryBbWidth,
        decimal? entryMacd, decimal? entryMacdSignal, decimal? entryAdx,
        decimal? entryVolume, decimal? entryVolumeSma, decimal? entryVolumeRatio,
        MLEnsemblePrediction mlPrediction, decimal positionSize, int? backtestRunId, int strategyId,
        TradingAnalysisHub hubContext)
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

            _logger.LogInformation("Placing LIVE {Direction} trade for {Epic} at {Price} with size {Size}",
                direction, epic, currentPrice, positionSize);

            // Create position via Capital.com API
            var response = await capitalComService.CreatePositionAsync(
                epic,
                direction,
                positionSize,
                stopLevel: stopLoss,
                profitLevel: takeProfit);

            if (string.IsNullOrEmpty(response.DealReference))
            {
                _logger.LogError("Failed to create position - no deal reference");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Failed to Create Position",
                    "Position creation returned no deal reference from Capital.com",
                    "LiveTradingService",
                    null,
                    $"Epic: {epic}, Direction: {direction}, Size: {positionSize}, Entry Price: {currentPrice}");
                return;
            }

            _logger.LogInformation("Position created: DealReference={DealRef}", response.DealReference);

            // Wait for confirmation
            await Task.Delay(2000);

            var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);

            if (confirmation.DealStatus != "ACCEPTED")
            {
                _logger.LogError("Position was not accepted: {Status}", confirmation.DealStatus);
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Position Not Accepted",
                    $"Capital.com rejected the position with status: {confirmation.DealStatus}",
                    "LiveTradingService",
                    null,
                    $"Epic: {epic}, Direction: {direction}, Size: {positionSize}, DealReference: {response.DealReference}");
                return;
            }

            var workingOrderId = confirmation.DealId ?? confirmation.AffectedDeals?.FirstOrDefault()?.DealId;

            if (string.IsNullOrEmpty(workingOrderId))
            {
                _logger.LogError("No dealId in confirmation");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Missing Deal ID",
                    "Position confirmation did not contain a deal ID",
                    "LiveTradingService",
                    null,
                    $"Epic: {epic}, Direction: {direction}, DealReference: {response.DealReference}, DealStatus: {confirmation.DealStatus}");
                return;
            }

            _logger.LogInformation("Position confirmed - WorkingOrderId={WorkingOrderId}, Epic={Epic}, Direction={Direction}, Entry={EntryPrice}",
                workingOrderId, epic, direction, confirmation.Level);

            // CRITICAL: Wait for position to be fully created, then get the ACTUAL dealId from Capital.com
            // The confirmation.DealId is the working order ID, not the actual position dealId
            await Task.Delay(1000);

            var allPositions = await capitalComService.GetAllPositionsAsync();

            // First try to match by workingOrderId (most reliable)
            var actualPosition = allPositions.Positions.FirstOrDefault(p =>
                p.WorkingOrderId.Equals(workingOrderId, StringComparison.OrdinalIgnoreCase));

            // Fallback: match by Epic and Direction if workingOrderId doesn't match
            if (actualPosition == null)
            {
                actualPosition = allPositions.Positions.FirstOrDefault(p =>
                    p.Epic.Equals(epic, StringComparison.OrdinalIgnoreCase) &&
                    p.Direction.Equals(direction, StringComparison.OrdinalIgnoreCase));
            }

            if (actualPosition == null)
            {
                _logger.LogError("Could not find the opened position on Capital.com for {Epic}, WorkingOrderId={WorkingOrderId}",
                    epic, workingOrderId);
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Position Not Found",
                    "Position was accepted but not found on Capital.com",
                    "LiveTradingService",
                    null,
                    $"Epic: {epic}, Direction: {direction}, WorkingOrderId: {workingOrderId}");
                return;
            }

            var dealId = actualPosition.DealId;

            _logger.LogInformation("Found actual position - DealId={ActualDealId}, WorkingOrderId={WorkingOrderId}",
                dealId, workingOrderId);

            _logger.LogInformation("LIVE Trade CONFIRMED: DealId={DealId}, Entry={Entry}, Reason={Reason}",
                dealId, confirmation.Level, entryReason);

            // Save trade to trades table with all indicators
            var entryLevel = confirmation.Level != 0 ? confirmation.Level : currentPrice;
            var tradeId = await SaveTradeToDatabase(dealId, epic, resolution, direction, entryLevel, positionSize,
                entryReason, entryEma9, entryEma21, entryEma50, entryRsi,
                entryAtr, entryBbUpper, entryBbLower, entryBbWidth,
                entryMacd, entryMacdSignal, entryAdx,
                entryVolume, entryVolumeSma, entryVolumeRatio,
                mlPrediction);

            _logger.LogInformation("LIVE trade saved: TradeId={TradeId}, Reason={Reason}",
                tradeId, entryReason);

            // Broadcast: Trade placed
            await BroadcastEvent(hubContext, epic, resolution, "TRADE_PLACED", $"{direction} trade placed - Entry: {entryLevel:F2}, Size: {positionSize}", new
            {
                tradeId,
                direction,
                entryPrice = entryLevel,
                size = positionSize,
                stopLoss,
                takeProfit
            });

            // Email notifications disabled - See market close summary instead
            // await _emailService.SendTradeEntryNotificationAsync(
            //     epic, direction, entryLevel, positionSize, entryReason, dealId,
            //     stopLoss, takeProfit, entryEma9, entryEma21, entryEma50, entryRsi);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error placing live trade");
            await BroadcastEvent(hubContext, epic, resolution, "ERROR", $"Error placing trade: {ex.Message}", new { errorMessage = ex.Message });
            await _emailService.SendCriticalErrorNotificationAsync(
                "Exception During Trade Entry",
                ex.Message,
                "LiveTradingService",
                ex.StackTrace,
                $"Epic: {epic}, Direction: {direction}, Size: {positionSize}, Entry Price: {currentPrice}");
        }
    }

    private async Task<long> SaveTradeToDatabase(string dealId, string epic, string resolution, string direction,
        decimal entryPrice, decimal size, string entryReason,
        decimal entryEma9, decimal entryEma21, decimal entryEma50, decimal entryRsi,
        decimal? entryAtr, decimal? entryBbUpper, decimal? entryBbLower, decimal? entryBbWidth,
        decimal? entryMacd, decimal? entryMacdSignal, decimal? entryAdx,
        decimal? entryVolume, decimal? entryVolumeSma, decimal? entryVolumeRatio,
        MLEnsemblePrediction mlPrediction)
    {
        using var connection = new SqlConnection(_connectionString);

        // Calculate derived indicators
        var entryBbMiddle = entryBbUpper.HasValue && entryBbLower.HasValue
            ? (entryBbUpper.Value + entryBbLower.Value) / 2
            : (decimal?)null;

        var entryMacdHistogram = entryMacd.HasValue && entryMacdSignal.HasValue
            ? entryMacd.Value - entryMacdSignal.Value
            : (decimal?)null;

        var sql = @"
            INSERT INTO trades (user_id, bot_id, tradingview_trade_id, capital_deal_id, instrument, timeframe, direction,
                               entry_price, entry_time, entry_reason, size, status,
                               entry_ema9, entry_ema21, entry_ema50, entry_rsi,
                               entry_atr, entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
                               entry_macd, entry_macd_signal, entry_macd_histogram, entry_adx,
                               entry_volume, entry_volume_sma, entry_volume_ratio,
                               rsi_value, ml_approved, ml_confidence, ml_model_version,
                               created_at)
            VALUES (1, 1, @TradingViewTradeId, @DealId, @Instrument, @Timeframe, @Direction,
                   @EntryPrice, @EntryTime, @EntryReason, @Size, 'OPEN',
                   @EntryEma9, @EntryEma21, @EntryEma50, @EntryRsi,
                   @EntryAtr, @EntryBbUpper, @EntryBbMiddle, @EntryBbLower, @EntryBbWidth,
                   @EntryMacd, @EntryMacdSignal, @EntryMacdHistogram, @EntryAdx,
                   @EntryVolume, @EntryVolumeSma, @EntryVolumeRatio,
                   @RsiValue, @MlApproved, @MlConfidence, @MlModelVersion,
                   GETUTCDATE());
            SELECT CAST(SCOPE_IDENTITY() as bigint);";

        var tradeId = await connection.ExecuteScalarAsync<long>(sql, new
        {
            TradingViewTradeId = $"LIVE_{dealId}", // Generate unique ID for live trades
            DealId = dealId,
            Instrument = epic,
            Timeframe = resolution,
            Direction = direction,
            EntryPrice = entryPrice,
            EntryTime = DateTime.UtcNow,
            EntryReason = entryReason,
            Size = size,
            EntryEma9 = entryEma9,
            EntryEma21 = entryEma21,
            EntryEma50 = entryEma50,
            EntryRsi = entryRsi,
            EntryAtr = entryAtr,
            EntryBbUpper = entryBbUpper,
            EntryBbMiddle = entryBbMiddle,
            EntryBbLower = entryBbLower,
            EntryBbWidth = entryBbWidth,
            EntryMacd = entryMacd,
            EntryMacdSignal = entryMacdSignal,
            EntryMacdHistogram = entryMacdHistogram,
            EntryAdx = entryAdx,
            EntryVolume = entryVolume,
            EntryVolumeSma = entryVolumeSma,
            EntryVolumeRatio = entryVolumeRatio,
            RsiValue = entryRsi, // Legacy field, same as entry_rsi
            MlApproved = mlPrediction.ShouldTrade,
            MlConfidence = mlPrediction.EnsembleConfidence,
            MlModelVersion = mlPrediction.ModelVersion
        });

        return tradeId;
    }

    private async Task CloseLiveTradeAsync(long tradeId, string capitalDealId, string epic, string resolution,
        decimal exitPrice, string exitReason, decimal exitEma9, decimal exitEma21, decimal exitEma50, decimal exitRsi,
        decimal? exitAtr, decimal? exitBbUpper, decimal? exitBbMiddle, decimal? exitBbLower, decimal? exitBbWidth,
        decimal? exitMacd, decimal? exitMacdSignal, decimal? exitMacdHistogram, decimal? exitAdx,
        TradingAnalysisHub hubContext)
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

            _logger.LogInformation("Closing LIVE trade {TradeId} for {Epic} - Reason: {Reason}", tradeId, epic, exitReason);

            // Get current P/L from Capital.com BEFORE closing
            var allPositions = await capitalComService.GetAllPositionsAsync();
            var position = allPositions.Positions.FirstOrDefault(p =>
                p.DealId.Equals(capitalDealId, StringComparison.OrdinalIgnoreCase));

            decimal profitLoss = 0;
            if (position != null)
            {
                profitLoss = position.Upl ?? 0;
                _logger.LogInformation("Position P/L from Capital.com: DealId={DealId}, P/L={ProfitLoss}",
                    capitalDealId, profitLoss);
            }
            else
            {
                _logger.LogWarning("Could not find position on Capital.com before closing: DealId={DealId}", capitalDealId);
            }

            // Close the position on Capital.com
            var response = await capitalComService.ClosePositionAsync(capitalDealId);
            _logger.LogInformation("Position close initiated - DealReference: {DealReference}", response.DealReference);

            await Task.Delay(2000);

            var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);
            _logger.LogInformation("Position closure confirmed - Status: {Status}, Exit: {Level}", confirmation.DealStatus, confirmation.Level);

            if (confirmation.DealStatus != "ACCEPTED")
            {
                _logger.LogError("Position closure was not accepted: {Status}", confirmation.DealStatus);
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Position Closure Not Accepted",
                    $"Capital.com rejected position closure with status: {confirmation.DealStatus}",
                    "LiveTradingService",
                    null,
                    $"Epic: {epic}, TradeId: {tradeId}, DealId: {capitalDealId}, Exit Reason: {exitReason}");
                return;
            }

            var finalExitPrice = confirmation.Level != 0 ? confirmation.Level : exitPrice;
            var exitTime = DateTime.UtcNow;

            using var connection = new SqlConnection(_connectionString);

            var tradeInfo = await connection.QueryFirstOrDefaultAsync<(decimal entryPrice, decimal size, string direction, DateTime entryTime)?>(
                "SELECT entry_price, size, direction, entry_time FROM trades WHERE trade_id = @TradeId",
                new { TradeId = tradeId });

            if (tradeInfo == null)
            {
                _logger.LogWarning("Could not find trade {TradeId} for entry info", tradeId);
                return;
            }

            var (entryPrice, size, direction, entryTime) = tradeInfo.Value;
            decimal profitLossPercentage = entryPrice > 0 ? (profitLoss / (entryPrice * size)) * 100 : 0;

            _logger.LogInformation("Trade closed - P/L: {ProfitLoss}, P/L%: {ProfitLossPercentage}", profitLoss, profitLossPercentage);

            // Update trades table with exit details and exit indicators
            await connection.ExecuteAsync(
                @"UPDATE trades
                  SET exit_price = @ExitPrice, exit_time = @ExitTime, exit_reason = @ExitReason, status = 'CLOSED',
                      profit_loss = @ProfitLoss, profit_loss_percentage = @ProfitLossPercentage,
                      exit_rsi = @ExitRsi, exit_ema9 = @ExitEma9, exit_ema21 = @ExitEma21, exit_ema50 = @ExitEma50,
                      exit_atr = @ExitAtr, exit_bb_upper = @ExitBbUpper, exit_bb_middle = @ExitBbMiddle,
                      exit_bb_lower = @ExitBbLower, exit_bb_width = @ExitBbWidth,
                      exit_macd = @ExitMacd, exit_macd_signal = @ExitMacdSignal, exit_macd_histogram = @ExitMacdHistogram,
                      exit_adx = @ExitAdx,
                      updated_at = GETUTCDATE()
                  WHERE trade_id = @TradeId",
                new
                {
                    TradeId = tradeId,
                    ExitPrice = finalExitPrice,
                    ExitTime = exitTime,
                    ExitReason = exitReason,
                    ProfitLoss = profitLoss,
                    ProfitLossPercentage = profitLossPercentage,
                    ExitRsi = exitRsi,
                    ExitEma9 = exitEma9,
                    ExitEma21 = exitEma21,
                    ExitEma50 = exitEma50,
                    ExitAtr = exitAtr,
                    ExitBbUpper = exitBbUpper,
                    ExitBbMiddle = exitBbMiddle,
                    ExitBbLower = exitBbLower,
                    ExitBbWidth = exitBbWidth,
                    ExitMacd = exitMacd,
                    ExitMacdSignal = exitMacdSignal,
                    ExitMacdHistogram = exitMacdHistogram,
                    ExitAdx = exitAdx
                });

            _logger.LogInformation("LIVE trade {TradeId} closed successfully", tradeId);

            // Broadcast: Trade closed
            await BroadcastEvent(hubContext, epic, resolution, "TRADE_CLOSED", $"Trade closed - P/L: {profitLoss:F2} ({profitLossPercentage:F2}%)", new
            {
                tradeId,
                entryPrice,
                exitPrice = finalExitPrice,
                profitLoss,
                profitLossPercentage
            });

            // Broadcast trade-closed event to frontend via SSE for P/L recalculation
            await _tradeEventHub.BroadcastTradeClosedAsync(tradeId, epic, profitLoss);

            // Email notifications disabled - See market close summary instead
            // await _emailService.SendTradeExitNotificationAsync(
            //     epic, direction, entryPrice, finalExitPrice, size, exitReason,
            //     profitLoss, profitLossPercentage, exitEma9, exitEma21, exitEma50, exitRsi,
            //     entryTime, exitTime);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error closing live trade");
            await BroadcastEvent(hubContext, epic, resolution, "ERROR", $"Error closing trade: {ex.Message}", new { tradeId, errorMessage = ex.Message });
            await _emailService.SendCriticalErrorNotificationAsync(
                "Exception During Trade Exit",
                ex.Message,
                "LiveTradingService",
                ex.StackTrace,
                $"Epic: {epic}, TradeId: {tradeId}, DealId: {capitalDealId}, Exit Reason: {exitReason}");
        }
    }

    private IStrategy GetStrategyInstance(IServiceScope scope, int strategyId, string epic)
    {
        var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

        return strategyId switch
        {
            5 => new Strategies.NaturalGasTunnelStrategy(
                scope.ServiceProvider.GetRequiredService<ILogger<Strategies.NaturalGasTunnelStrategy>>(),
                indicatorService),
            8 => new Strategies.EightBallinLongOnlyStrategy(
                scope.ServiceProvider.GetRequiredService<ILogger<Strategies.EightBallinLongOnlyStrategy>>(),
                epic),
            11 => new Strategies.NaturalGasTunnelV5Strategy(
                scope.ServiceProvider.GetRequiredService<ILogger<Strategies.NaturalGasTunnelV5Strategy>>(),
                indicatorService),
            12 => new Strategies.NaturalGasTunnelV6PureHedgeStrategy(
                scope.ServiceProvider.GetRequiredService<ILogger<Strategies.NaturalGasTunnelV6PureHedgeStrategy>>(),
                indicatorService),
            _ => null!
        };
    }

    private async Task BroadcastEvent(TradingAnalysisHub hubContext, string epic, string resolution,
        string eventType, string message, object? details)
    {
        try
        {
            // Convert anonymous object details to AnalysisEventDetails if provided
            AnalysisEventDetails? eventDetails = null;
            if (details != null)
            {
                // Create from anonymous type properties
                var detailsType = details.GetType();
                eventDetails = new AnalysisEventDetails();

                foreach (var prop in detailsType.GetProperties())
                {
                    var value = prop.GetValue(details);
                    switch (prop.Name)
                    {
                        case "signalType":
                            eventDetails.SignalType = value?.ToString();
                            break;
                        case "signalReason":
                            eventDetails.SignalReason = value?.ToString();
                            break;
                        case "mlConfidence":
                            eventDetails.MlConfidence = Convert.ToDouble(value);
                            break;
                        case "mlModels":
                            eventDetails.MlModels = value as List<MlModelPrediction>;
                            break;
                        case "tradeId":
                            eventDetails.TradeId = Convert.ToInt64(value);
                            break;
                        case "entryPrice":
                            eventDetails.EntryPrice = Convert.ToDecimal(value);
                            break;
                        case "exitPrice":
                            eventDetails.ExitPrice = Convert.ToDecimal(value);
                            break;
                        case "profitLoss":
                            eventDetails.ProfitLoss = Convert.ToDecimal(value);
                            break;
                        case "indicators":
                            eventDetails.Indicators = value as Dictionary<string, decimal>;
                            break;
                        case "errorMessage":
                            eventDetails.ErrorMessage = value?.ToString();
                            break;
                    }
                }
            }

            var analysisEvent = new AnalysisEvent
            {
                Timestamp = DateTime.UtcNow,
                EventType = eventType,
                Instrument = epic,
                Resolution = resolution,
                Message = message,
                Details = eventDetails
            };

            await hubContext.BroadcastEventAsync(analysisEvent);
            _logger.LogDebug("[TradingAnalysisHub] Broadcasted {EventType} event: {Message}", eventType, message);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error broadcasting event to TradingAnalysisHub");
        }
    }
}
