using TradeLab.Core.Interfaces;
using TradeLab.Core.Models;
using TradeLab.Services.LiveStrategies;
using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Services;

/// <summary>
/// Trading Decision Service - Dual strategy implementation
/// Runs every 15 minutes to handle both H1 and M15 entries
/// - H1 strategy runs at :00 (hourly boundary)
/// - M15 strategy runs at :00, :15, :30, :45 (15-minute boundaries)
/// Exit logic handled by PositionMonitorService (dynamic stops + hourly reversal)
/// Uses ONLY tradingsettings.json configuration
/// </summary>
public class TradingDecisionService : BackgroundService
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<TradingDecisionService> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly SmsNotificationService _smsService;
    private readonly TradeEventHub _tradeEventHub;
    private readonly PositionMonitorHub _monitorHub;
    private readonly CurrencyConversionService _currencyService;
    private readonly MarketHoursService _marketHoursService;
    private readonly string _connectionString;

    // H1 Trading Strategy instance
    private H1TradingStrategy? _h1Strategy;

    // M15 Trading Strategy instance
    private M15TradingStrategy? _m15Strategy;

    // H1 MFE ML Trading Strategy instance
    private H1MfeMlStrategy? _h1MfeMlStrategy;

    // Event Entry Strategy instances (GASBERT + USOII + LOI + GOI + SILVIO + RUS + QUINI + LIBRA + COOP + YENI + DUS)
    private EventEntryStrategy? _gasbertStrategy;
    private EventEntryStrategy? _usoiiStrategy;
    private EventEntryStrategy? _loiStrategy;
    private EventEntryStrategy? _goiStrategy;
    private EventEntryStrategy? _silvioStrategy;
    private EventEntryStrategy? _rusStrategy;
    private EventEntryStrategy? _quiniStrategy;
    private EventEntryStrategy? _libraStrategy;
    private EventEntryStrategy? _coopStrategy;
    private EventEntryStrategy? _yeniStrategy;
    private EventEntryStrategy? _dusStrategy;

    public TradingDecisionService(
        IServiceProvider serviceProvider,
        ILogger<TradingDecisionService> logger,
        IConfiguration configuration,
        EmailNotificationService emailService,
        SmsNotificationService smsService,
        TradeEventHub tradeEventHub,
        PositionMonitorHub monitorHub,
        CurrencyConversionService currencyService,
        MarketHoursService marketHoursService)
    {
        _serviceProvider = serviceProvider;
        _logger = logger;
        _configuration = configuration;
        _emailService = emailService;
        _smsService = smsService;
        _tradeEventHub = tradeEventHub;
        _monitorHub = monitorHub;
        _currencyService = currencyService;
        _marketHoursService = marketHoursService;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var config = _configuration.GetSection("TradingDecision");
        var enabled = config.GetValue<bool>("Enabled", true);

        if (!enabled)
        {
            _logger.LogInformation("=== TradingDecisionService is DISABLED ===");
            return;
        }

        _logger.LogInformation("=== TradingDecisionService Starting ===");
        _logger.LogInformation("H1 Entry: {H1Enabled}", config.GetValue<bool>("HourlyEntry:Enabled", true));
        _logger.LogInformation("M15 Entry: {M15Enabled}", config.GetValue<bool>("M15Entry:Enabled", true));
        _logger.LogInformation("H1 MFE ML Entry: {H1MfeMlEnabled}", config.GetValue<bool>("H1MfeMlEntry:Enabled", true));
        _logger.LogInformation("GASBERT Entry: {GasbertEnabled}", config.GetValue<bool>("GasbertEntry:Enabled", false));
        _logger.LogInformation("USOII Entry: {UsoiiEnabled}", config.GetValue<bool>("UsoiiEntry:Enabled", false));
        _logger.LogInformation("LOI Entry: {LoiEnabled}", config.GetValue<bool>("LoiEntry:Enabled", false));
        _logger.LogInformation("QUINI Entry: {QuiniEnabled}", config.GetValue<bool>("QuiniEntry:Enabled", false));
        _logger.LogInformation("LIBRA Entry: {LibraEnabled}", config.GetValue<bool>("LibraEntry:Enabled", false));
        _logger.LogInformation("COOP Entry: {CoopEnabled}", config.GetValue<bool>("CoopEntry:Enabled", false));
        _logger.LogInformation("YENI Entry: {YeniEnabled}", config.GetValue<bool>("YeniEntry:Enabled", false));
        _logger.LogInformation("DUS Entry: {DusEnabled}", config.GetValue<bool>("DusEntry:Enabled", false));
        _logger.LogInformation("Exit logic handled by PositionMonitorService (dynamic stops + hourly reversal)");

        // Initialize H1 strategy if enabled
        if (config.GetValue<bool>("HourlyEntry:Enabled", true))
        {
            var h1Logger = _serviceProvider.GetRequiredService<ILogger<H1TradingStrategy>>();
            _h1Strategy = new H1TradingStrategy(_serviceProvider, h1Logger, _configuration, _emailService, _smsService);
            _logger.LogInformation("H1 Trading Strategy initialized");
        }

        // Initialize M15 strategy if enabled
        if (config.GetValue<bool>("M15Entry:Enabled", true))
        {
            var m15Logger = _serviceProvider.GetRequiredService<ILogger<M15TradingStrategy>>();
            _m15Strategy = new M15TradingStrategy(_serviceProvider, m15Logger, _configuration, _emailService, _smsService);
            _logger.LogInformation("M15 Trading Strategy initialized");
        }

        // Initialize H1 MFE ML strategy if enabled
        if (config.GetValue<bool>("H1MfeMlEntry:Enabled", true))
        {
            var h1MfeMlLogger = _serviceProvider.GetRequiredService<ILogger<H1MfeMlStrategy>>();
            _h1MfeMlStrategy = new H1MfeMlStrategy(_serviceProvider, h1MfeMlLogger, _configuration, _emailService, _smsService);
            _logger.LogInformation("H1 MFE ML Trading Strategy initialized");
        }

        // Initialize GASBERT event entry strategy if enabled
        if (config.GetValue<bool>("GasbertEntry:Enabled", false))
        {
            var gasbertLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _gasbertStrategy = new EventEntryStrategy(_serviceProvider, gasbertLogger, _configuration, _smsService, _monitorHub, "Gasbert");
            _logger.LogInformation("GASBERT Event Entry Strategy initialized");
        }

        // Initialize USOII event entry strategy if enabled
        if (config.GetValue<bool>("UsoiiEntry:Enabled", false))
        {
            var usoiiLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _usoiiStrategy = new EventEntryStrategy(_serviceProvider, usoiiLogger, _configuration, _smsService, _monitorHub, "Usoii");
            _logger.LogInformation("USOII Event Entry Strategy initialized");
        }

        // Initialize LOI event entry strategy if enabled
        if (config.GetValue<bool>("LoiEntry:Enabled", false))
        {
            var loiLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _loiStrategy = new EventEntryStrategy(_serviceProvider, loiLogger, _configuration, _smsService, _monitorHub, "Loi");
            _logger.LogInformation("LOI Event Entry Strategy initialized");
        }

        // Initialize GOI event entry strategy if enabled
        if (config.GetValue<bool>("GoiEntry:Enabled", false))
        {
            var goiLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _goiStrategy = new EventEntryStrategy(_serviceProvider, goiLogger, _configuration, _smsService, _monitorHub, "Goi");
            _logger.LogInformation("GOI Event Entry Strategy initialized");
        }

        // Initialize SILVIO event entry strategy if enabled
        if (config.GetValue<bool>("SilvioEntry:Enabled", false))
        {
            var silvioLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _silvioStrategy = new EventEntryStrategy(_serviceProvider, silvioLogger, _configuration, _smsService, _monitorHub, "Silvio");
            _logger.LogInformation("SILVIO Event Entry Strategy initialized");
        }

        // Initialize RUS event entry strategy if enabled
        if (config.GetValue<bool>("RusEntry:Enabled", false))
        {
            var rusLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _rusStrategy = new EventEntryStrategy(_serviceProvider, rusLogger, _configuration, _smsService, _monitorHub, "Rus");
            _logger.LogInformation("RUS Event Entry Strategy initialized");
        }

        // Initialize QUINI event entry strategy if enabled
        if (config.GetValue<bool>("QuiniEntry:Enabled", false))
        {
            var quiniLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _quiniStrategy = new EventEntryStrategy(_serviceProvider, quiniLogger, _configuration, _smsService, _monitorHub, "Quini");
            _logger.LogInformation("QUINI Event Entry Strategy initialized");
        }

        // Initialize LIBRA event entry strategy if enabled
        if (config.GetValue<bool>("LibraEntry:Enabled", false))
        {
            var libraLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _libraStrategy = new EventEntryStrategy(_serviceProvider, libraLogger, _configuration, _smsService, _monitorHub, "Libra");
            _logger.LogInformation("LIBRA Event Entry Strategy initialized");
        }

        // Initialize COOP event entry strategy if enabled
        if (config.GetValue<bool>("CoopEntry:Enabled", false))
        {
            var coopLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _coopStrategy = new EventEntryStrategy(_serviceProvider, coopLogger, _configuration, _smsService, _monitorHub, "Coop");
            _logger.LogInformation("COOP Event Entry Strategy initialized");
        }

        // Initialize YENI event entry strategy if enabled
        if (config.GetValue<bool>("YeniEntry:Enabled", false))
        {
            var yeniLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _yeniStrategy = new EventEntryStrategy(_serviceProvider, yeniLogger, _configuration, _smsService, _monitorHub, "Yeni");
            _logger.LogInformation("YENI Event Entry Strategy initialized");
        }

        // Initialize DUS event entry strategy if enabled
        if (config.GetValue<bool>("DusEntry:Enabled", false))
        {
            var dusLogger = _serviceProvider.GetRequiredService<ILogger<EventEntryStrategy>>();
            _dusStrategy = new EventEntryStrategy(_serviceProvider, dusLogger, _configuration, _smsService, _monitorHub, "Dus");
            _logger.LogInformation("DUS Event Entry Strategy initialized");
        }

        // CRITICAL: Warmup period after system restart
        _logger.LogInformation("Warmup: Waiting 2 minutes to stabilize all services...");
        await Task.Delay(TimeSpan.FromMinutes(2), stoppingToken);
        _logger.LogInformation("Warmup complete, starting trading cycles");

        await WaitUntilNext15MinuteAsync(stoppingToken);

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                // Normalize to the 15-minute boundary we just hit
                // Add 30 seconds to ensure we round to the correct boundary
                // (if we wake at 15:59:59, adding 30s gives 16:00:29, which rounds to 16:00)
                var now = DateTime.UtcNow.AddSeconds(30);
                var normalizedMinute = (now.Minute / 15) * 15;
                var cycleStart = new DateTime(now.Year, now.Month, now.Day, now.Hour, normalizedMinute, 0, DateTimeKind.Utc);
                var summary = new CycleSummary { StartTime = cycleStart };
                bool isHourlyBoundary = cycleStart.Minute == 0; // Exactly at :00

                // STEP 1: Check market hours FIRST
                if (!_marketHoursService.IsMarketOpen())
                {
                    _logger.LogInformation("=== {Time:HH:mm:ss} UTC - Market CLOSED, skipping all operations ===", cycleStart);
                    await WaitUntilNext15MinuteAsync(stoppingToken);
                    continue;
                }

                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _logger.LogInformation("=== {Time:HH:mm} UTC - {CycleType} Cycle Started ===",
                    cycleStart, isHourlyBoundary ? "H1+M15" : "M15 ONLY");
                _logger.LogInformation("   isHourlyBoundary={IsHourly} | H1={H1} | H1MfeMl={H1MfeMl} | GASBERT={Gasbert} | USOII={Usoii} | LOI={Loi} | M15={M15}",
                    isHourlyBoundary,
                    _h1Strategy != null ? "ON" : "OFF",
                    _h1MfeMlStrategy != null ? "ON" : "OFF",
                    _gasbertStrategy != null ? "ON" : "OFF",
                    _usoiiStrategy != null ? "ON" : "OFF",
                    _loiStrategy != null ? "ON" : "OFF",
                    _m15Strategy != null ? "ON" : "OFF");

                // Wait 2 minutes for Capital.com to make candle available
                _logger.LogInformation("Waiting 2 minutes for Capital.com candle availability...");
                await Task.Delay(TimeSpan.FromMinutes(2), stoppingToken);

                // STEP 2: Fetch candles from Capital.com
                var candlesFetched = await FetchCandlesAsync();
                summary.CandlesFetched = candlesFetched;

                if (!candlesFetched)
                {
                    _logger.LogWarning("Failed to fetch candles, skipping cycle");
                    LogCycleSummary(summary);
                    await WaitUntilNext15MinuteAsync(stoppingToken);
                    continue;
                }

                // STEP 3: Wait for candles to be safely in DB
                _logger.LogDebug("Waiting 30 seconds for candles to be validated in database...");
                await Task.Delay(TimeSpan.FromSeconds(30), stoppingToken);

                // STEP 3.5: Validate candles are in database
                var candlesValid = await ValidateCandlesInDatabaseAsync();
                if (!candlesValid)
                {
                    _logger.LogWarning("Candle validation failed, skipping cycle");
                    LogCycleSummary(summary);
                    await WaitUntilNext15MinuteAsync(stoppingToken);
                    continue;
                }

                // STEP 3.6: Validate indicators are computed for latest candle
                var indicatorsValid = await ValidateIndicatorsForLatestCandleAsync();
                if (!indicatorsValid)
                {
                    _logger.LogWarning("Indicators not ready for latest candle, skipping cycle");
                    LogCycleSummary(summary);
                    await WaitUntilNext15MinuteAsync(stoppingToken);
                    continue;
                }

                // STEP 4: H1 Entry signal (only at hourly boundary)
                var h1Enabled = config.GetValue<bool>("HourlyEntry:Enabled", true);
                if (isHourlyBoundary)
                {
                    if (_h1Strategy != null && h1Enabled)
                    {
                        _logger.LogInformation("🔵 [H1 RULE-BASED] Running hourly entry check...");
                        summary.H1EntryChecked = true;
                        summary.H1TradesEntered = await _h1Strategy.CheckH1EntryAsync();
                        _logger.LogInformation("🔵 [H1 RULE-BASED] Entry check complete: {Trades} trades entered", summary.H1TradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("🔵 [H1 RULE-BASED] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _h1Strategy != null ? "INITIALIZED" : "NULL", h1Enabled);
                    }
                }
                else
                {
                    _logger.LogDebug("🔵 [H1 RULE-BASED] SKIPPED - Not hourly boundary (minute={Minute})", cycleStart.Minute);
                }

                // STEP 4.5: H1 MFE ML Entry signal (only at hourly boundary)
                var h1MfeMlEnabled = config.GetValue<bool>("H1MfeMlEntry:Enabled", true);
                if (isHourlyBoundary)
                {
                    if (_h1MfeMlStrategy != null && h1MfeMlEnabled)
                    {
                        _logger.LogInformation("🟣 [H1 MFE ML] Running hourly ML entry check...");
                        summary.H1MfeMlEntryChecked = true;
                        summary.H1MfeMlTradesEntered = await _h1MfeMlStrategy.CheckH1MfeMlEntryAsync();
                        _logger.LogInformation("🟣 [H1 MFE ML] Entry check complete: {Trades} trades entered", summary.H1MfeMlTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("🟣 [H1 MFE ML] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _h1MfeMlStrategy != null ? "INITIALIZED" : "NULL", h1MfeMlEnabled);
                    }
                }
                else
                {
                    _logger.LogDebug("🟣 [H1 MFE ML] SKIPPED - Not hourly boundary (minute={Minute})", cycleStart.Minute);
                }

                // STEP 4.6: GASBERT Event Entry (only at hourly boundary)
                var gasbertEnabled = config.GetValue<bool>("GasbertEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_gasbertStrategy != null && gasbertEnabled)
                    {
                        _logger.LogInformation("[GASBERT] Running hourly event entry check...");
                        summary.GasbertEntryChecked = true;
                        summary.GasbertTradesEntered = await _gasbertStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[GASBERT] Entry check complete: {Trades} trades entered", summary.GasbertTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[GASBERT] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _gasbertStrategy != null ? "INITIALIZED" : "NULL", gasbertEnabled);
                    }
                }

                // STEP 4.7: USOII Event Entry (only at hourly boundary)
                var usoiiEnabled = config.GetValue<bool>("UsoiiEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_usoiiStrategy != null && usoiiEnabled)
                    {
                        _logger.LogInformation("[USOII] Running hourly event entry check...");
                        summary.UsoiiEntryChecked = true;
                        summary.UsoiiTradesEntered = await _usoiiStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[USOII] Entry check complete: {Trades} trades entered", summary.UsoiiTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[USOII] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _usoiiStrategy != null ? "INITIALIZED" : "NULL", usoiiEnabled);
                    }
                }

                // STEP 4.8: LOI Event Entry (only at hourly boundary)
                var loiEnabled = config.GetValue<bool>("LoiEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_loiStrategy != null && loiEnabled)
                    {
                        _logger.LogInformation("[LOI] Running hourly event entry check...");
                        summary.LoiEntryChecked = true;
                        summary.LoiTradesEntered = await _loiStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[LOI] Entry check complete: {Trades} trades entered", summary.LoiTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[LOI] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _loiStrategy != null ? "INITIALIZED" : "NULL", loiEnabled);
                    }
                }

                // STEP 4.9: GOI Event Entry (only at hourly boundary)
                var goiEnabled = config.GetValue<bool>("GoiEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_goiStrategy != null && goiEnabled)
                    {
                        _logger.LogInformation("[GOI] Running hourly event entry check...");
                        summary.GoiEntryChecked = true;
                        summary.GoiTradesEntered = await _goiStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[GOI] Entry check complete: {Trades} trades entered", summary.GoiTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[GOI] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _goiStrategy != null ? "INITIALIZED" : "NULL", goiEnabled);
                    }
                }

                // STEP 4.10: SILVIO Event Entry (only at hourly boundary)
                var silvioEnabled = config.GetValue<bool>("SilvioEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_silvioStrategy != null && silvioEnabled)
                    {
                        _logger.LogInformation("[SILVIO] Running hourly event entry check...");
                        summary.SilvioEntryChecked = true;
                        summary.SilvioTradesEntered = await _silvioStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[SILVIO] Entry check complete: {Trades} trades entered", summary.SilvioTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[SILVIO] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _silvioStrategy != null ? "INITIALIZED" : "NULL", silvioEnabled);
                    }
                }

                // STEP 4.11: RUS Event Entry (only at hourly boundary)
                var rusEnabled = config.GetValue<bool>("RusEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_rusStrategy != null && rusEnabled)
                    {
                        _logger.LogInformation("[RUS] Running hourly event entry check...");
                        summary.RusEntryChecked = true;
                        summary.RusTradesEntered = await _rusStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[RUS] Entry check complete: {Trades} trades entered", summary.RusTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[RUS] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _rusStrategy != null ? "INITIALIZED" : "NULL", rusEnabled);
                    }
                }

                // STEP 4.12: QUINI Event Entry (only at hourly boundary)
                var quiniEnabled = config.GetValue<bool>("QuiniEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_quiniStrategy != null && quiniEnabled)
                    {
                        _logger.LogInformation("[QUINI] Running hourly event entry check...");
                        summary.QuiniEntryChecked = true;
                        summary.QuiniTradesEntered = await _quiniStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[QUINI] Entry check complete: {Trades} trades entered", summary.QuiniTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[QUINI] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _quiniStrategy != null ? "INITIALIZED" : "NULL", quiniEnabled);
                    }
                }

                // STEP 4.13: LIBRA Event Entry (only at hourly boundary)
                var libraEnabled = config.GetValue<bool>("LibraEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_libraStrategy != null && libraEnabled)
                    {
                        _logger.LogInformation("[LIBRA] Running hourly event entry check...");
                        summary.LibraEntryChecked = true;
                        summary.LibraTradesEntered = await _libraStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[LIBRA] Entry check complete: {Trades} trades entered", summary.LibraTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[LIBRA] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _libraStrategy != null ? "INITIALIZED" : "NULL", libraEnabled);
                    }
                }

                // STEP 4.14: COOP Event Entry (only at hourly boundary)
                var coopEnabled = config.GetValue<bool>("CoopEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_coopStrategy != null && coopEnabled)
                    {
                        _logger.LogInformation("[COOP] Running hourly event entry check...");
                        summary.CoopEntryChecked = true;
                        summary.CoopTradesEntered = await _coopStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[COOP] Entry check complete: {Trades} trades entered", summary.CoopTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[COOP] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _coopStrategy != null ? "INITIALIZED" : "NULL", coopEnabled);
                    }
                }

                // STEP 4.15: YENI Event Entry (only at hourly boundary)
                var yeniEnabled = config.GetValue<bool>("YeniEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_yeniStrategy != null && yeniEnabled)
                    {
                        _logger.LogInformation("[YENI] Running hourly event entry check...");
                        summary.YeniEntryChecked = true;
                        summary.YeniTradesEntered = await _yeniStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[YENI] Entry check complete: {Trades} trades entered", summary.YeniTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[YENI] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _yeniStrategy != null ? "INITIALIZED" : "NULL", yeniEnabled);
                    }
                }

                // STEP 4.16: DUS Event Entry (only at hourly boundary)
                var dusEnabled = config.GetValue<bool>("DusEntry:Enabled", false);
                if (isHourlyBoundary)
                {
                    if (_dusStrategy != null && dusEnabled)
                    {
                        _logger.LogInformation("[DUS] Running hourly event entry check...");
                        summary.DusEntryChecked = true;
                        summary.DusTradesEntered = await _dusStrategy.CheckEventEntryAsync();
                        _logger.LogInformation("[DUS] Entry check complete: {Trades} trades entered", summary.DusTradesEntered);
                    }
                    else
                    {
                        _logger.LogInformation("[DUS] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                            _dusStrategy != null ? "INITIALIZED" : "NULL", dusEnabled);
                    }
                }

                // STEP 5: M15 Entry signal (every 15 minutes)
                var m15Enabled = config.GetValue<bool>("M15Entry:Enabled", true);
                if (_m15Strategy != null && m15Enabled)
                {
                    _logger.LogInformation("🟢 [M15] Running 15-minute entry check...");
                    summary.M15EntryChecked = true;
                    summary.M15TradesEntered = await _m15Strategy.CheckM15EntryAsync();
                    _logger.LogInformation("🟢 [M15] Entry check complete: {Trades} trades entered", summary.M15TradesEntered);
                }
                else
                {
                    _logger.LogInformation("🟢 [M15] SKIPPED - Strategy={Strategy}, ConfigEnabled={ConfigEnabled}",
                        _m15Strategy != null ? "INITIALIZED" : "NULL", m15Enabled);
                }

                summary.Success = true;
                LogCycleSummary(summary);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");

                await WaitUntilNext15MinuteAsync(stoppingToken);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error in TradingDecisionService main loop");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "TradingDecisionService Error",
                    ex.Message,
                    "TradingDecisionService.ExecuteAsync",
                    ex.StackTrace,
                    null);

                try
                {
                    await Task.Delay(TimeSpan.FromMinutes(1), stoppingToken);
                }
                catch (OperationCanceledException)
                {
                    break;
                }
            }
        }

        _logger.LogInformation("=== TradingDecisionService Stopped ===");
    }

    private async Task WaitUntilNext15MinuteAsync(CancellationToken stoppingToken)
    {
        var now = DateTime.UtcNow;
        // Calculate next 15-minute boundary (:00, :15, :30, :45)
        int currentMinute = now.Minute;
        int next15Min = ((currentMinute / 15) + 1) * 15;

        DateTime next15;
        if (next15Min >= 60)
        {
            // Next boundary is in the next hour
            next15 = new DateTime(now.Year, now.Month, now.Day, now.Hour, 0, 0, DateTimeKind.Utc).AddHours(1);
        }
        else
        {
            next15 = new DateTime(now.Year, now.Month, now.Day, now.Hour, next15Min, 0, DateTimeKind.Utc);
        }

        var delay = next15 - now;

        if (delay.TotalSeconds > 0)
        {
            _logger.LogDebug("Waiting {Minutes:F1} minutes until next 15-min boundary ({Next:HH:mm} UTC)",
                delay.TotalMinutes, next15);
            try
            {
                await Task.Delay(delay, stoppingToken);
            }
            catch (OperationCanceledException)
            {
                // Service is stopping
            }
        }
    }


    /// <summary>
    /// Fetch BOTH HOUR and MINUTE_15 candles from Capital.com and store in database
    /// </summary>
    private async Task<bool> FetchCandlesAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();

            // Credentials
            var apiKey = _configuration["CapitalCom:ApiKey"];
            var identifier = _configuration["CapitalCom:Identifier"];
            var password = _configuration["CapitalCom:Password"];

            if (string.IsNullOrEmpty(apiKey))
            {
                _logger.LogError("Capital.com credentials not configured in tradingsettings.json");
                return false;
            }

            // Login
            var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
            if (!authenticated)
            {
                _logger.LogError("Failed to authenticate with Capital.com");
                return false;
            }

            var cst = capitalComService.GetAuthToken();
            var securityToken = capitalComService.GetSecurityToken();

            // Fetch latest candles - on Sunday use 72h lookback to backfill Friday's missed candles
            var toDate = DateTime.UtcNow;
            var hoursToFetch = toDate.DayOfWeek == DayOfWeek.Sunday ? 72 : 2;
            var fromDate = toDate.AddHours(-hoursToFetch);

            // Get primary instrument from configuration
            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            // Build list of instruments: primary + any event entry instruments
            var instrumentSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { instrument };

            // Add GASBERT instrument if enabled
            var gasbertInstrument = _configuration["EventEntry:Gasbert:Instrument"];
            if (!string.IsNullOrEmpty(gasbertInstrument) && _configuration.GetValue<bool>("TradingDecision:GasbertEntry:Enabled", false))
                instrumentSet.Add(gasbertInstrument);

            // Add USOII instrument if enabled
            var usoiiInstrument = _configuration["EventEntry:Usoii:Instrument"];
            if (!string.IsNullOrEmpty(usoiiInstrument) && _configuration.GetValue<bool>("TradingDecision:UsoiiEntry:Enabled", false))
                instrumentSet.Add(usoiiInstrument);

            // Add LOI instrument if enabled
            var loiInstrument = _configuration["EventEntry:Loi:Instrument"];
            if (!string.IsNullOrEmpty(loiInstrument) && _configuration.GetValue<bool>("TradingDecision:LoiEntry:Enabled", false))
                instrumentSet.Add(loiInstrument);

            // Add GOI instrument if enabled
            var goiInstrument = _configuration["EventEntry:Goi:Instrument"];
            if (!string.IsNullOrEmpty(goiInstrument) && _configuration.GetValue<bool>("TradingDecision:GoiEntry:Enabled", false))
                instrumentSet.Add(goiInstrument);

            // Add SILVIO instrument if enabled
            var silvioInstrument = _configuration["EventEntry:Silvio:Instrument"];
            if (!string.IsNullOrEmpty(silvioInstrument) && _configuration.GetValue<bool>("TradingDecision:SilvioEntry:Enabled", false))
                instrumentSet.Add(silvioInstrument);

            // Add RUS instrument if enabled
            var rusInstrument = _configuration["EventEntry:Rus:Instrument"];
            if (!string.IsNullOrEmpty(rusInstrument) && _configuration.GetValue<bool>("TradingDecision:RusEntry:Enabled", false))
                instrumentSet.Add(rusInstrument);

            // Add QUINI instrument if enabled
            var quiniInstrument = _configuration["EventEntry:Quini:Instrument"];
            if (!string.IsNullOrEmpty(quiniInstrument) && _configuration.GetValue<bool>("TradingDecision:QuiniEntry:Enabled", false))
                instrumentSet.Add(quiniInstrument);

            // Add LIBRA instrument if enabled
            var libraInstrument = _configuration["EventEntry:Libra:Instrument"];
            if (!string.IsNullOrEmpty(libraInstrument) && _configuration.GetValue<bool>("TradingDecision:LibraEntry:Enabled", false))
                instrumentSet.Add(libraInstrument);

            // Add COOP instrument if enabled
            var coopInstrument = _configuration["EventEntry:Coop:Instrument"];
            if (!string.IsNullOrEmpty(coopInstrument) && _configuration.GetValue<bool>("TradingDecision:CoopEntry:Enabled", false))
                instrumentSet.Add(coopInstrument);

            // Add YENI instrument if enabled
            var yeniInstrument = _configuration["EventEntry:Yeni:Instrument"];
            if (!string.IsNullOrEmpty(yeniInstrument) && _configuration.GetValue<bool>("TradingDecision:YeniEntry:Enabled", false))
                instrumentSet.Add(yeniInstrument);

            // Add DUS instrument if enabled
            var dusInstrument = _configuration["EventEntry:Dus:Instrument"];
            if (!string.IsNullOrEmpty(dusInstrument) && _configuration.GetValue<bool>("TradingDecision:DusEntry:Enabled", false))
                instrumentSet.Add(dusInstrument);

            foreach (var inst in instrumentSet)
            {
                _logger.LogInformation("Fetching HOUR candles for {Inst}...", inst);
                await marketDataService.FetchAndStoreHistoricalDataAsync(
                    inst, "HOUR", fromDate, toDate, cst!, securityToken!);

                // Only fetch M15 for the primary instrument (event entry models only use H1)
                if (inst.Equals(instrument, StringComparison.OrdinalIgnoreCase))
                {
                    _logger.LogInformation("Fetching MINUTE_15 candles for {Inst}...", inst);
                    await marketDataService.FetchAndStoreHistoricalDataAsync(
                        inst, "MINUTE_15", fromDate, toDate, cst!, securityToken!);
                }
            }

            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching candles");
            return false;
        }
    }


    /// <summary>
    /// Validates that the latest M15 and H1 candles exist and are recent.
    /// Ensures DB contains FRESH candles for all configured instruments.
    /// </summary>
    private async Task<bool> ValidateCandlesInDatabaseAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();

            // Build instrument list (same logic as FetchCandlesAsync)
            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";
            var instrumentSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { instrument };
            var gasbertInstrument = _configuration["EventEntry:Gasbert:Instrument"];
            if (!string.IsNullOrEmpty(gasbertInstrument) && _configuration.GetValue<bool>("TradingDecision:GasbertEntry:Enabled", false))
                instrumentSet.Add(gasbertInstrument);
            var usoiiInstrument = _configuration["EventEntry:Usoii:Instrument"];
            if (!string.IsNullOrEmpty(usoiiInstrument) && _configuration.GetValue<bool>("TradingDecision:UsoiiEntry:Enabled", false))
                instrumentSet.Add(usoiiInstrument);
            var loiInstrument = _configuration["EventEntry:Loi:Instrument"];
            if (!string.IsNullOrEmpty(loiInstrument) && _configuration.GetValue<bool>("TradingDecision:LoiEntry:Enabled", false))
                instrumentSet.Add(loiInstrument);
            var goiInstrument = _configuration["EventEntry:Goi:Instrument"];
            if (!string.IsNullOrEmpty(goiInstrument) && _configuration.GetValue<bool>("TradingDecision:GoiEntry:Enabled", false))
                instrumentSet.Add(goiInstrument);
            var silvioInstrument = _configuration["EventEntry:Silvio:Instrument"];
            if (!string.IsNullOrEmpty(silvioInstrument) && _configuration.GetValue<bool>("TradingDecision:SilvioEntry:Enabled", false))
                instrumentSet.Add(silvioInstrument);
            var rusInstrument = _configuration["EventEntry:Rus:Instrument"];
            if (!string.IsNullOrEmpty(rusInstrument) && _configuration.GetValue<bool>("TradingDecision:RusEntry:Enabled", false))
                instrumentSet.Add(rusInstrument);
            var quiniInstrument = _configuration["EventEntry:Quini:Instrument"];
            if (!string.IsNullOrEmpty(quiniInstrument) && _configuration.GetValue<bool>("TradingDecision:QuiniEntry:Enabled", false))
                instrumentSet.Add(quiniInstrument);
            var libraInstrument = _configuration["EventEntry:Libra:Instrument"];
            if (!string.IsNullOrEmpty(libraInstrument) && _configuration.GetValue<bool>("TradingDecision:LibraEntry:Enabled", false))
                instrumentSet.Add(libraInstrument);
            var coopInstrument = _configuration["EventEntry:Coop:Instrument"];
            if (!string.IsNullOrEmpty(coopInstrument) && _configuration.GetValue<bool>("TradingDecision:CoopEntry:Enabled", false))
                instrumentSet.Add(coopInstrument);
            var yeniInstrument = _configuration["EventEntry:Yeni:Instrument"];
            if (!string.IsNullOrEmpty(yeniInstrument) && _configuration.GetValue<bool>("TradingDecision:YeniEntry:Enabled", false))
                instrumentSet.Add(yeniInstrument);
            var dusInstrument = _configuration["EventEntry:Dus:Instrument"];
            if (!string.IsNullOrEmpty(dusInstrument) && _configuration.GetValue<bool>("TradingDecision:DusEntry:Enabled", false))
                instrumentSet.Add(dusInstrument);

            var now = DateTime.UtcNow;

            foreach (var inst in instrumentSet)
            {
                _logger.LogDebug("Validating candles for instrument {Inst}", inst);

                // --- Validate MINUTE_15 (only for primary instrument) ---
                if (inst.Equals(instrument, StringComparison.OrdinalIgnoreCase))
                {
                    var m15Candles = await marketDataService
                        .GetHistoricalCandlesAsync(inst, "MINUTE_15",
                            now.AddHours(-2), now);

                    if (m15Candles.Count == 0)
                    {
                        _logger.LogWarning("No M15 candles found for {Inst}", inst);
                        return false;
                    }

                    var lastM15 = m15Candles.Last().Timestamp;

                    if (now - lastM15 > TimeSpan.FromMinutes(20))
                    {
                        _logger.LogWarning(
                            "M15 candle too old for {Inst}: last at {Ts:HH:mm}, now {Now:HH:mm}",
                            inst, lastM15, now);
                        return false;
                    }
                }

                // --- Validate HOUR ---
                var h1Candles = await marketDataService
                    .GetHistoricalCandlesAsync(inst, "HOUR",
                        now.AddHours(-3), now);

                if (h1Candles.Count == 0)
                {
                    _logger.LogWarning("No H1 candles found for {Inst}", inst);
                    return false;
                }

                var lastH1 = h1Candles.Last().Timestamp;

                if (now - lastH1 > TimeSpan.FromMinutes(90))
                {
                    _logger.LogWarning(
                        "H1 candle too old for {Inst}: last at {Ts:HH:mm}, now {Now:HH:mm}",
                        inst, lastH1, now);
                    return false;
                }

                _logger.LogDebug(
                    "Candle validation OK for {Inst}: H1 at {H1Time:HH:mm}",
                    inst, lastH1);
            }

            _logger.LogInformation("✓✓ All instruments validated successfully.");
            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error validating candles in database");
            return false;
        }
    }


    /// <summary>
    /// Validates that indicators are computed for the latest M15 and H1 candles
    /// for ALL configured instruments.
    /// Ensures indicator timestamps match latest candle timestamp
    /// and avoids trading on stale data.
    /// </summary>
    private async Task<bool> ValidateIndicatorsForLatestCandleAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            // Primary instrument needs full M15+H1 indicator validation
            // Event entry instruments (US100) only need H1 validation (indicators computed in Python)
            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            var now = DateTime.UtcNow;

            // Validate M15 + H1 for primary instrument
            _logger.LogDebug("Validating indicators for {Inst}", instrument);

            var m15Candles = await marketDataService.GetHistoricalCandlesAsync(
                                instrument, "MINUTE_15",
                                now.AddDays(-5), now);

            if (m15Candles.Count == 0)
            {
                _logger.LogWarning("No M15 candles found for {Inst}", instrument);
                return false;
            }

            var latestM15 = m15Candles.Last().Timestamp;

            var rsiM15 = indicatorService.CalculateRSI(m15Candles, 14);
            var ema9M15 = indicatorService.CalculateEMA(m15Candles, 9);
            var ema21M15 = indicatorService.CalculateEMA(m15Candles, 21);
            var ema50M15 = indicatorService.CalculateEMA(m15Candles, 50);
            var atrM15 = indicatorService.CalculateATR(m15Candles, 14);
            var bbM15 = indicatorService.CalculateBollingerBands(m15Candles, 20, 2);
            var macdM15 = indicatorService.CalculateMACD(m15Candles, 12, 26, 9);
            var adxM15 = indicatorService.CalculateADX(m15Candles, 14);

            if (!rsiM15.ContainsKey(latestM15) ||
                !ema9M15.ContainsKey(latestM15) ||
                !ema21M15.ContainsKey(latestM15) ||
                !ema50M15.ContainsKey(latestM15) ||
                !atrM15.ContainsKey(latestM15) ||
                !bbM15.ContainsKey(latestM15) ||
                !macdM15.ContainsKey(latestM15) ||
                !adxM15.ContainsKey(latestM15))
            {
                _logger.LogWarning("Indicators missing for latest M15 candle for {Inst} ({Time})",
                    instrument, latestM15);
                return false;
            }

            var h1Candles = await marketDataService.GetHistoricalCandlesAsync(
                                instrument, "HOUR",
                                now.AddDays(-60), now);

            if (h1Candles.Count == 0)
            {
                _logger.LogWarning("No H1 candles found for {Inst}", instrument);
                return false;
            }

            var latestH1 = h1Candles.Last().Timestamp;

            var rsiH1 = indicatorService.CalculateRSI(h1Candles, 14);
            var ema21H1 = indicatorService.CalculateEMA(h1Candles, 21);

            if (!rsiH1.ContainsKey(latestH1) || !ema21H1.ContainsKey(latestH1))
            {
                _logger.LogWarning("Indicators missing for latest H1 candle for {Inst} ({Time})",
                    instrument, latestH1);
                return false;
            }

            _logger.LogDebug("Indicators validated for {Inst}: M15={M15:HH:mm}, H1={H1:HH:mm}",
                instrument, latestM15, latestH1);

            // Event entry instruments: no indicator validation needed (Python service computes them)
            // We only need to ensure H1 candles exist (already validated in candle validation step)

            _logger.LogInformation("✓✓ All instruments have valid, fresh indicators.");
            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error validating indicators for latest candle");
            return false;
        }
    }

    private void LogCycleSummary(CycleSummary summary)
    {
        var duration = DateTime.UtcNow - summary.StartTime;
        _logger.LogInformation(
            "=== Cycle Summary ({Time:HH:mm} UTC) - Duration: {Dur:F1}s | " +
            "Candles: {Candles} | " +
            "H1: {H1} | H1MfeMl: {H1MfeMl} | GASBERT: {Gasbert} | USOII: {Usoii} | LOI: {Loi} | GOI: {Goi} | SILVIO: {Silvio} | RUS: {Rus} | " +
            "QUINI: {Quini} | LIBRA: {Libra} | COOP: {Coop} | YENI: {Yeni} | DUS: {Dus} | M15: {M15} ===",
            summary.StartTime, duration.TotalSeconds,
            summary.CandlesFetched ? "OK" : "FAILED",
            summary.H1EntryChecked ? summary.H1TradesEntered.ToString() : "N/A",
            summary.H1MfeMlEntryChecked ? summary.H1MfeMlTradesEntered.ToString() : "N/A",
            summary.GasbertEntryChecked ? summary.GasbertTradesEntered.ToString() : "N/A",
            summary.UsoiiEntryChecked ? summary.UsoiiTradesEntered.ToString() : "N/A",
            summary.LoiEntryChecked ? summary.LoiTradesEntered.ToString() : "N/A",
            summary.GoiEntryChecked ? summary.GoiTradesEntered.ToString() : "N/A",
            summary.SilvioEntryChecked ? summary.SilvioTradesEntered.ToString() : "N/A",
            summary.RusEntryChecked ? summary.RusTradesEntered.ToString() : "N/A",
            summary.QuiniEntryChecked ? summary.QuiniTradesEntered.ToString() : "N/A",
            summary.LibraEntryChecked ? summary.LibraTradesEntered.ToString() : "N/A",
            summary.CoopEntryChecked ? summary.CoopTradesEntered.ToString() : "N/A",
            summary.YeniEntryChecked ? summary.YeniTradesEntered.ToString() : "N/A",
            summary.DusEntryChecked ? summary.DusTradesEntered.ToString() : "N/A",
            summary.M15EntryChecked ? summary.M15TradesEntered.ToString() : "N/A"
        );

        // Build and broadcast cycle summary to SSE clients
        var dto = new CycleSummaryDto
        {
            Timestamp = DateTime.UtcNow,
            CycleTime = summary.StartTime.ToString("HH:mm"),
            IsHourlyCycle = summary.StartTime.Minute == 0,
            CandlesFetched = summary.CandlesFetched,
            Success = summary.Success,
            Models = new List<CycleModelResult>()
        };

        void AddModel(string deskName, bool checked_, int trades) =>
            dto.Models.Add(new CycleModelResult { ModelName = deskName, Checked = checked_, TradesEntered = trades });

        AddModel("H1",        summary.H1EntryChecked,       summary.H1TradesEntered);
        AddModel("H1_MFE_ML", summary.H1MfeMlEntryChecked,  summary.H1MfeMlTradesEntered);
        AddModel("GASBERT",   summary.GasbertEntryChecked,   summary.GasbertTradesEntered);
        AddModel("USOII",     summary.UsoiiEntryChecked,     summary.UsoiiTradesEntered);
        AddModel("LOI",       summary.LoiEntryChecked,       summary.LoiTradesEntered);
        AddModel("GOI",       summary.GoiEntryChecked,       summary.GoiTradesEntered);
        AddModel("SILVIO",    summary.SilvioEntryChecked,    summary.SilvioTradesEntered);
        AddModel("RUS",       summary.RusEntryChecked,       summary.RusTradesEntered);
        AddModel("QUINI",     summary.QuiniEntryChecked,     summary.QuiniTradesEntered);
        AddModel("LIBRA",     summary.LibraEntryChecked,     summary.LibraTradesEntered);
        AddModel("COOP",      summary.CoopEntryChecked,      summary.CoopTradesEntered);
        AddModel("YENI",      summary.YeniEntryChecked,      summary.YeniTradesEntered);
        AddModel("DUS",       summary.DusEntryChecked,       summary.DusTradesEntered);
        AddModel("M15",       summary.M15EntryChecked,       summary.M15TradesEntered);

        // Build ticker summary text
        var parts = new List<string> { $"CYCLE {summary.StartTime:HH:mm} UTC" };
        foreach (var m in dto.Models)
        {
            if (!m.Checked) continue;
            parts.Add(m.TradesEntered > 0 ? $"{m.ModelName} +{m.TradesEntered}" : $"{m.ModelName} PASS");
        }
        dto.SummaryText = string.Join("  |  ", parts);

        _ = _monitorHub.BroadcastCycleSummaryAsync(dto);
    }
}

