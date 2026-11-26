using TradeLab.Core.DTOs;
using TradeLab.Core.Interfaces;
using TradeLab.Core.Models;
using Microsoft.Data.SqlClient;
using Microsoft.Extensions.DependencyInjection;
using Dapper;

namespace TradeLab.Services.LiveStrategies;

/// <summary>
/// Result of the pre-trade trend/distance check. Returns both filter verdicts + the
/// indicator snapshot so the caller can gate each filter independently and forward
/// everything to the analyst service.
/// </summary>
public class TrendAlignmentResult
{
    public bool CouldEvaluate { get; set; } = true;
    public FilterVerdict CounterTrend { get; set; } = new();
    public FilterVerdict Ema9Distance { get; set; } = new();
    public decimal Ema9 { get; set; }
    public decimal Ema21 { get; set; }
    public decimal Ema50 { get; set; }
    public decimal Atr { get; set; }
    public decimal CurrentPrice { get; set; }
}

/// <summary>
/// Event Entry Strategy — thin wrapper around Python ML service.
/// All ML logic (indicators, event detection, scoring) lives in Python.
/// C# only handles: call ML service → check open trades → place trade → save to DB → notify.
///
/// Used by:
///   - GASBERT (Natural Gas): MOMENTUM_EXPANSION + SWEEP_RECLAIM dual-gate hybrid
///   - USOII (US100): 8 event types, single XGBoost classifier
///   - QUINI (US500), LOI, GOI, SILVIO, RUS, LIBRA, COOP, YENI
/// </summary>
public class EventEntryStrategy
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<EventEntryStrategy> _logger;
    private readonly IConfiguration _configuration;
    private readonly SmsNotificationService _smsService;
    private readonly PositionMonitorHub _monitorHub;
    private readonly string _connectionString;

    // Configuration
    private readonly string _instrument;
    private readonly string _modelName;
    private readonly string _accountId;
    private readonly string _accountLabel;
    private readonly decimal _positionSize;
    private readonly decimal _initialCapital;
    private readonly bool _dcaEnabled;
    private readonly string _strategyKey;  // e.g. "GasbertEntry" — used for TradingDecision:<key>:* lookups

    // Track last analyzed candle to avoid duplicate entries
    private DateTime _lastAnalyzedCandle = DateTime.MinValue;

    public EventEntryStrategy(
        IServiceProvider serviceProvider,
        ILogger<EventEntryStrategy> logger,
        IConfiguration configuration,
        SmsNotificationService smsService,
        PositionMonitorHub monitorHub,
        string configSection)
    {
        _serviceProvider = serviceProvider;
        _logger = logger;
        _configuration = configuration;
        _smsService = smsService;
        _monitorHub = monitorHub;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");

        // Read config from EventEntry:<configSection> (e.g., EventEntry:Gasbert)
        var section = _configuration.GetSection($"EventEntry:{configSection}");
        _instrument = section["Instrument"] ?? throw new InvalidOperationException($"EventEntry:{configSection}:Instrument not configured");
        _modelName = section["ModelName"] ?? "unknown";
        _accountId = section["AccountId"] ?? throw new InvalidOperationException($"EventEntry:{configSection}:AccountId not configured");
        _accountLabel = section["AccountLabel"] ?? configSection;
        _positionSize = section.GetValue<decimal>("PositionSize", 1);
        _initialCapital = section.GetValue<decimal>("InitialCapital", 0);
        _dcaEnabled = section.GetValue<bool>("DcaEnabled", false) && _configuration.GetValue<bool>("DCA:Enabled", false);
        _strategyKey = $"{configSection}Entry";

        _logger.LogInformation("EventEntryStrategy initialized: {Model} | {Instrument} | Account={Label} ({Id}) | Size={Size} | DCA={DCA}",
            _modelName, _instrument, _accountLabel, _accountId, _positionSize, _dcaEnabled);
    }

    /// <summary>
    /// Check for event entry signal — called every hour at :00.
    /// Returns number of trades entered (0 or 1).
    /// </summary>
    public async Task<int> CheckEventEntryAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var mlService = scope.ServiceProvider.GetRequiredService<MLPredictionService>();

            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            _logger.LogInformation("[{Model}] Event entry check started | {Instrument} | Account={Label}",
                _modelName, _instrument, _accountLabel);

            // 1. Call Python ML service
            var prediction = await mlService.PredictEventEntryAsync(_instrument);

            if (prediction == null)
            {
                _logger.LogWarning("[{Model}] ML service returned null", _modelName);
                return 0;
            }

            if (!prediction.Success)
            {
                _logger.LogWarning("[{Model}] ML service returned failure: {Reason}", _modelName, prediction.Reason);
                return 0;
            }

            // Log prediction details
            _logger.LogInformation("[{Model}] Events detected: [{Events}]",
                _modelName, string.Join(", ", prediction.DetectedEvents ?? new List<string>()));

            if (!prediction.ShouldEnter)
            {
                _logger.LogInformation("[{Model}] No entry signal: {Reason}", _modelName, prediction.Reason);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                return 0;
            }

            _logger.LogInformation("[{Model}] ENTRY SIGNAL: {Direction} via {EventType} | Score={Score} | Threshold={Threshold}",
                _modelName, prediction.Direction, prediction.EventType,
                prediction.Score, prediction.ThresholdUsed);

            if (prediction.RegressionValue.HasValue)
            {
                _logger.LogInformation("[{Model}] Regression value: {RegValue}", _modelName, prediction.RegressionValue);
            }

            // 2. Validate direction
            if (string.IsNullOrEmpty(prediction.Direction) ||
                (prediction.Direction != "BUY" && prediction.Direction != "SELL"))
            {
                _logger.LogWarning("[{Model}] Invalid direction: {Direction}", _modelName, prediction.Direction);
                return 0;
            }

            // 3. Check for existing open trade on this account+instrument
            var existingTrade = await CheckExistingOpenTradeAsync();
            if (existingTrade != null)
            {
                _logger.LogInformation("[{Model}] Already has open {Direction} trade (TradeId={TradeId}), skipping",
                    _modelName, existingTrade.Direction, existingTrade.TradeId);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                return 0;
            }

            // 4. EMA trend/distance filters — compute verdicts always; gate each based on per-strategy toggle
            bool counterTrendGateEnabled = _configuration.GetValue<bool>($"TradingDecision:{_strategyKey}:CounterTrendFilter", false);
            bool ema9DistanceGateEnabled = _configuration.GetValue<bool>($"TradingDecision:{_strategyKey}:Ema9DistanceFilter", false);

            var trendCheck = await CheckTrendAlignmentAsync(prediction.Direction!);

            if (trendCheck.CouldEvaluate)
            {
                if (counterTrendGateEnabled && trendCheck.CounterTrend.WouldHave == "FAIL")
                {
                    _logger.LogWarning("[{Model}] 🚫 COUNTER-TREND REJECTED (gate ON): {Direction} blocked", _modelName, prediction.Direction);
                    _monitorHub.AddBlockedSignal(new BlockedSignal
                    {
                        Timestamp = DateTime.UtcNow, Model = _modelName.Split('_')[0], Instrument = _instrument,
                        Direction = prediction.Direction!, EventType = prediction.EventType ?? "", Score = prediction.Score ?? 0,
                        Reason = "Counter-trend"
                    });
                    _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                    return 0;
                }

                if (ema9DistanceGateEnabled && trendCheck.Ema9Distance.WouldHave == "FAIL")
                {
                    _logger.LogWarning("[{Model}] 🚫 EMA9 DISTANCE REJECTED (gate ON): {Direction} blocked — {Detail}",
                        _modelName, prediction.Direction, trendCheck.Ema9Distance.Detail);
                    _monitorHub.AddBlockedSignal(new BlockedSignal
                    {
                        Timestamp = DateTime.UtcNow, Model = _modelName.Split('_')[0], Instrument = _instrument,
                        Direction = prediction.Direction!, EventType = prediction.EventType ?? "", Score = prediction.Score ?? 0,
                        Reason = trendCheck.Ema9Distance.Detail ?? "EMA9 distance"
                    });
                    _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                    return 0;
                }
            }

            // 5. Cooldown check — no re-entry same instrument+direction within 3 hours
            {
                var cooldownHours = 3;
                var lastClosed = await GetLastClosedTradeTimeAsync(prediction.Direction!);
                if (lastClosed.HasValue && (DateTime.UtcNow - lastClosed.Value).TotalHours < cooldownHours)
                {
                    var remaining = TimeSpan.FromHours(cooldownHours) - (DateTime.UtcNow - lastClosed.Value);
                    _logger.LogWarning("[{Model}] 🕐 COOLDOWN: {Direction} blocked — last {Instrument} {Direction} closed {Ago:F1}h ago, {Remaining:F0}min remaining",
                        _modelName, prediction.Direction, _instrument, prediction.Direction,
                        (DateTime.UtcNow - lastClosed.Value).TotalHours, remaining.TotalMinutes);
                    _monitorHub.AddBlockedSignal(new BlockedSignal
                    {
                        Timestamp = DateTime.UtcNow, Model = _modelName.Split('_')[0], Instrument = _instrument,
                        Direction = prediction.Direction!, EventType = prediction.EventType ?? "", Score = prediction.Score ?? 0,
                        Reason = $"Cooldown ({remaining.TotalMinutes:F0}min left)"
                    });
                    _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                    return 0;
                }
            }

            // 6. Compute full indicators (ADX, RSI, etc.) BEFORE the analyst call so
            // the reviewer can apply its chop-detection rule (signal-TF ADX < 15 → BLOCK).
            // trendCheck only gives EMA+crude-ATR; without ADX/RSI the reviewer flagged
            // every event-strategy signal as "Signal-TF ADX is null — cannot verify".
            // Cached here and reused by PlaceEventEntryTradeAsync to avoid recomputing.
            var entryIndicators = await CalculateEntryIndicatorsAsync(scope);

            // 6. Analyst review — honor BLOCK
            // Pull risk-management context from config so the agent knows the actual target/stop
            // distances and the broker-enforced holding cap. This is what shapes "is target
            // reachable in the holding window?" reasoning vs. just "is structure valid?".
            var instrCfgPath = $"PositionMonitor:InstrumentConfig:{_instrument}";
            var takeProfitR = _configuration.GetValue<decimal?>($"{instrCfgPath}:TakeProfitR");
            var stopLossR = _configuration.GetValue<decimal>("DCA:HardStopR", 1.5m);
            // Capital.com auto-closes .NET-placed event/H1MfeMl trades at ~120 min (broker-side).
            var maxHoldingMinutes = 120;
            decimal volumeVal = entryIndicators.Volume ?? 0m;
            decimal volumeSmaVal = entryIndicators.VolumeSma ?? 0m;
            decimal? volumeRatio = (volumeSmaVal > 0 && volumeVal > 0)
                ? Math.Round(volumeVal / volumeSmaVal, 3)
                : (decimal?)null;

            var analystReq = new AnalystRequest
            {
                Signal = new SignalPayload
                {
                    Strategy = _modelName,
                    Instrument = _instrument,
                    Direction = prediction.Direction!,
                    EntryPrice = trendCheck.CurrentPrice,
                    PositionSize = _positionSize,
                    Account = new AccountPayload { Id = _accountId, Label = _accountLabel },
                    TriggeredAt = DateTime.UtcNow.ToString("o"),
                    Indicators = new IndicatorsPayload
                    {
                        Ema9 = entryIndicators.Ema9 ?? trendCheck.Ema9,
                        Ema21 = entryIndicators.Ema21 ?? trendCheck.Ema21,
                        Ema50 = entryIndicators.Ema50 ?? trendCheck.Ema50,
                        Atr = entryIndicators.Atr ?? trendCheck.Atr,
                        Adx = entryIndicators.Adx,
                        Rsi14 = entryIndicators.Rsi,
                        VolumeRatio = volumeRatio,
                        TakeProfitR = takeProfitR,
                        StopLossR = stopLossR,
                        MaxHoldingMinutes = maxHoldingMinutes
                    },
                    MlOutput = new MlOutputPayload
                    {
                        Model = _modelName,
                        Confidence = prediction.Score.HasValue ? (decimal)prediction.Score.Value : 0m,
                        ExpectedMfeUsd = prediction.RegressionValue.HasValue ? (decimal)prediction.RegressionValue.Value : null,
                        EventType = prediction.EventType
                    },
                    EntryReason = $"{_modelName}_{prediction.EventType}_{prediction.Direction}_Score{prediction.Score:F2}",
                    ExpectedHoldingMinutes = maxHoldingMinutes
                },
                FilterResults = new FilterResults
                {
                    CounterTrend = trendCheck.CouldEvaluate ? trendCheck.CounterTrend : new FilterVerdict { EnabledAsGate = counterTrendGateEnabled, WouldHave = "PASS", Detail = "check skipped — insufficient candles" },
                    Ema9Distance = trendCheck.CouldEvaluate ? trendCheck.Ema9Distance : new FilterVerdict { EnabledAsGate = ema9DistanceGateEnabled, WouldHave = "PASS", Detail = "check skipped — insufficient candles" }
                },
                Context = new SignalContext
                {
                    DcaGroupState = _dcaEnabled ? "entry_1_of_3" : null
                }
            };

            try
            {
                using var analystScope = _serviceProvider.CreateScope();
                var analyst = analystScope.ServiceProvider.GetRequiredService<IAnalystReviewer>();
                var verdict = await analyst.ReviewAsync(analystReq);

                _logger.LogInformation("[{Model}] 🧠 ANALYST {Verdict} (conf={Conf:P0}, lat={Ms}ms, tools={Tools}): {Reason}",
                    _modelName, verdict.Verdict, verdict.Confidence, verdict.LatencyMs, verdict.ToolsUsed ?? 0, verdict.Reasoning);

                if (verdict.Verdict == "BLOCK")
                {
                    _logger.LogWarning("[{Model}] 🚫 ANALYST BLOCKED {Direction} on {Instrument}: {Reason}",
                        _modelName, prediction.Direction, _instrument, verdict.Reasoning);
                    if (verdict.RedFlags.Length > 0)
                        _logger.LogWarning("[{Model}] Red flags: {Flags}", _modelName, string.Join(" | ", verdict.RedFlags));
                    _monitorHub.AddBlockedSignal(new BlockedSignal
                    {
                        Timestamp = DateTime.UtcNow, Model = _modelName.Split('_')[0], Instrument = _instrument,
                        Direction = prediction.Direction!, EventType = prediction.EventType ?? "", Score = prediction.Score ?? 0,
                        Reason = $"Analyst BLOCK: {verdict.Reasoning.Substring(0, Math.Min(80, verdict.Reasoning.Length))}"
                    });
                    _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                    return 0;
                }
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "[{Model}] ⚠️  Analyst call threw — proceeding fail-open", _modelName);
            }

            // 7. Place trade (reuse already-computed entryIndicators to avoid duplicate calc)
            await PlaceEventEntryTradeAsync(prediction, entryIndicators);

            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            return 1;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[{Model}] Error in CheckEventEntryAsync", _modelName);
            return 0;
        }
    }

    /// <summary>
    /// Place event entry trade on Capital.com
    /// </summary>
    private async Task PlaceEventEntryTradeAsync(EventEntryPrediction prediction, EntryIndicators? precomputedIndicators = null)
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

            // Switch to target account
            var switched = await capitalComService.SwitchAccountAsync(_accountId);
            if (!switched)
            {
                _logger.LogError("[{Model}] Failed to switch to account {Label} ({Id})",
                    _modelName, _accountLabel, _accountId);
                return;
            }

            // DCA: Entry 1 gets first split percentage of full size
            decimal positionSize = _positionSize;
            int[] dcaSizeSplit = new[] { 40, 30, 30 };
            if (_dcaEnabled)
            {
                dcaSizeSplit = _configuration.GetSection("DCA:SizeSplitPct").Get<int[]>() ?? new[] { 40, 30, 30 };
                positionSize = Math.Round(_positionSize * dcaSizeSplit[0] / 100m, 2);
                if (positionSize <= 0) positionSize = _positionSize; // Fallback if split too small
            }

            _logger.LogInformation("[{Model}] [{Label}] Opening {Direction} position: Size={Size}{DcaInfo}, Instrument={Instrument}",
                _modelName, _accountLabel, prediction.Direction, positionSize,
                _dcaEnabled ? $" (DCA {dcaSizeSplit[0]}% of {_positionSize})" : "", _instrument);

            // Place market order
            var response = await capitalComService.CreatePositionAsync(
                _instrument,
                prediction.Direction!,
                positionSize,
                stopLevel: null,
                profitLevel: null
            );

            if (response.DealReference != null)
            {
                await Task.Delay(2000);  // Wait for deal confirmation

                var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);

                if (confirmation.DealStatus == "ACCEPTED")
                {
                    var workingOrderId = confirmation.DealId ?? confirmation.AffectedDeals?.FirstOrDefault()?.DealId;

                    if (string.IsNullOrEmpty(workingOrderId))
                    {
                        _logger.LogError("[{Model}] No dealId in confirmation", _modelName);
                        return;
                    }

                    // Get actual position DealId
                    await Task.Delay(1000);
                    var allPositions = await capitalComService.GetAllPositionsAsync();

                    var actualPosition = allPositions.Positions.FirstOrDefault(p =>
                        p.WorkingOrderId != null && p.WorkingOrderId.Equals(workingOrderId, StringComparison.OrdinalIgnoreCase));

                    if (actualPosition == null)
                    {
                        actualPosition = allPositions.Positions.FirstOrDefault(p =>
                            p.Epic.Equals(_instrument, StringComparison.OrdinalIgnoreCase) &&
                            p.Direction.Equals(prediction.Direction, StringComparison.OrdinalIgnoreCase));
                    }

                    if (actualPosition == null)
                    {
                        _logger.LogError("[{Model}] Could not find position on Capital.com for {Instrument}",
                            _modelName, _instrument);
                        return;
                    }

                    var dealId = actualPosition.DealId;
                    decimal entryPrice = confirmation.Level != 0 ? confirmation.Level : (decimal)(prediction.EntryPrice ?? 0);

                    _logger.LogInformation("[{Model}] Trade ACCEPTED: DealId={DealId}, Price={Price}",
                        _modelName, dealId, entryPrice);

                    // Reuse precomputed indicators from the pre-analyst step if available;
                    // otherwise compute now (shouldn't happen in the normal flow).
                    var indicators = precomputedIndicators ?? await CalculateEntryIndicatorsAsync(scope);

                    // Save to database
                    var tradeId = await SaveTradeToDatabaseAsync(
                        dealId, prediction.Direction!, entryPrice, prediction, positionSize, indicators);

                    // DCA: create group and link trade
                    if (_dcaEnabled && tradeId > 0)
                    {
                        await CreateDcaGroupAsync(tradeId, prediction.Direction!, entryPrice, positionSize, dcaSizeSplit[0]);
                    }

                    // SMS notification
                    string entryReason = $"{_modelName}_{prediction.EventType}_{prediction.Direction}_Score{prediction.Score:F2}";
                    await _smsService.SendTradeEntryNotificationAsync(
                        $"Event Entry ({_accountLabel})",
                        _instrument,
                        prediction.Direction!,
                        entryPrice,
                        positionSize,
                        entryReason);
                }
                else
                {
                    _logger.LogError("[{Model}] Trade REJECTED: Status={Status}", _modelName, confirmation.DealStatus);
                }
            }
            else
            {
                _logger.LogError("[{Model}] Failed to place trade", _modelName);
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[{Model}] Error placing event entry trade", _modelName);
        }
    }

    /// <summary>
    /// Calculate entry indicators (EMA, RSI, ATR, BB, MACD, ADX, Volume) from hourly candles.
    /// Returns null values if calculation fails — trade is still saved without indicators.
    /// </summary>
    private async Task<EntryIndicators> CalculateEntryIndicatorsAsync(IServiceScope scope)
    {
        try
        {
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var fromDate = DateTime.UtcNow.AddDays(-60);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(_instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 50)
            {
                _logger.LogWarning("[{Model}] Not enough candles for indicators: {Count}", _modelName, candles.Count);
                return new EntryIndicators();
            }

            var latestTs = candles[^1].Timestamp;
            var ema9 = indicatorService.CalculateEMA(candles, 9);
            var ema21 = indicatorService.CalculateEMA(candles, 21);
            var ema50 = indicatorService.CalculateEMA(candles, 50);
            var rsi = indicatorService.CalculateRSI(candles, 14);
            var adx = indicatorService.CalculateADX(candles, 14);
            var atr = indicatorService.CalculateATR(candles, 14);
            var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);
            var volume = candles[^1].Volume;
            var volumeSma = candles.Count >= 20
                ? candles.TakeLast(20).Average(c => c.Volume ?? 0m)
                : 0m;

            var result = new EntryIndicators();
            if (ema9.ContainsKey(latestTs)) result.Ema9 = ema9[latestTs];
            if (ema21.ContainsKey(latestTs)) result.Ema21 = ema21[latestTs];
            if (ema50.ContainsKey(latestTs)) result.Ema50 = ema50[latestTs];
            if (rsi.ContainsKey(latestTs)) result.Rsi = rsi[latestTs];
            if (adx.ContainsKey(latestTs)) result.Adx = adx[latestTs];
            if (atr.ContainsKey(latestTs)) result.Atr = atr[latestTs];
            if (bb.ContainsKey(latestTs))
            {
                result.BbUpper = bb[latestTs].Upper;
                result.BbMiddle = bb[latestTs].Middle;
                result.BbLower = bb[latestTs].Lower;
                result.BbWidth = bb[latestTs].Width;
            }
            if (macd.ContainsKey(latestTs))
            {
                result.Macd = macd[latestTs].MACD;
                result.MacdSignal = macd[latestTs].Signal;
                result.MacdHistogram = macd[latestTs].Histogram;
            }
            result.Volume = volume ?? 0m;
            result.VolumeSma = volumeSma;
            result.VolumeRatio = volumeSma > 0 ? (volume ?? 0m) / volumeSma : 1m;

            _logger.LogInformation("[{Model}] Entry indicators calculated: EMA9={Ema9:F4}, EMA21={Ema21:F4}, RSI={Rsi:F1}, ATR={Atr:F4}",
                _modelName, result.Ema9, result.Ema21, result.Rsi, result.Atr);

            return result;
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "[{Model}] Failed to calculate entry indicators, saving trade without them", _modelName);
            return new EntryIndicators();
        }
    }

    /// <summary>
    /// Save event entry trade to database with resolution = HOUR_EVENT_ENTRY
    /// </summary>
    private async Task<long> SaveTradeToDatabaseAsync(
        string dealId, string direction, decimal entryPrice,
        EventEntryPrediction prediction, decimal positionSize,
        EntryIndicators ind)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var sql = @"
            INSERT INTO trades (user_id, bot_id, tradingview_trade_id, capital_deal_id, instrument, timeframe, direction,
                               entry_price, entry_time, entry_reason, size, status, account_id,
                               entry_ema9, entry_ema21, entry_ema50, entry_rsi,
                               entry_atr, entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
                               entry_macd, entry_macd_signal, entry_macd_histogram, entry_adx,
                               entry_volume, entry_volume_sma, entry_volume_ratio,
                               ml_approved, ml_confidence, ml_model_version,
                               created_at)
            VALUES (1, 1, @TradingViewTradeId, @DealId, @Instrument, @Timeframe, @Direction,
                   @EntryPrice, @EntryTime, @EntryReason, @Size, 'OPEN', @AccountId,
                   @EntryEma9, @EntryEma21, @EntryEma50, @EntryRsi,
                   @EntryAtr, @EntryBbUpper, @EntryBbMiddle, @EntryBbLower, @EntryBbWidth,
                   @EntryMacd, @EntryMacdSignal, @EntryMacdHistogram, @EntryAdx,
                   @EntryVolume, @EntryVolumeSma, @EntryVolumeRatio,
                   1, @MlConfidence, @MlModelVersion,
                   GETUTCDATE());
            SELECT CAST(SCOPE_IDENTITY() as bigint);";

            string entryReason = $"{prediction.EventType}|S={prediction.Score:F2}|T={prediction.ThresholdUsed}";
            if (prediction.RegressionValue.HasValue)
                entryReason += $"|R={prediction.RegressionValue:F2}";
            entryReason += $"|E=[{string.Join(",", prediction.DetectedEvents ?? new List<string>())}]";
            if (entryReason.Length > 100) entryReason = entryReason[..100];

            var tradeId = await connection.ExecuteScalarAsync<long>(sql, new
            {
                TradingViewTradeId = $"EVENT_ENTRY_{dealId}",
                DealId = dealId,
                Instrument = _instrument,
                Timeframe = "HOUR_EVENT_ENTRY",
                Direction = direction,
                EntryPrice = entryPrice,
                EntryTime = DateTime.UtcNow,
                EntryReason = entryReason,
                Size = positionSize,
                AccountId = _accountId,
                MlConfidence = (decimal)(prediction.Score ?? 0),
                MlModelVersion = _modelName,
                EntryEma9 = ind.Ema9,
                EntryEma21 = ind.Ema21,
                EntryEma50 = ind.Ema50,
                EntryRsi = ind.Rsi,
                EntryAtr = ind.Atr,
                EntryBbUpper = ind.BbUpper,
                EntryBbMiddle = ind.BbMiddle,
                EntryBbLower = ind.BbLower,
                EntryBbWidth = ind.BbWidth,
                EntryMacd = ind.Macd,
                EntryMacdSignal = ind.MacdSignal,
                EntryMacdHistogram = ind.MacdHistogram,
                EntryAdx = ind.Adx,
                EntryVolume = ind.Volume,
                EntryVolumeSma = ind.VolumeSma,
                EntryVolumeRatio = ind.VolumeRatio,
            });

            _logger.LogInformation("[{Model}] Trade saved to DB: TradeId={TradeId}, DealId={DealId}",
                _modelName, tradeId, dealId);

            return tradeId;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[{Model}] Error saving trade to database", _modelName);
            return 0;
        }
    }

    /// <summary>
    /// Entry indicator values — all nullable so trade saves even if indicators fail.
    /// </summary>
    private class EntryIndicators
    {
        public decimal? Ema9 { get; set; }
        public decimal? Ema21 { get; set; }
        public decimal? Ema50 { get; set; }
        public decimal? Rsi { get; set; }
        public decimal? Atr { get; set; }
        public decimal? BbUpper { get; set; }
        public decimal? BbMiddle { get; set; }
        public decimal? BbLower { get; set; }
        public decimal? BbWidth { get; set; }
        public decimal? Macd { get; set; }
        public decimal? MacdSignal { get; set; }
        public decimal? MacdHistogram { get; set; }
        public decimal? Adx { get; set; }
        public decimal? Volume { get; set; }
        public decimal? VolumeSma { get; set; }
        public decimal? VolumeRatio { get; set; }
    }

    /// <summary>
    /// Create DCA group for Entry 1 — computes ATR, creates group row, links trade
    /// </summary>
    private async Task CreateDcaGroupAsync(long tradeId, string direction, decimal entryPrice, decimal entrySize, int sizePct)
    {
        try
        {
            var atr = await ComputeCurrentAtrAsync();
            if (atr <= 0)
            {
                _logger.LogWarning("[{Model}] DCA: ATR=0, skipping DCA group creation (trade placed with split size {Size})",
                    _modelName, entrySize);
                return;
            }

            var maxEntries = _configuration.GetValue<int>("DCA:MaxEntries", 3);
            var hardStopR = _configuration.GetValue<decimal>("DCA:HardStopR", 1.5m);
            decimal hardStopPrice = direction == "BUY"
                ? entryPrice - (hardStopR * atr)
                : entryPrice + (hardStopR * atr);

            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var dcaGroupId = await connection.ExecuteScalarAsync<int>(@"
                INSERT INTO dca_groups (instrument, direction, account_id, group_status, max_entries, entries_filled,
                    entry1_price, entry1_size, entry1_trade_id, avg_entry_price, total_size, initial_atr, hard_stop_price)
                VALUES (@Instrument, @Direction, @AccountId, 'BUILDING', @MaxEntries, 1,
                    @EntryPrice, @Size, @TradeId, @EntryPrice, @Size, @Atr, @HardStopPrice);
                SELECT CAST(SCOPE_IDENTITY() as int);",
                new
                {
                    Instrument = _instrument,
                    Direction = direction,
                    AccountId = _accountId,
                    MaxEntries = maxEntries,
                    EntryPrice = entryPrice,
                    Size = entrySize,
                    TradeId = tradeId,
                    Atr = atr,
                    HardStopPrice = hardStopPrice
                });

            // Update trade with DCA fields
            await connection.ExecuteAsync(@"
                UPDATE trades SET dca_group_id = @GroupId, dca_entry_number = 1,
                    dca_size_pct = @SizePct, entry_build_phase = 'BUILDING'
                WHERE trade_id = @TradeId",
                new { GroupId = dcaGroupId, SizePct = (decimal)sizePct, TradeId = tradeId });

            _logger.LogInformation("[{Model}] DCA Group #{GroupId} created: {Dir} {Instrument} | ATR={Atr:F4} | HardStop={Stop:F4} | Entry 1 size={Size}",
                _modelName, dcaGroupId, direction, _instrument, atr, hardStopPrice, entrySize);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[{Model}] Error creating DCA group", _modelName);
        }
    }

    /// <summary>
    /// Compute current 14-period ATR from hourly candles
    /// </summary>
    private async Task<decimal> ComputeCurrentAtrAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var fromDate = DateTime.UtcNow.AddDays(-30);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(_instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 20)
            {
                _logger.LogWarning("[{Model}] Not enough candles for ATR ({Count})", _modelName, candles.Count);
                return 0m;
            }

            var atrValues = indicatorService.CalculateATR(candles, 14);
            var latestTs = candles.Last().Timestamp;
            return atrValues.ContainsKey(latestTs) ? atrValues[latestTs] : 0m;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[{Model}] Error computing ATR", _modelName);
            return 0m;
        }
    }

    /// <summary>
    /// Evaluate both filters (counter-trend + EMA9 distance) and return structured verdicts
    /// so the caller can gate each one independently. Never throws — on failure, sets
    /// CouldEvaluate=false and returns. BUY requires EMA9 > EMA21 > EMA50.
    /// </summary>
    private async Task<TrendAlignmentResult> CheckTrendAlignmentAsync(string direction)
    {
        var result = new TrendAlignmentResult { CouldEvaluate = false };
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var sql = @"
                SELECT TOP 60 close_price
                FROM historical_candles
                WHERE epic = @Epic AND resolution = 'HOUR'
                ORDER BY timestamp DESC";

            var closes = (await connection.QueryAsync<decimal>(sql, new { Epic = _instrument })).ToList();

            if (closes.Count < 50)
            {
                _logger.LogWarning("[{Model}] Not enough candles for trend check: {Count}", _modelName, closes.Count);
                return result; // CouldEvaluate=false
            }

            closes.Reverse();

            decimal Ema(List<decimal> data, int period)
            {
                decimal e = data[0];
                decimal k = 2m / (period + 1);
                for (int i = 1; i < data.Count; i++)
                    e = data[i] * k + e * (1 - k);
                return e;
            }

            var ema9 = Ema(closes, 9);
            var ema21 = Ema(closes, 21);
            var ema50 = Ema(closes, 50);
            var currentPrice = closes[^1];

            bool aligned = direction == "BUY"
                ? ema9 > ema21 && ema21 > ema50 && currentPrice > ema9
                : ema50 > ema21 && ema21 > ema9 && currentPrice < ema9;

            // ATR approx from close changes (last 14)
            decimal sumTR = 0;
            for (int i = closes.Count - 14; i < closes.Count; i++)
                sumTR += Math.Abs(closes[i] - closes[i - 1]);
            decimal atr = sumTR / 14m;

            decimal ema9Distance = Math.Abs(currentPrice - ema9);
            decimal distanceInAtr = atr > 0 ? ema9Distance / atr : 0;

            bool counterTrendGate = _configuration.GetValue<bool>($"TradingDecision:{_strategyKey}:CounterTrendFilter", false);
            bool ema9DistanceGate = _configuration.GetValue<bool>($"TradingDecision:{_strategyKey}:Ema9DistanceFilter", false);

            _logger.LogInformation("[{Model}] Trend check: {Direction} | Price={Price:F5} | EMA9={E9:F5} EMA21={E21:F5} EMA50={E50:F5} | {Result} (gate={Gate})",
                _modelName, direction, currentPrice, ema9, ema21, ema50, aligned ? "ALIGNED" : "COUNTER-TREND", counterTrendGate ? "ON" : "OFF");
            _logger.LogInformation("[{Model}] EMA9 distance: {Distance:F2} pts ({DistATR:F2} ATR) | ATR={ATR:F2} | Max=1.0 ATR (gate={Gate})",
                _modelName, ema9Distance, distanceInAtr, atr, ema9DistanceGate ? "ON" : "OFF");

            result.CouldEvaluate = true;
            result.Ema9 = ema9;
            result.Ema21 = ema21;
            result.Ema50 = ema50;
            result.Atr = atr;
            result.CurrentPrice = currentPrice;
            result.CounterTrend = new FilterVerdict
            {
                EnabledAsGate = counterTrendGate,
                WouldHave = aligned ? "PASS" : "FAIL",
                Detail = aligned ? null : "EMA stack not aligned with direction"
            };
            result.Ema9Distance = new FilterVerdict
            {
                EnabledAsGate = ema9DistanceGate,
                WouldHave = distanceInAtr <= 1.0m ? "PASS" : "FAIL",
                Detail = distanceInAtr <= 1.0m ? null : $"price {distanceInAtr:F2} ATR from EMA9 (max 1.0)",
                Value = distanceInAtr,
                Threshold = 1.0m
            };
            return result;
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "[{Model}] Error checking trend alignment, allowing trade", _modelName);
            return result; // CouldEvaluate=false — fail-open at caller
        }
    }

    /// <summary>
    /// Get the exit_time of the most recently closed trade for this instrument+direction.
    /// </summary>
    private async Task<DateTime?> GetLastClosedTradeTimeAsync(string direction)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var sql = @"
                SELECT TOP 1 exit_time
                FROM trades
                WHERE status = 'CLOSED'
                  AND instrument = @Instrument
                  AND direction = @Direction
                ORDER BY exit_time DESC";

            return await connection.QueryFirstOrDefaultAsync<DateTime?>(sql, new
            {
                Instrument = _instrument,
                Direction = direction,
            });
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "[{Model}] Error checking cooldown, allowing trade", _modelName);
            return null;
        }
    }

    /// <summary>
    /// Check if there's already an open trade for this instrument+account
    /// </summary>
    private async Task<OpenTradeRecord?> CheckExistingOpenTradeAsync()
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var sql = @"
                SELECT TOP 1 trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                       instrument AS Instrument, timeframe AS Timeframe,
                       direction AS Direction, entry_price AS EntryPrice,
                       entry_time AS EntryTime, size AS Size, account_id AS AccountId
                FROM trades
                WHERE status = 'OPEN'
                  AND instrument = @Instrument
                ORDER BY entry_time DESC";

            return await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(sql, new
            {
                Instrument = _instrument,
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[{Model}] Error checking existing open trades", _modelName);
            return null;
        }
    }
}
