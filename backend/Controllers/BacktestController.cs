using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Data.SqlClient;
using Dapper;
using TradeLab.Core.DTOs;
using TradeLab.Core.Interfaces;
using TradeLab.Services;
using TradeLab.Strategies;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class BacktestController : ControllerBase
{
    private readonly IBacktestEngine _backtestEngine;
    private readonly IMarketDataService _marketDataService;
    private readonly CapitalComService _capitalComService;
    private readonly ILogger<BacktestController> _logger;
    private readonly IConfiguration _configuration;
    private readonly CandleBroadcastService _candleBroadcastService;

    public BacktestController(
        IBacktestEngine backtestEngine,
        IMarketDataService marketDataService,
        CapitalComService capitalComService,
        ILogger<BacktestController> logger,
        IConfiguration configuration,
        CandleBroadcastService candleBroadcastService)
    {
        _backtestEngine = backtestEngine;
        _configuration = configuration;
        _marketDataService = marketDataService;
        _candleBroadcastService = candleBroadcastService;
        _capitalComService = capitalComService;
        _logger = logger;
    }

    [HttpPost("run")]
    public async Task<IActionResult> RunBacktest([FromBody] BacktestRunRequest request)
    {
        try
        {
            _logger.LogInformation("Backtest request received for user {UserId}, strategy {StrategyId}",
                request.UserId, request.StrategyId);

            // Get the appropriate strategy based on strategy_id
            var indicatorService = HttpContext.RequestServices.GetRequiredService<IIndicatorService>();
            IStrategy strategy;

            switch (request.StrategyId)
            {

                case 5: // NaturalGasTunnelStrategy
                    var tunnelLogger = HttpContext.RequestServices.GetRequiredService<ILogger<NaturalGasTunnelStrategy>>();
                    strategy = new NaturalGasTunnelStrategy(tunnelLogger, indicatorService);
                    _logger.LogInformation("Using NaturalGasTunnelStrategy (ID=5)");
                    break;

                case 8: // EightBallinLongOnlyStrategy
                    var eightBallinLogger = HttpContext.RequestServices.GetRequiredService<ILogger<EightBallinLongOnlyStrategy>>();
                    strategy = new EightBallinLongOnlyStrategy(eightBallinLogger, request.Epic);
                    _logger.LogInformation("Using EightBallinLongOnlyStrategy (ID=8) for epic={Epic}", request.Epic);
                    break;

                case 11: // NaturalGasTunnelV5Strategy - Auto Hedge
                    var tunnelV5Logger = HttpContext.RequestServices.GetRequiredService<ILogger<NaturalGasTunnelV5Strategy>>();
                    strategy = new NaturalGasTunnelV5Strategy(tunnelV5Logger, indicatorService);
                    _logger.LogInformation("Using NaturalGasTunnelV5Strategy (ID=11) - Auto Hedge");
                    break;

                case 12: // NaturalGasTunnelV6PureHedgeStrategy - Pure Hedge Only
                    var tunnelV6Logger = HttpContext.RequestServices.GetRequiredService<ILogger<NaturalGasTunnelV6PureHedgeStrategy>>();
                    strategy = new NaturalGasTunnelV6PureHedgeStrategy(tunnelV6Logger, indicatorService);
                    _logger.LogInformation("Using NaturalGasTunnelV6PureHedgeStrategy (ID=12) - Pure Hedge Only");
                    break;

                case 13: // NaturalGasTunnelDataCollectorStrategy - Data Collection for ML Training
                    var dataCollectorLogger = HttpContext.RequestServices.GetRequiredService<ILogger<NaturalGasTunnelDataCollectorStrategy>>();
                    var snapshotCollector = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new NaturalGasTunnelDataCollectorStrategy(dataCollectorLogger, indicatorService, snapshotCollector);
                    _logger.LogInformation("Using NaturalGasTunnelDataCollectorStrategy (ID=13) - DATA COLLECTION ONLY");
                    break;

                case 14: // NaturalGasTunnelWithMlExitStrategy - ML Exit Prediction
                    var mlExitLogger = HttpContext.RequestServices.GetRequiredService<ILogger<NaturalGasTunnelWithMlExitStrategy>>();
                    var mlService = HttpContext.RequestServices.GetRequiredService<MLPredictionService>();
                    strategy = new NaturalGasTunnelWithMlExitStrategy(mlExitLogger, indicatorService, mlService, request.UseMlExitPrediction, request.UseMlReversalPrediction);

                    var mlFeatures = new List<string>();
                    if (request.UseMlExitPrediction) mlFeatures.Add("EXIT PREDICTION");
                    if (request.UseMlReversalPrediction) mlFeatures.Add("PROFIT REVERSAL");
                    var mlStatus = mlFeatures.Count > 0 ? string.Join(" + ", mlFeatures) + " ENABLED" : "DISABLED";

                    _logger.LogInformation("Using NaturalGasTunnelWithMlExitStrategy (ID=14) - ML {Status}", mlStatus);
                    break;

                case 15: // RsiOversoldLongStrategy - ML Training Data
                    var rsiOversoldLogger = HttpContext.RequestServices.GetRequiredService<ILogger<RsiOversoldLongStrategy>>();
                    strategy = new RsiOversoldLongStrategy(rsiOversoldLogger, indicatorService);
                    _logger.LogInformation("Using RsiOversoldLongStrategy (ID=15) - ML Training Data");
                    break;

                case 16: // RsiOverboughtShortStrategy - ML Training Data
                    var rsiOverboughtLogger = HttpContext.RequestServices.GetRequiredService<ILogger<RsiOverboughtShortStrategy>>();
                    strategy = new RsiOverboughtShortStrategy(rsiOverboughtLogger, indicatorService);
                    _logger.LogInformation("Using RsiOverboughtShortStrategy (ID=16) - ML Training Data");
                    break;

                case 17: // Ema21BounceLongStrategy - ML Training Data
                    var ema21BounceLogger = HttpContext.RequestServices.GetRequiredService<ILogger<Ema21BounceLongStrategy>>();
                    var snapshotCollector17 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new Ema21BounceLongStrategy(ema21BounceLogger, indicatorService, snapshotCollector17);
                    _logger.LogInformation("Using Ema21BounceLongStrategy (ID=17) - ML Training Data with Snapshots");
                    break;

                case 18: // Ema21RejectionShortStrategy - ML Training Data
                    var ema21RejectionLogger = HttpContext.RequestServices.GetRequiredService<ILogger<Ema21RejectionShortStrategy>>();
                    var snapshotCollector18 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new Ema21RejectionShortStrategy(ema21RejectionLogger, indicatorService, snapshotCollector18);
                    _logger.LogInformation("Using Ema21RejectionShortStrategy (ID=18) - ML Training Data with Snapshots");
                    break;

                case 19: // Ema9BounceLongStrategy - ML Training Data
                    var ema9BounceLogger = HttpContext.RequestServices.GetRequiredService<ILogger<Ema9BounceLongStrategy>>();
                    var snapshotCollector19 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new Ema9BounceLongStrategy(ema9BounceLogger, indicatorService, snapshotCollector19);
                    _logger.LogInformation("Using Ema9BounceLongStrategy (ID=19) - ML Training Data with Snapshots");
                    break;

                case 20: // Ema9RejectionShortStrategy - ML Training Data
                    var ema9RejectionLogger = HttpContext.RequestServices.GetRequiredService<ILogger<Ema9RejectionShortStrategy>>();
                    var snapshotCollector20 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new Ema9RejectionShortStrategy(ema9RejectionLogger, indicatorService, snapshotCollector20);
                    _logger.LogInformation("Using Ema9RejectionShortStrategy (ID=20) - ML Training Data with Snapshots");
                    break;

                case 21: // Ema50BounceLongStrategy - ML Training Data
                    var ema50BounceLogger = HttpContext.RequestServices.GetRequiredService<ILogger<Ema50BounceLongStrategy>>();
                    var snapshotCollector21 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new Ema50BounceLongStrategy(ema50BounceLogger, indicatorService, snapshotCollector21);
                    _logger.LogInformation("Using Ema50BounceLongStrategy (ID=21) - ML Training Data with Snapshots");
                    break;

                case 22: // Ema50RejectionShortStrategy - ML Training Data
                    var ema50RejectionLogger = HttpContext.RequestServices.GetRequiredService<ILogger<Ema50RejectionShortStrategy>>();
                    var snapshotCollector22 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();
                    strategy = new Ema50RejectionShortStrategy(ema50RejectionLogger, indicatorService, snapshotCollector22);
                    _logger.LogInformation("Using Ema50RejectionShortStrategy (ID=22) - ML Training Data with Snapshots");
                    break;

                case 23: // UnifiedMLStrategy - Matches live trading exactly (TradingDecisionService + PositionMonitorService)
                    var unifiedLogger = HttpContext.RequestServices.GetRequiredService<ILogger<UnifiedMLStrategy>>();
                    var unifiedMlService = HttpContext.RequestServices.GetRequiredService<MLPredictionService>();
                    var configuration = HttpContext.RequestServices.GetRequiredService<IConfiguration>();
                    var snapshotCollector23 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();

                    strategy = new UnifiedMLStrategy(
                        unifiedLogger,
                        indicatorService,
                        unifiedMlService,
                        configuration,
                        snapshotCollector23
                    );

                    _logger.LogInformation("Using UnifiedMLStrategy (ID=23) - H1 MFE Entry + EMA Filter + Emergency SL (1.5%) + MFE Flip Exit + Dynamic Stops");
                    break;

                case 24: // UnifiedMLStrategy15Min - Same as 23 but with M15 entries, H1 MFE exit
                    var unified15MinLogger = HttpContext.RequestServices.GetRequiredService<ILogger<UnifiedMLStrategy15Min>>();
                    var unified15MinMlService = HttpContext.RequestServices.GetRequiredService<MLPredictionService>();
                    var configuration15Min = HttpContext.RequestServices.GetRequiredService<IConfiguration>();
                    var snapshotCollector24 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();

                    strategy = new UnifiedMLStrategy15Min(
                        unified15MinLogger,
                        indicatorService,
                        unified15MinMlService,
                        configuration15Min,
                        snapshotCollector24
                    );

                    _logger.LogInformation("Using UnifiedMLStrategy15Min (ID=24) - M15 Entries + H1 MFE Exit + Emergency SL + Dynamic Stops");
                    break;

                case 25: // UnifiedMLStrategyH1MfeMl - Pure ML-driven H1 strategy (no filter rules)
                    var unifiedH1MfeMlLogger = HttpContext.RequestServices.GetRequiredService<ILogger<UnifiedMLStrategyH1MfeMl>>();
                    var unifiedH1MfeMlMlService = HttpContext.RequestServices.GetRequiredService<MLPredictionService>();
                    var configurationH1MfeMl = HttpContext.RequestServices.GetRequiredService<IConfiguration>();
                    var snapshotCollector25 = HttpContext.RequestServices.GetRequiredService<ISnapshotDataCollector>();

                    strategy = new UnifiedMLStrategyH1MfeMl(
                        unifiedH1MfeMlLogger,
                        indicatorService,
                        unifiedH1MfeMlMlService,
                        configurationH1MfeMl,
                        snapshotCollector25
                    );

                    _logger.LogInformation("Using UnifiedMLStrategyH1MfeMl (ID=25) - Pure ML H1 MFE Entry (No Filters) + Emergency SL + MFE Flip Exit + Dynamic Stops");
                    break;

                default:
                    return BadRequest(new
                    {
                        success = false,
                        message = $"Unknown strategy_id: {request.StrategyId}. Supported strategies: 5 (NaturalGasTunnel), 8 (EightBallinLongOnly), 11 (NaturalGasTunnelV5-AutoHedge), 12 (NaturalGasTunnelV6-PureHedge), 13 (NaturalGasTunnelDataCollector), 14 (NaturalGasTunnelWithMlExit), 15 (RsiOversoldLong), 16 (RsiOverboughtShort), 17 (Ema21BounceLong), 18 (Ema21RejectionShort), 19 (Ema9BounceLong), 20 (Ema9RejectionShort), 21 (Ema50BounceLong), 22 (Ema50RejectionShort), 23 (UnifiedMLStrategy), 24 (UnifiedMLStrategy15Min), 25 (UnifiedMLStrategyH1MfeMl)"
                    });
            }

            var result = await _backtestEngine.RunBacktestAsync(request, strategy);

            return Ok(new
            {
                success = true,
                data = result
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error running backtest");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [HttpPost("fetch-historical-data")]
    public async Task<IActionResult> FetchHistoricalData([FromBody] FetchHistoricalDataRequest request)
    {
        try
        {
            _logger.LogInformation("Fetching historical data for {Epic} from {From} to {To}",
                request.Epic, request.FromDate, request.ToDate);

            // Get Capital.com session tokens
            var tokens = await _capitalComService.AuthenticateAndGetTokensAsync(request.UserId);

            if (tokens == null)
            {
                return BadRequest(new { success = false, message = "Failed to authenticate with Capital.com. Please check user credentials." });
            }

            // Fetch and store data
            await _marketDataService.FetchAndStoreHistoricalDataAsync(
                request.Epic,
                request.Resolution,
                request.FromDate,
                request.ToDate,
                tokens.Value.cst,
                tokens.Value.securityToken);

            // Get count of stored candles
            var candles = await _marketDataService.GetHistoricalCandlesAsync(
                request.Epic, request.Resolution, request.FromDate, request.ToDate);

            return Ok(new
            {
                success = true,
                message = $"Fetched and stored {candles.Count} candles",
                data = new
                {
                    epic = request.Epic,
                    resolution = request.Resolution,
                    from = request.FromDate,
                    to = request.ToDate,
                    candlesStored = candles.Count
                }
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching historical data");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [HttpGet("recent-candles")]
    public async Task<IActionResult> GetRecentCandles([FromQuery] string epic, [FromQuery] string resolution)
    {
        try
        {
            if (string.IsNullOrEmpty(epic) || string.IsNullOrEmpty(resolution))
            {
                return BadRequest(new { success = false, message = "Epic and resolution are required" });
            }

            using var connection = new SqlConnection(_configuration.GetConnectionString("TradingDatabase"));

            var candles = await connection.QueryAsync<dynamic>(@"
                SELECT TOP 500
                    candle_id,
                    epic,
                    resolution,
                    timestamp,
                    open_price,
                    high_price,
                    low_price,
                    close_price,
                    volume,
                    created_at
                FROM historical_candles
                WHERE epic = @Epic AND resolution = @Resolution
                ORDER BY timestamp DESC",
                new { Epic = epic, Resolution = resolution });

            return Ok(new
            {
                success = true,
                data = candles.ToList()
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching recent candles");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [HttpGet("all-candles")]
    public async Task<IActionResult> GetAllCandles([FromQuery] string epic, [FromQuery] string resolution)
    {
        try
        {
            if (string.IsNullOrEmpty(epic) || string.IsNullOrEmpty(resolution))
            {
                return BadRequest(new { success = false, message = "Epic and resolution are required" });
            }

            using var connection = new SqlConnection(_configuration.GetConnectionString("TradingDatabase"));

            var candles = await connection.QueryAsync<dynamic>(@"
                SELECT
                    candle_id,
                    epic,
                    resolution,
                    timestamp,
                    open_price,
                    high_price,
                    low_price,
                    close_price,
                    volume,
                    created_at
                FROM historical_candles
                WHERE epic = @Epic AND resolution = @Resolution
                ORDER BY timestamp ASC",
                new { Epic = epic, Resolution = resolution });

            return Ok(new
            {
                success = true,
                data = candles.ToList()
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching all candles");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [AllowAnonymous]
    [HttpGet("candle-stream")]
    public async Task GetCandleStream([FromQuery] string epic, [FromQuery] string resolution, [FromQuery] string? token = null)
    {
        if (!await ValidateSseTokenAsync(token))
        {
            Response.StatusCode = 401;
            await Response.WriteAsync("Unauthorized");
            return;
        }

        if (string.IsNullOrEmpty(epic) || string.IsNullOrEmpty(resolution))
        {
            Response.StatusCode = 400;
            await Response.WriteAsync("Epic and resolution are required");
            return;
        }

        Response.Headers.Append("Content-Type", "text/event-stream");
        Response.Headers.Append("Cache-Control", "no-cache");
        Response.Headers.Append("Connection", "keep-alive");
        Response.Headers.Append("Access-Control-Allow-Origin", "*");
        Response.Headers.Append("X-Accel-Buffering", "no"); // Disable nginx buffering

        _logger.LogInformation("SSE client connected for {Epic} {Resolution}", epic, resolution);

        var cancellationToken = HttpContext.RequestAborted;

        try
        {
            // Subscribe to candle updates
            var subscriberId = _candleBroadcastService.Subscribe(epic, resolution, async (candleJson) =>
            {
                try
                {
                    await Response.WriteAsync($"data: {candleJson}\n\n", cancellationToken);
                    await Response.Body.FlushAsync(cancellationToken);
                }
                catch (Exception ex)
                {
                    _logger.LogError(ex, "Error writing to SSE stream");
                }
            });

            // Send initial connection message
            await Response.WriteAsync($"data: {{\"status\":\"connected\",\"epic\":\"{epic}\",\"resolution\":\"{resolution}\"}}\n\n", cancellationToken);
            await Response.Body.FlushAsync(cancellationToken);

            // Keep connection alive with periodic heartbeats (every 15 seconds)
            while (!cancellationToken.IsCancellationRequested)
            {
                try
                {
                    await Task.Delay(TimeSpan.FromSeconds(15), cancellationToken);

                    // Send keepalive comment (SSE standard - comments don't trigger events)
                    await Response.WriteAsync(": keepalive\n\n", cancellationToken);
                    await Response.Body.FlushAsync(cancellationToken);

                    _logger.LogDebug("Sent keepalive for {Epic} {Resolution}", epic, resolution);
                }
                catch (TaskCanceledException)
                {
                    break;
                }
            }
        }
        catch (TaskCanceledException)
        {
            _logger.LogInformation("SSE client disconnected for {Epic} {Resolution}", epic, resolution);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in SSE stream for {Epic} {Resolution}", epic, resolution);
        }
    }

    [HttpGet("analyze-trades/{backtestId}")]
    public async Task<IActionResult> AnalyzeTrades(int backtestId)
    {
        try
        {
            using var connection = new SqlConnection(_configuration.GetConnectionString("TradingDatabase"));

            var trades = await connection.QueryAsync<dynamic>(@"
                SELECT
                    direction,
                    entry_reason,
                    exit_reason,
                    profit_loss,
                    profit_loss_percent,
                    entry_rsi,
                    entry_ema9,
                    entry_ema21,
                    entry_ema50,
                    max_profit_reached,
                    max_drawdown,
                    DATEDIFF(hour, entry_time, exit_time) as hold_hours,
                    ml_approved,
                    ml_confidence,
                    ml_model_version
                FROM backtest_trades
                WHERE backtest_id = @BacktestId
                ORDER BY trade_number",
                new { BacktestId = backtestId });

            // Exclude trades that ended due to backtest period ending (artificial exits)
            var tradeList = trades.Where(t => (string)t.exit_reason != "backtest_end").ToList();

            // Analyze by entry reason
            var byEntryReason = tradeList
                .GroupBy(t => (string)t.entry_reason)
                .Select(g => new {
                    entry_reason = g.Key,
                    count = g.Count(),
                    avg_profit = g.Average(t => (decimal)t.profit_loss),
                    total_profit = g.Sum(t => (decimal)t.profit_loss),
                    win_rate = g.Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count()
                });

            // Analyze by exit reason
            var byExitReason = tradeList
                .GroupBy(t => (string)t.exit_reason)
                .Select(g => new {
                    exit_reason = g.Key,
                    count = g.Count(),
                    avg_profit = g.Average(t => (decimal)t.profit_loss),
                    total_profit = g.Sum(t => (decimal)t.profit_loss),
                    win_rate = g.Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count()
                });

            // Analyze by direction
            var byDirection = tradeList
                .GroupBy(t => (string)t.direction)
                .Select(g => new {
                    direction = g.Key,
                    count = g.Count(),
                    avg_profit = g.Average(t => (decimal)t.profit_loss),
                    win_rate = g.Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count()
                });

            // Winners vs Losers analysis
            var winners = tradeList.Where(t => (decimal)t.profit_loss > 0).ToList();
            var losers = tradeList.Where(t => (decimal)t.profit_loss < 0).ToList();

            // Seasonality analysis - Get trades with entry dates (excluding backtest_end)
            var tradesWithDates = await connection.QueryAsync<dynamic>(@"
                SELECT
                    direction,
                    profit_loss,
                    exit_reason,
                    MONTH(entry_time) as entry_month,
                    DATENAME(month, entry_time) as month_name,
                    YEAR(entry_time) as entry_year
                FROM backtest_trades
                WHERE backtest_id = @BacktestId
                ORDER BY entry_time",
                new { BacktestId = backtestId });

            // Exclude trades that ended due to backtest period ending (artificial exits)
            var tradesWithDatesList = tradesWithDates.Where(t => (string)t.exit_reason != "backtest_end").ToList();

            // Analyze by month and direction
            var seasonalityAnalysis = tradesWithDatesList
                .GroupBy(t => new { Month = (int)t.entry_month, MonthName = (string)t.month_name })
                .Select(g => new {
                    month = g.Key.Month,
                    month_name = g.Key.MonthName,
                    total_trades = g.Count(),
                    long_trades = g.Count(t => (string)t.direction == "BUY"),
                    short_trades = g.Count(t => (string)t.direction == "SELL"),
                    long_win_rate = g.Any(t => (string)t.direction == "BUY") ?
                        g.Where(t => (string)t.direction == "BUY").Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count(t => (string)t.direction == "BUY") : 0,
                    short_win_rate = g.Any(t => (string)t.direction == "SELL") ?
                        g.Where(t => (string)t.direction == "SELL").Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count(t => (string)t.direction == "SELL") : 0,
                    avg_long_profit = g.Any(t => (string)t.direction == "BUY") ?
                        g.Where(t => (string)t.direction == "BUY").Average(t => (decimal)t.profit_loss) : 0,
                    avg_short_profit = g.Any(t => (string)t.direction == "SELL") ?
                        g.Where(t => (string)t.direction == "SELL").Average(t => (decimal)t.profit_loss) : 0
                })
                .OrderBy(x => x.month);

            // Winter vs Summer analysis (Winter: Oct-Mar, Summer: Apr-Sep)
            var winterMonths = new[] { 10, 11, 12, 1, 2, 3 };
            var summerMonths = new[] { 4, 5, 6, 7, 8, 9 };

            var winterTrades = tradesWithDatesList.Where(t => winterMonths.Contains((int)t.entry_month)).ToList();
            var summerTrades = tradesWithDatesList.Where(t => summerMonths.Contains((int)t.entry_month)).ToList();

            var seasonComparison = new {
                winter = new {
                    months = "Oct-Mar",
                    total_trades = winterTrades.Count,
                    long_count = winterTrades.Count(t => (string)t.direction == "BUY"),
                    short_count = winterTrades.Count(t => (string)t.direction == "SELL"),
                    long_win_rate = winterTrades.Any(t => (string)t.direction == "BUY") ?
                        winterTrades.Where(t => (string)t.direction == "BUY").Count(t => (decimal)t.profit_loss > 0) * 100.0 /
                        winterTrades.Count(t => (string)t.direction == "BUY") : 0,
                    short_win_rate = winterTrades.Any(t => (string)t.direction == "SELL") ?
                        winterTrades.Where(t => (string)t.direction == "SELL").Count(t => (decimal)t.profit_loss > 0) * 100.0 /
                        winterTrades.Count(t => (string)t.direction == "SELL") : 0,
                    avg_long_profit = winterTrades.Any(t => (string)t.direction == "BUY") ?
                        winterTrades.Where(t => (string)t.direction == "BUY").Average(t => (decimal)t.profit_loss) : 0,
                    avg_short_profit = winterTrades.Any(t => (string)t.direction == "SELL") ?
                        winterTrades.Where(t => (string)t.direction == "SELL").Average(t => (decimal)t.profit_loss) : 0
                },
                summer = new {
                    months = "Apr-Sep",
                    total_trades = summerTrades.Count,
                    long_count = summerTrades.Count(t => (string)t.direction == "BUY"),
                    short_count = summerTrades.Count(t => (string)t.direction == "SELL"),
                    long_win_rate = summerTrades.Any(t => (string)t.direction == "BUY") ?
                        summerTrades.Where(t => (string)t.direction == "BUY").Count(t => (decimal)t.profit_loss > 0) * 100.0 /
                        summerTrades.Count(t => (string)t.direction == "BUY") : 0,
                    short_win_rate = summerTrades.Any(t => (string)t.direction == "SELL") ?
                        summerTrades.Where(t => (string)t.direction == "SELL").Count(t => (decimal)t.profit_loss > 0) * 100.0 /
                        summerTrades.Count(t => (string)t.direction == "SELL") : 0,
                    avg_long_profit = summerTrades.Any(t => (string)t.direction == "BUY") ?
                        summerTrades.Where(t => (string)t.direction == "BUY").Average(t => (decimal)t.profit_loss) : 0,
                    avg_short_profit = summerTrades.Any(t => (string)t.direction == "SELL") ?
                        summerTrades.Where(t => (string)t.direction == "SELL").Average(t => (decimal)t.profit_loss) : 0
                }
            };

            // Green-to-Red Analysis (trades that were profitable before becoming losers)
            var greenToRed = tradeList.Where(t =>
                (decimal)t.profit_loss < 0 && // Final result is a loss
                t.max_profit_reached != null &&
                (decimal)t.max_profit_reached > 0 // But was profitable at some point
            ).ToList();

            var redToGreen = tradeList.Where(t =>
                (decimal)t.profit_loss > 0 && // Final result is a win
                t.max_drawdown != null &&
                (decimal)t.max_drawdown < 0 // But was losing at some point
            ).ToList();

            var alwaysRed = tradeList.Where(t =>
                (decimal)t.profit_loss < 0 && // Final result is a loss
                (t.max_profit_reached == null || (decimal)t.max_profit_reached <= 0) // Never went positive
            ).ToList();

            var alwaysGreen = tradeList.Where(t =>
                (decimal)t.profit_loss > 0 && // Final result is a win
                (t.max_drawdown == null || (decimal)t.max_drawdown >= 0) // Never went negative
            ).ToList();

            // ML Analysis
            var mlApprovedTrades = tradeList.Where(t => t.ml_approved != null && (bool)t.ml_approved).ToList();
            var mlRejectedTrades = tradeList.Where(t => t.ml_approved != null && !(bool)t.ml_approved).ToList();
            var mlFilteredTrades = tradeList.Where(t => t.ml_approved != null).ToList();

            var mlAnalysis = mlFilteredTrades.Any() ? new {
                total_ml_trades = mlFilteredTrades.Count,
                ml_approved_count = mlApprovedTrades.Count,
                ml_rejected_count = mlRejectedTrades.Count,
                ml_approval_rate = mlFilteredTrades.Any() ? mlApprovedTrades.Count * 100.0 / mlFilteredTrades.Count : 0,
                ml_model_version = mlFilteredTrades.FirstOrDefault()?.ml_model_version,
                approved_trades = new {
                    count = mlApprovedTrades.Count,
                    win_rate = mlApprovedTrades.Any() ? mlApprovedTrades.Count(t => (decimal)t.profit_loss > 0) * 100.0 / mlApprovedTrades.Count : 0,
                    avg_profit = mlApprovedTrades.Any() ? mlApprovedTrades.Average(t => (decimal)t.profit_loss) : 0,
                    total_profit = mlApprovedTrades.Any() ? mlApprovedTrades.Sum(t => (decimal)t.profit_loss) : 0,
                    avg_confidence = mlApprovedTrades.Any() && mlApprovedTrades.Any(t => t.ml_confidence != null)
                        ? mlApprovedTrades.Where(t => t.ml_confidence != null).Average(t => (decimal)t.ml_confidence) : 0
                },
                rejected_trades = new {
                    count = mlRejectedTrades.Count,
                    win_rate = mlRejectedTrades.Any() ? mlRejectedTrades.Count(t => (decimal)t.profit_loss > 0) * 100.0 / mlRejectedTrades.Count : 0,
                    avg_profit = mlRejectedTrades.Any() ? mlRejectedTrades.Average(t => (decimal)t.profit_loss) : 0,
                    total_profit = mlRejectedTrades.Any() ? mlRejectedTrades.Sum(t => (decimal)t.profit_loss) : 0
                }
            } : null;

            return Ok(new
            {
                success = true,
                data = new
                {
                    total_trades = tradeList.Count,
                    by_entry_reason = byEntryReason,
                    by_exit_reason = byExitReason,
                    by_direction = byDirection,
                    winners_analysis = new {
                        count = winners.Count,
                        avg_rsi = winners.Any() ? winners.Average(t => (decimal)t.entry_rsi) : 0,
                        avg_hold_hours = winners.Any() ? winners.Average(t => (int)t.hold_hours) : 0
                    },
                    losers_analysis = new {
                        count = losers.Count,
                        avg_rsi = losers.Any() ? losers.Average(t => (decimal)t.entry_rsi) : 0,
                        avg_hold_hours = losers.Any() ? losers.Average(t => (int)t.hold_hours) : 0
                    },
                    ml_analysis = mlAnalysis,
                    profit_pattern_analysis = new {
                        green_to_red = new {
                            count = greenToRed.Count,
                            percentage_of_losers = losers.Any() ? greenToRed.Count * 100.0 / losers.Count : 0,
                            avg_max_profit_given_back = greenToRed.Any() ? greenToRed.Average(t => (decimal)t.max_profit_reached) : 0,
                            avg_final_loss = greenToRed.Any() ? greenToRed.Average(t => (decimal)t.profit_loss) : 0,
                            avg_hold_hours = greenToRed.Any() ? greenToRed.Average(t => (int)t.hold_hours) : 0
                        },
                        always_red = new {
                            count = alwaysRed.Count,
                            percentage_of_losers = losers.Any() ? alwaysRed.Count * 100.0 / losers.Count : 0,
                            avg_loss = alwaysRed.Any() ? alwaysRed.Average(t => (decimal)t.profit_loss) : 0,
                            avg_hold_hours = alwaysRed.Any() ? alwaysRed.Average(t => (int)t.hold_hours) : 0
                        },
                        red_to_green = new {
                            count = redToGreen.Count,
                            percentage_of_winners = winners.Any() ? redToGreen.Count * 100.0 / winners.Count : 0,
                            avg_max_drawdown_recovered = redToGreen.Any() ? redToGreen.Average(t => (decimal)t.max_drawdown) : 0,
                            avg_final_profit = redToGreen.Any() ? redToGreen.Average(t => (decimal)t.profit_loss) : 0,
                            avg_hold_hours = redToGreen.Any() ? redToGreen.Average(t => (int)t.hold_hours) : 0
                        },
                        always_green = new {
                            count = alwaysGreen.Count,
                            percentage_of_winners = winners.Any() ? alwaysGreen.Count * 100.0 / winners.Count : 0,
                            avg_profit = alwaysGreen.Any() ? alwaysGreen.Average(t => (decimal)t.profit_loss) : 0,
                            avg_hold_hours = alwaysGreen.Any() ? alwaysGreen.Average(t => (int)t.hold_hours) : 0
                        }
                    },
                    seasonality = new {
                        by_month = seasonalityAnalysis,
                        winter_vs_summer = seasonComparison
                    },
                    all_trades = tradeList
                }
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error analyzing trades");
            return StatusCode(500, new { success = false, message = ex.Message });
        }
    }

    [HttpGet("historical-data/{epic}")]
    public async Task<IActionResult> GetHistoricalData(
        string epic,
        [FromQuery] string resolution = "HOUR",
        [FromQuery] DateTime? from = null,
        [FromQuery] DateTime? to = null)
    {
        try
        {
            var fromDate = from ?? DateTime.UtcNow.AddMonths(-3);
            var toDate = to ?? DateTime.UtcNow;

            var candles = await _marketDataService.GetHistoricalCandlesAsync(epic, resolution, fromDate, toDate);

            return Ok(new
            {
                success = true,
                data = candles,
                count = candles.Count
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving historical data");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Get all trades for a specific backtest for visualization
    /// </summary>
    [HttpGet("trades/{backtestId}")]
    public async Task<IActionResult> GetBacktestTrades(int backtestId)
    {
        try
        {
            _logger.LogInformation("Retrieving trades for backtest ID: {BacktestId}", backtestId);

            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            var sql = @"
                SELECT
                    trade_id,
                    backtest_id,
                    trade_number,
                    direction,
                    entry_time,
                    entry_price,
                    exit_time,
                    exit_price,
                    exit_reason,
                    size,
                    profit_loss,
                    profit_loss_percent,
                    entry_ema9,
                    entry_ema21,
                    entry_ema50,
                    entry_rsi,
                    max_profit_reached,
                    max_drawdown,
                    entry_reason,
                    is_live,
                    ml_approved,
                    ml_confidence,
                    ml_model_version
                FROM backtest_trades
                WHERE backtest_id = @BacktestId
                ORDER BY entry_time";

            var trades = await connection.QueryAsync<dynamic>(sql, new { BacktestId = backtestId });

            var tradeDtos = trades.Select(t => new BacktestTradeDetailDto
            {
                TradeId = t.trade_id,
                BacktestId = t.backtest_id,
                TradeNumber = t.trade_number,
                Direction = t.direction,
                EntryTime = t.entry_time,
                EntryPrice = t.entry_price,
                ExitTime = t.exit_time,
                ExitPrice = t.exit_price,
                ExitReason = t.exit_reason,
                Size = t.size,
                ProfitLoss = t.profit_loss,
                ProfitLossPercent = t.profit_loss_percent,
                EntryEma9 = t.entry_ema9,
                EntryEma21 = t.entry_ema21,
                EntryEma50 = t.entry_ema50,
                EntryRsi = t.entry_rsi,
                MaxProfitReached = t.max_profit_reached,
                MaxDrawdownInTrade = t.max_drawdown,
                EntryReason = t.entry_reason,
                IsLive = t.is_live,
                MlApproved = t.ml_approved,
                MlConfidence = t.ml_confidence,
                MlModelVersion = t.ml_model_version
            }).ToList();

            var response = new BacktestTradesResponse
            {
                BacktestId = backtestId,
                TotalTrades = tradeDtos.Count,
                Trades = tradeDtos
            };

            return Ok(response);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving backtest trades for ID: {BacktestId}", backtestId);
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [HttpGet("chart-data/{backtestId}")]
    public async Task<IActionResult> GetChartData(int backtestId)
    {
        try
        {
            _logger.LogInformation("Fetching chart data for backtest ID: {BacktestId}", backtestId);

            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            // Get backtest details to know epic, resolution, and date range
            var backtest = await connection.QueryFirstOrDefaultAsync<dynamic>(@"
                SELECT epic, resolution, from_date, to_date
                FROM backtest_runs
                WHERE backtest_id = @BacktestId",
                new { BacktestId = backtestId });

            if (backtest == null)
            {
                return NotFound(new
                {
                    success = false,
                    message = $"Backtest with ID {backtestId} not found"
                });
            }

            // Get candles from historical_candles table
            var candles = await connection.QueryAsync<dynamic>(@"
                SELECT
                    timestamp,
                    open_price,
                    high_price,
                    low_price,
                    close_price,
                    volume
                FROM historical_candles
                WHERE epic = @Epic
                  AND resolution = @Resolution
                  AND timestamp >= @FromDate
                  AND timestamp <= @ToDate
                ORDER BY timestamp ASC",
                new
                {
                    Epic = (string)backtest.epic,
                    Resolution = (string)backtest.resolution,
                    FromDate = (DateTime)backtest.from_date,
                    ToDate = (DateTime)backtest.to_date
                });

            // Format candles for TradingView lightweight-charts
            var formattedCandles = candles.Select(c => new
            {
                time = ((DateTime)c.timestamp).ToUniversalTime().Subtract(new DateTime(1970, 1, 1)).TotalSeconds,
                open = (decimal)c.open_price,
                high = (decimal)c.high_price,
                low = (decimal)c.low_price,
                close = (decimal)c.close_price
            }).ToList();

            return Ok(new
            {
                success = true,
                data = new
                {
                    backtestId,
                    epic = (string)backtest.epic,
                    resolution = (string)backtest.resolution,
                    candles = formattedCandles
                }
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving chart data for backtest ID: {BacktestId}", backtestId);
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [HttpGet("ai-insights/{backtestId}")]
    public async Task<IActionResult> GetAIInsights(int backtestId)
    {
        try
        {
            _logger.LogInformation("Getting AI insights for backtest ID: {BacktestId}", backtestId);

            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            // Get backtest run details including strategy info
            var backtest = await connection.QueryFirstOrDefaultAsync<dynamic>(@"
                SELECT br.*, s.strategy_name, s.description as strategy_description
                FROM backtest_runs br
                JOIN strategies s ON br.strategy_id = s.strategy_id
                WHERE br.backtest_id = @BacktestId",
                new { BacktestId = backtestId });

            if (backtest == null)
            {
                return NotFound(new { success = false, message = "Backtest not found" });
            }

            // Get analysis data using existing analyze-trades logic
            var trades = await connection.QueryAsync<dynamic>(@"
                SELECT * FROM backtest_trades
                WHERE backtest_id = @BacktestId
                ORDER BY entry_time",
                new { BacktestId = backtestId });

            var tradeList = trades.ToList();

            // Calculate analysis metrics
            var winners = tradeList.Where(t => (decimal)t.profit_loss > 0).ToList();
            var losers = tradeList.Where(t => (decimal)t.profit_loss <= 0).ToList();

            var byDirection = tradeList
                .GroupBy(t => (string)t.direction)
                .Select(g => new {
                    direction = g.Key,
                    count = g.Count(),
                    avg_profit = g.Average(t => (decimal)t.profit_loss),
                    win_rate = g.Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count()
                }).ToList();

            var byEntryReason = tradeList
                .GroupBy(t => (string)t.entry_reason)
                .Select(g => new {
                    entry_reason = g.Key,
                    count = g.Count(),
                    avg_profit = g.Average(t => (decimal)t.profit_loss),
                    win_rate = g.Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count()
                }).ToList();

            var byExitReason = tradeList
                .GroupBy(t => (string)t.exit_reason)
                .Select(g => new {
                    exit_reason = g.Key,
                    count = g.Count(),
                    avg_profit = g.Average(t => (decimal)t.profit_loss),
                    win_rate = g.Count(t => (decimal)t.profit_loss > 0) * 100.0 / g.Count()
                }).ToList();

            // Calculate ML analysis if available
            var mlApprovedTrades = tradeList.Where(t => t.ml_approved != null && (bool)t.ml_approved).ToList();
            var mlRejectedTrades = tradeList.Where(t => t.ml_approved != null && !(bool)t.ml_approved).ToList();
            var mlFilteredTrades = tradeList.Where(t => t.ml_approved != null).ToList();

            // Calculate average position size
            var avgSize = tradeList.Any() ? tradeList.Average(t => (decimal)t.size) : 0;

            // Build ML analysis section for prompt
            var mlSection = mlFilteredTrades.Any() ? $@"

## Machine Learning Analysis:

### ML ENTRY Model (Trade Approval):
**Purpose**: Filters trade entries by predicting which technical setups will be profitable
**System**: Ensemble of 3 models (Random Forest + XGBoost + Neural Network) with majority voting (2/3 consensus required)
**Threshold**: 60% minimum ensemble confidence required to approve a trade entry
**Training**: Trained on historical winning trades to recognize patterns that lead to profits

- **ML Filtered Trades**: {mlFilteredTrades.Count} of {tradeList.Count} total signal opportunities
- **ML Approved Entries**: {mlApprovedTrades.Count} trades ({(mlFilteredTrades.Count > 0 ? mlApprovedTrades.Count * 100.0 / mlFilteredTrades.Count : 0):F1}% approval rate)
- **ML Approved Win Rate**: {(mlApprovedTrades.Any() ? mlApprovedTrades.Count(t => (decimal)t.profit_loss > 0) * 100.0 / mlApprovedTrades.Count : 0):F1}%
- **ML Rejected Entries**: {mlRejectedTrades.Count} trades (filtered out before entry)
- **ML Rejected Would-Be Win Rate**: {(mlRejectedTrades.Any() ? mlRejectedTrades.Count(t => (decimal)t.profit_loss > 0) * 100.0 / mlRejectedTrades.Count : 0):F1}% (shows what would have happened if we ignored ML)
- **Avg ML Entry Confidence**: {(mlApprovedTrades.Any() && mlApprovedTrades.Any(t => t.ml_confidence != null) ? mlApprovedTrades.Where(t => t.ml_confidence != null).Average(t => (decimal)t.ml_confidence) * 100 : 0):F1}%

**IMPORTANT**: If approval rate is 100%, it means ALL technical signals met the ML confidence threshold. This is GOOD - it shows the strategy's rule-based signals are already high quality. The ML rejected trades would have happened in a non-ML backtest but were filtered out here.

### ML EXIT Model (Loss Prevention):
**Purpose**: Predicts whether a LOSING trade will recover or continue losing, enabling early exit from bad trades
**Exit Reasons with ML**:
- `ml_exit_recommended`: ML predicted the loss would continue, recommended immediate exit
- `ml_exit_loss_prediction`: ML high-confidence prediction that recovery is unlikely
- These are INTENTIONALLY losing trades - ML cut the loss early before it got worse

**How to Interpret**: ML exit reasons will always show in losing trades because the model ONLY analyzes positions already in drawdown. A 0% win rate on ML exit reasons is EXPECTED and CORRECT - these are positions ML identified as unrecoverable." : "";

            // Calculate total P/L (which is in MXN from the backend calculation)
            var totalPnLMXN = tradeList.Sum(t => (decimal)t.profit_loss);
            var usdMxnRate = 18.40m; // From appsettings.json CurrencyConversion
            var totalPnLUSD = totalPnLMXN / usdMxnRate;

            // Build simplified prompt for OpenAI
            var prompt = $@"Analyze these backtest results and provide your expert opinion on the strategy's performance.

## CRITICAL CONTEXT - Financial Calculations:
This strategy trades Natural Gas with Capital.com. **ALL P/L values are in MXN (Mexican Pesos), NOT USD.**

**CRITICAL**: The backend calculates P/L as: `(price_move) × size × 18.5 = P/L in MXN`

**What 18.5 represents**: Natural Gas point value on Capital.com = 18.5 MXN per point of price movement per contract.

**Backend Code Example** (from PositionMonitorService.cs line 224):
For HOUR timeframe with 1000 units:
  Entry: 3.140, Current: 3.150, Size: 1000 units
  Price move: 0.010
  currentPL = 0.010 * 1000 * 18.5 = 185 MXN (≈ $10.05 USD at 18.40 MXN/USD rate)

For MINUTE_15 timeframe with 500 units:
  Entry: 3.140, Current: 3.150, Size: 500 units
  Price move: 0.010
  currentPL = 0.010 * 500 * 18.5 = 92.5 MXN (≈ $5.03 USD at 18.40 MXN/USD rate)

**Position Sizes by Timeframe**:
- HOUR timeframe: 1000 units per trade
- MINUTE_15 timeframe: 500 units per trade

**ACTUAL Financial Results**:
- **Total P/L**: {totalPnLMXN:F2} MXN (this is what the backend calculated)
- **Total P/L in USD**: ${totalPnLUSD:F2} USD (converted at 18.40 MXN/USD rate)
- **DO NOT multiply by 18.5 or any other number** - the values are final

## Test Context:
- **Instrument**: {backtest.epic}
- **Period**: {backtest.from_date:yyyy-MM-dd} to {backtest.to_date:yyyy-MM-dd}
- **Timeframe**: {backtest.resolution}
- **Strategy**: {backtest.strategy_name} - {backtest.strategy_description}

## Trading Parameters:
- **Natural Gas Point Value**: 18.5 MXN per point per contract
- **Average Position Size**: {avgSize:F0} contracts

## Performance:
- **Total Trades**: {tradeList.Count}
- **Win Rate**: {(winners.Count * 100.0 / tradeList.Count):F1}%
- **Total P/L**: {totalPnLMXN:F2} MXN (${totalPnLUSD:F2} USD)
- **Average Win**: {(winners.Any() ? winners.Average(t => (decimal)t.profit_loss) : 0):F2} MXN (${(winners.Any() ? winners.Average(t => (decimal)t.profit_loss) / usdMxnRate : 0):F2} USD)
- **Average Loss**: {(losers.Any() ? losers.Average(t => (decimal)t.profit_loss) : 0):F2} MXN (${(losers.Any() ? losers.Average(t => (decimal)t.profit_loss) / usdMxnRate : 0):F2} USD)
- **Avg Winner Hold**: {(winners.Any() ? winners.Average(t => ((DateTime)t.exit_time - (DateTime)t.entry_time).TotalHours) : 0):F1} hours
- **Avg Loser Hold**: {(losers.Any() ? losers.Average(t => ((DateTime)t.exit_time - (DateTime)t.entry_time).TotalHours) : 0):F1} hours
{mlSection}

## By Direction:
{string.Join("\n", byDirection.Select(d => $"- {d.direction}: {d.count} trades, {d.win_rate:F1}% win rate, ${d.avg_profit:F2} avg"))}

## By Entry Reason:
{string.Join("\n", byEntryReason.Select(r => $"- {r.entry_reason}: {r.count} trades, {r.win_rate:F1}% win rate"))}

## By Exit Reason:
{string.Join("\n", byExitReason.Select(r => $"- {r.exit_reason}: {r.count} trades, {r.win_rate:F1}% win rate"))}

Provide your analysis focusing on what the data reveals about this strategy's behavior and performance.";

            // Call OpenAI API
            var openAiApiKey = _configuration["OpenAI:ApiKey"] ?? throw new InvalidOperationException("OpenAI:ApiKey is not configured");

            using var httpClient = new HttpClient();
            httpClient.DefaultRequestHeaders.Add("Authorization", $"Bearer {openAiApiKey}");

            var requestBody = new
            {
                model = "gpt-4o",
                messages = new[]
                {
                    new { role = "system", content = "You are an expert trading strategy analyst who provides clear, objective analysis of backtest results." },
                    new { role = "user", content = prompt }
                },
                temperature = 0.7,
                max_tokens = 2000
            };

            var jsonContent = System.Text.Json.JsonSerializer.Serialize(requestBody);
            var content = new StringContent(jsonContent, System.Text.Encoding.UTF8, "application/json");

            var response = await httpClient.PostAsync("https://api.openai.com/v1/chat/completions", content);
            var responseContent = await response.Content.ReadAsStringAsync();

            if (!response.IsSuccessStatusCode)
            {
                _logger.LogError("OpenAI API error: {StatusCode} - {Content}", response.StatusCode, responseContent);
                return StatusCode(500, new { success = false, message = "Failed to get AI insights", error = responseContent });
            }

            // Properly deserialize OpenAI response
            using var jsonDoc = System.Text.Json.JsonDocument.Parse(responseContent);
            var root = jsonDoc.RootElement;
            var aiInsights = root.GetProperty("choices")[0].GetProperty("message").GetProperty("content").GetString();

            return Ok(new
            {
                success = true,
                data = new
                {
                    backtestId,
                    strategyName = (string)backtest.strategy_name,
                    insights = aiInsights
                }
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting AI insights for backtest ID: {BacktestId}", backtestId);
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    [HttpDelete("{backtestId}")]
    public async Task<IActionResult> DeleteBacktest(int backtestId)
    {
        try
        {
            _logger.LogInformation("Delete backtest request received for ID: {BacktestId}", backtestId);

            var connectionString = _configuration.GetConnectionString("TradingDatabase");

            using var connection = new SqlConnection(connectionString);
            await connection.OpenAsync();

            // Check if backtest exists
            var backtestExists = await connection.QueryFirstOrDefaultAsync<int?>(
                "SELECT backtest_id FROM backtest_runs WHERE backtest_id = @BacktestId",
                new { BacktestId = backtestId });

            if (backtestExists == null)
            {
                return NotFound(new
                {
                    success = false,
                    message = $"Backtest with ID {backtestId} not found"
                });
            }

            // Delete related trades first (due to foreign key constraint)
            await connection.ExecuteAsync(
                "DELETE FROM backtest_trades WHERE backtest_id = @BacktestId",
                new { BacktestId = backtestId });

            // Delete the backtest
            await connection.ExecuteAsync(
                "DELETE FROM backtest_runs WHERE backtest_id = @BacktestId",
                new { BacktestId = backtestId });

            _logger.LogInformation("Successfully deleted backtest ID: {BacktestId}", backtestId);

            return Ok(new
            {
                success = true,
                message = $"Backtest {backtestId} deleted successfully"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error deleting backtest ID: {BacktestId}", backtestId);
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    private Task<bool> ValidateSseTokenAsync(string? token)
    {
        if (string.IsNullOrEmpty(token)) return Task.FromResult(false);
        try
        {
            var secret = _configuration["Jwt:Secret"]!;
            var key = new Microsoft.IdentityModel.Tokens.SymmetricSecurityKey(System.Text.Encoding.UTF8.GetBytes(secret));
            var handler = new System.IdentityModel.Tokens.Jwt.JwtSecurityTokenHandler();
            handler.ValidateToken(token, new Microsoft.IdentityModel.Tokens.TokenValidationParameters
            {
                ValidateIssuer = true,
                ValidateAudience = true,
                ValidateLifetime = true,
                ValidateIssuerSigningKey = true,
                ValidIssuer = _configuration["Jwt:Issuer"] ?? "TradeLab",
                ValidAudience = _configuration["Jwt:Audience"] ?? "TradeLab",
                IssuerSigningKey = key
            }, out _);
            return Task.FromResult(true);
        }
        catch
        {
            return Task.FromResult(false);
        }
    }
}