public class OpenTradeRecord
{
    public long TradeId { get; set; }
    public string CapitalDealId { get; set; } = string.Empty;
    public string Instrument { get; set; } = string.Empty;
    public string Timeframe { get; set; } = string.Empty;
    public string Direction { get; set; } = string.Empty;
    public decimal EntryPrice { get; set; }
    public DateTime EntryTime { get; set; }
    public decimal Size { get; set; }
    public string? AccountId { get; set; }
    public string? MlModelVersion { get; set; }
    public string? EntryReason { get; set; }
    public int? DcaGroupId { get; set; }
    public int? DcaEntryNumber { get; set; }
}

public class DcaGroup
{
    public int GroupId { get; set; }
    public string Instrument { get; set; } = string.Empty;
    public string Direction { get; set; } = string.Empty;
    public string AccountId { get; set; } = string.Empty;
    public string GroupStatus { get; set; } = "BUILDING";
    public int MaxEntries { get; set; }
    public int EntriesFilled { get; set; }
    public long? Entry1TradeId { get; set; }
    public long? Entry2TradeId { get; set; }
    public long? Entry3TradeId { get; set; }
    public bool Entry2Triggered { get; set; }
    public bool Entry3Triggered { get; set; }
    public decimal? Entry1Price { get; set; }
    public decimal? Entry2Price { get; set; }
    public decimal? Entry3Price { get; set; }
    public decimal? Entry1Size { get; set; }
    public decimal? Entry2Size { get; set; }
    public decimal? Entry3Size { get; set; }
    public DateTime? Entry2FilledAt { get; set; }
    public DateTime? Entry3FilledAt { get; set; }
    public decimal AvgEntryPrice { get; set; }
    public decimal TotalSize { get; set; }
    public decimal InitialAtr { get; set; }
    public decimal HardStopPrice { get; set; }
    public DateTime CreatedAt { get; set; }
}

public class CycleSummary
{
    public DateTime StartTime { get; set; }
    public bool Success { get; set; }
    public bool CandlesFetched { get; set; }
    public bool H1EntryChecked { get; set; }
    public int H1TradesEntered { get; set; }
    public bool H1MfeMlEntryChecked { get; set; }
    public int H1MfeMlTradesEntered { get; set; }
    public bool GasbertEntryChecked { get; set; }
    public int GasbertTradesEntered { get; set; }
    public bool UsoiiEntryChecked { get; set; }
    public int UsoiiTradesEntered { get; set; }
    public bool LoiEntryChecked { get; set; }
    public int LoiTradesEntered { get; set; }
    public bool GoiEntryChecked { get; set; }
    public int GoiTradesEntered { get; set; }
    public bool SilvioEntryChecked { get; set; }
    public int SilvioTradesEntered { get; set; }
    public bool RusEntryChecked { get; set; }
    public int RusTradesEntered { get; set; }
    public bool QuiniEntryChecked { get; set; }
    public int QuiniTradesEntered { get; set; }
    public bool LibraEntryChecked { get; set; }
    public int LibraTradesEntered { get; set; }
    public bool CoopEntryChecked { get; set; }
    public int CoopTradesEntered { get; set; }
    public bool YeniEntryChecked { get; set; }
    public int YeniTradesEntered { get; set; }
    public bool DusEntryChecked { get; set; }
    public int DusTradesEntered { get; set; }
    public bool M15EntryChecked { get; set; }
    public int M15TradesEntered { get; set; }
}
