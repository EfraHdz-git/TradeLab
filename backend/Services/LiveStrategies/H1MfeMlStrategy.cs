using TradeLab.Core.DTOs;
using TradeLab.Core.Interfaces;
using TradeLab.Core.Models;
using Microsoft.Data.SqlClient;
using Microsoft.Extensions.DependencyInjection;
using Dapper;

namespace TradeLab.Services.LiveStrategies;

/// <summary>
/// DTO for daily loss tracking (resets only on new trading day, NOT on wins)
/// </summary>
public class ConsecutiveLossInfo
{
    public int ConsecutiveLosses { get; set; }
    public DateTime? LastLossTime { get; set; }
    public int TotalDailyDirectionLosses { get; set; }
}

/// <summary>
/// Configuration for a target trading account used by H1 MFE ML strategy
/// </summary>
public class H1MfeMlTargetAccount
{
    public string AccountId { get; set; } = string.Empty;
    public decimal PositionSize { get; set; }
    public string Label { get; set; } = string.Empty;
    public bool Enabled { get; set; }
    public decimal InitialCapital { get; set; }
}

/// <summary>
/// H1 MFE ML Strategy Service - Live trading using H1 MFE ML model for entries
///
/// KEY FEATURES:
/// - Entry signals checked every hour (at :00) using MFE ML model
/// - MULTI-ACCOUNT: Places same ML signal on multiple Capital.com accounts (configurable via H1MfeMlAccounts array)
/// - Each account has its own position size, label, and enabled/disabled flag
/// - FILTERS: ADX (10-40), BB Width cap, RSI filter for longs, EMA distance filters
/// - Independent from other strategies (can run simultaneously)
/// </summary>
public class H1MfeMlStrategy
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<H1MfeMlStrategy> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly SmsNotificationService _smsService;
    private readonly string _connectionString;

    // Track last analyzed H1 candle
    private DateTime _lastAnalyzedHourCandle = DateTime.MinValue;

    // Adaptive filter settings - tighten requirements after daily same-direction losses
    // Losses count ALL same-direction losses today (wins do NOT reset the counter)
    private const int MAX_DAILY_DIRECTION_LOSSES_BEFORE_BLOCK = 3;  // Block direction entirely after 3 losses
    private const decimal CONFIDENCE_INCREASE_PER_LOSS = 0.10m;  // +10% per loss
    private const decimal BB_WIDTH_DECREASE_PER_LOSS = 0.03m;    // -0.03 per loss
    private const decimal RSI_DECREASE_PER_LOSS = 5m;            // -5 per loss for longs
    private const decimal SIZE_REDUCTION_PER_LOSS = 0.25m;       // -25% size per loss (100% → 75% → 50% → blocked)
    private const int COOLDOWN_HOURS_AFTER_LOSS = 2;             // 2hr cooldown after last same-direction loss
    private const int COOLDOWN_HOURS_AFTER_ANY_CLOSE = 3;        // 3hr cooldown after any same-direction close (win or loss)

    public H1MfeMlStrategy(
        IServiceProvider serviceProvider,
        ILogger<H1MfeMlStrategy> logger,
        IConfiguration configuration,
        EmailNotificationService emailService,
        SmsNotificationService smsService)
    {
        _serviceProvider = serviceProvider;
        _logger = logger;
        _configuration = configuration;
        _emailService = emailService;
        _smsService = smsService;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    /// <summary>
    /// Check H1 MFE ML Entry - Called every hour at :00
    /// Returns number of trades entered (0 or more, one per available account)
    /// </summary>
    public async Task<int> CheckH1MfeMlEntryAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();
            var mlService = scope.ServiceProvider.GetRequiredService<MLPredictionService>();

            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            // Fetch HOUR candles
            var fromDate = DateTime.UtcNow.AddDays(-60);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 50)
            {
                _logger.LogWarning("Not enough HOUR candles for {Instrument} MFE ML entry check", instrument);
                return 0;
            }

            var latestCandle = candles.Last();

            // Candle boundary enforcement - Only analyze hourly candles at :00 minutes
            if (latestCandle.Timestamp.Minute != 0)
            {
                _logger.LogDebug("Skipping H1 MFE ML entry: Candle not at hour boundary (minute={Minute})", latestCandle.Timestamp.Minute);
                return 0;
            }

            // Check if already analyzed
            if (latestCandle.Timestamp <= _lastAnalyzedHourCandle)
            {
                _logger.LogDebug("H1 MFE ML candle {Time} already analyzed", latestCandle.Timestamp);
                return 0;
            }

            // Get all enabled target accounts
            var targetAccounts = GetTargetAccounts();
            if (targetAccounts.Count == 0)
            {
                _logger.LogWarning("No enabled H1 MFE ML target accounts configured");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // Check which accounts have open trades - only skip accounts that already have one
            var availableAccounts = new List<H1MfeMlTargetAccount>();
            foreach (var account in targetAccounts)
            {
                var existingTrade = await CheckExistingOpenTradeAsync(instrument, "HOUR_MFE_ML", account.AccountId);
                if (existingTrade != null)
                {
                    _logger.LogInformation("Account {Label} ({AccountId}) already has open {Direction} trade (TradeId={TradeId}), skipping",
                        account.Label, account.AccountId, existingTrade.Direction, existingTrade.TradeId);
                }
                else
                {
                    availableAccounts.Add(account);
                }
            }

            if (availableAccounts.Count == 0)
            {
                _logger.LogInformation("All target accounts have open trades, skipping H1 MFE ML entry");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // Calculate indicators
            var ema9 = indicatorService.CalculateEMA(candles, 9);
            var ema21 = indicatorService.CalculateEMA(candles, 21);
            var ema50 = indicatorService.CalculateEMA(candles, 50);
            var rsi = indicatorService.CalculateRSI(candles, 14);
            var adx = indicatorService.CalculateADX(candles, 14);
            var atr = indicatorService.CalculateATR(candles, 14);
            var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);

            var ts = latestCandle.Timestamp;

            // Validate indicators
            if (!(ema9.ContainsKey(ts) && ema21.ContainsKey(ts) && ema50.ContainsKey(ts) &&
                  rsi.ContainsKey(ts) && adx.ContainsKey(ts) && atr.ContainsKey(ts) &&
                  bb.ContainsKey(ts) && macd.ContainsKey(ts)))
            {
                _logger.LogWarning("Missing indicators for {Instrument} H1 MFE ML candle at {Time}", instrument, ts);
                return 0;
            }

            // Extract indicator values
            var ema9Val = ema9[ts];
            var ema21Val = ema21[ts];
            var ema50Val = ema50[ts];
            var rsiVal = rsi[ts];
            var atrVal = atr[ts];
            var adxVal = adx[ts];
            var bbVal = bb[ts];
            var macdVal = macd[ts];

            decimal currentPrice = latestCandle.ClosePrice;

            // Calculate volume SMA and ratio
            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;

            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            _logger.LogInformation("📊 Codetrend_1HMFEML STRATEGY CHECK STARTED | {Instrument} | Candle: {Time} UTC",
                instrument, latestCandle.Timestamp);
            _logger.LogInformation("   Current Candle: Open={Open:F4} | High={High:F4} | Low={Low:F4} | Close={Close:F4}",
                latestCandle.OpenPrice, latestCandle.HighPrice, latestCandle.LowPrice, latestCandle.ClosePrice);
            _logger.LogInformation("   EMAs: EMA9={Ema9:F4} | EMA21={Ema21:F4} | EMA50={Ema50:F4}",
                ema9Val, ema21Val, ema50Val);
            _logger.LogInformation("   RSI={Rsi:F2} | ADX={Adx:F2} | ATR={Atr:F4}",
                rsiVal, adxVal, atrVal);

            // ═══════════════════════════════════════════════════════════
            // STEP 1: Call MFE H1 Model to get predicted direction
            // ═══════════════════════════════════════════════════════════
            var mfePrediction = await mlService.PredictMfeEntryAsync(
                currentPrice,
                ema9Val, ema21Val, ema50Val, rsiVal, atrVal, adxVal,
                macdVal.MACD, macdVal.Signal, macdVal.Histogram,
                bbVal.Upper, bbVal.Lower, bbVal.Width,
                latestCandle.Volume, volumeSma, latestCandle.Timestamp
            );

            if (mfePrediction == null || !mfePrediction.Success)
            {
                _logger.LogWarning("   ❌ MFE Model FAILED - No entry signal");
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // Log MFE model results
            _logger.LogInformation("   🤖 MFE Model Results:");
            _logger.LogInformation("      ShouldEnter: {ShouldEnter} | Direction: {Direction}",
                mfePrediction.ShouldEnter, mfePrediction.Direction);
            _logger.LogInformation("      Confidence: {Conf:P2} | Expected MFE: ${Mfe:F2} ({Ticks:F1} ticks)",
                mfePrediction.ConfidenceScore, mfePrediction.ExpectedMfeDollars, mfePrediction.ExpectedMfeTicks);

            // Check if ML model says we should enter
            if (!mfePrediction.ShouldEnter)
            {
                _logger.LogInformation("   ❌ ML Model says NO ENTRY (ShouldEnter=false)");
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // Validate direction
            if (string.IsNullOrEmpty(mfePrediction.Direction) ||
                (mfePrediction.Direction != "BUY" && mfePrediction.Direction != "SELL"))
            {
                _logger.LogWarning("   ❌ Invalid direction from ML model: {Direction}", mfePrediction.Direction);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // ═══════════════════════════════════════════════════════════
            // STEP 2: Apply Filters (same as UnifiedMLStrategyH1MfeMl backtest strategy)
            // ═══════════════════════════════════════════════════════════
            bool isLongEntry = mfePrediction.Direction == "BUY";
            bool isShortEntry = mfePrediction.Direction == "SELL";

            // ═══════════════════════════════════════════════════════════
            // 3-HOUR COOLDOWN: No re-entry same direction within 3 hours of any close
            // ═══════════════════════════════════════════════════════════
            var lastClosedTime = await GetLastClosedSameDirectionTimeAsync(mfePrediction.Direction, instrument);
            if (lastClosedTime.HasValue)
            {
                var hoursSinceClose = (DateTime.UtcNow - lastClosedTime.Value).TotalHours;
                if (hoursSinceClose < COOLDOWN_HOURS_AFTER_ANY_CLOSE)
                {
                    var remainingMinutes = (COOLDOWN_HOURS_AFTER_ANY_CLOSE - hoursSinceClose) * 60;
                    _logger.LogWarning("   🕐 {Direction} COOLDOWN: last {Instrument} {Direction} closed {Ago:F1}h ago, {Remaining:F0}min remaining (3hr cooldown)",
                        mfePrediction.Direction, instrument, mfePrediction.Direction, hoursSinceClose, remainingMinutes);
                    _lastAnalyzedHourCandle = latestCandle.Timestamp;
                    return 0;
                }
            }

            // ═══════════════════════════════════════════════════════════
            // ML CONFIDENCE CHECK — base 70% threshold
            // ═══════════════════════════════════════════════════════════
            decimal baseMinConfidence = 0.70m;
            if (mfePrediction.ConfidenceScore < baseMinConfidence)
            {
                _logger.LogWarning("   🚫 {Direction} BLOCKED: ML Confidence {Conf:P1} < {Min:P1}",
                    mfePrediction.Direction, mfePrediction.ConfidenceScore, baseMinConfidence);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // ═══════════════════════════════════════════════════════════
            // HARD BLOCK: Direction blocked after 3 daily same-direction losses
            // ═══════════════════════════════════════════════════════════
            var primaryAccountId = targetAccounts.First().AccountId;
            var consecutiveLossInfo = await GetConsecutiveSameDirectionLossesAsync(
                mfePrediction.Direction, instrument, primaryAccountId);
            int dailyLosses = consecutiveLossInfo.TotalDailyDirectionLosses;

            if (dailyLosses >= MAX_DAILY_DIRECTION_LOSSES_BEFORE_BLOCK)
            {
                _logger.LogWarning("   🛑 {Direction} BLOCKED FOR THE DAY: {Losses} losses today (max {Max})",
                    mfePrediction.Direction, dailyLosses, MAX_DAILY_DIRECTION_LOSSES_BEFORE_BLOCK);
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }

            // ═══════════════════════════════════════════════════════════
            // FILTER TOGGLES — compute verdicts ALWAYS; gate only if toggle is true.
            // Disabled filters still get evaluated and shipped to the analyst so it
            // sees what the filter would have said.
            // ═══════════════════════════════════════════════════════════
            bool counterTrendGateEnabled = _configuration.GetValue<bool>("TradingDecision:H1MfeMlEntry:CounterTrendFilter", true);
            bool ema9DistanceGateEnabled = _configuration.GetValue<bool>("TradingDecision:H1MfeMlEntry:Ema9DistanceFilter", true);

            // ── Counter-trend filter ────────────────────────────────────
            bool emaAligned = isLongEntry
                ? ema9Val > ema21Val && ema21Val > ema50Val && currentPrice > ema9Val
                : ema50Val > ema21Val && ema21Val > ema9Val && currentPrice < ema9Val;

            _logger.LogInformation("   Trend check: {Direction} | Price={Price:F4} | EMA9={E9:F4} EMA21={E21:F4} EMA50={E50:F4} | {Result} (gate={Gate})",
                mfePrediction.Direction, currentPrice, ema9Val, ema21Val, ema50Val,
                emaAligned ? "ALIGNED" : "COUNTER-TREND", counterTrendGateEnabled ? "ON" : "OFF");

            var counterTrendVerdict = new FilterVerdict
            {
                EnabledAsGate = counterTrendGateEnabled,
                WouldHave = emaAligned ? "PASS" : "FAIL",
                Detail = emaAligned ? null : "EMA stack not aligned with direction"
            };

            if (counterTrendGateEnabled && !emaAligned)
            {
                _logger.LogWarning("   🚫 COUNTER-TREND REJECTED (gate ON): {Direction} blocked — EMAs not aligned",
                    mfePrediction.Direction);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }
            else if (!emaAligned)
            {
                _logger.LogInformation("   ⚠️  Counter-trend would have failed but gate is OFF — passing to analyst");
            }

            // ── EMA9 distance filter ────────────────────────────────────
            decimal ema9Distance = Math.Abs(currentPrice - ema9Val);
            decimal distanceInAtr = atrVal > 0 ? ema9Distance / atrVal : 0;

            _logger.LogInformation("   EMA9 distance: {Distance:F4} ({DistATR:F2} ATR) | ATR={ATR:F4} | Max=1.0 ATR (gate={Gate})",
                ema9Distance, distanceInAtr, atrVal, ema9DistanceGateEnabled ? "ON" : "OFF");

            var ema9DistanceVerdict = new FilterVerdict
            {
                EnabledAsGate = ema9DistanceGateEnabled,
                WouldHave = distanceInAtr <= 1.0m ? "PASS" : "FAIL",
                Detail = distanceInAtr <= 1.0m ? null : $"price {distanceInAtr:F2} ATR from EMA9 (max 1.0)",
                Value = distanceInAtr,
                Threshold = 1.0m
            };

            if (ema9DistanceGateEnabled && distanceInAtr > 1.0m)
            {
                _logger.LogWarning("   🚫 EMA9 DISTANCE REJECTED (gate ON): {Direction} blocked — price {DistATR:F2} ATR from EMA9 (max 1.0)",
                    mfePrediction.Direction, distanceInAtr);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                _lastAnalyzedHourCandle = latestCandle.Timestamp;
                return 0;
            }
            else if (distanceInAtr > 1.0m)
            {
                _logger.LogInformation("   ⚠️  EMA9 distance would have failed but gate is OFF — passing to analyst");
            }

            // ═══════════════════════════════════════════════════════════
            // Rule filters passed (or bypassed) — Analyst review gate
            // ═══════════════════════════════════════════════════════════
            _logger.LogInformation("   ✅ RULE FILTERS CLEARED! ML Model says ENTER {Direction} — handing to analyst",
                mfePrediction.Direction);

            string entryReason = $"H1_MFE_ML_{mfePrediction.Direction}_Conf{mfePrediction.ConfidenceScore:P0}_MFE${mfePrediction.ExpectedMfeDollars:F0}";

            // ── Analyst review ──────────────────────────────────────────
            var primaryAccountLabel = availableAccounts.FirstOrDefault(a => a.AccountId == primaryAccountId)?.Label
                ?? availableAccounts.First().Label;
            // Risk-management context for the analyst (target/stop/cap math)
            var instrCfgPath = $"PositionMonitor:InstrumentConfig:{instrument}";
            var takeProfitR = _configuration.GetValue<decimal?>($"{instrCfgPath}:TakeProfitR");
            var stopLossR = _configuration.GetValue<decimal>("DCA:HardStopR", 1.5m);
            var maxHoldingMinutes = 120;
            decimal? volumeRatio = (volumeSma > 0 && (latestCandle.Volume ?? 0m) > 0)
                ? Math.Round((latestCandle.Volume ?? 0m) / volumeSma, 3)
                : (decimal?)null;

            var analystReq = new AnalystRequest
            {
                Signal = new SignalPayload
                {
                    Strategy = "H1MfeMl",
                    Instrument = instrument,
                    Direction = mfePrediction.Direction,
                    EntryPrice = currentPrice,
                    PositionSize = availableAccounts.First().PositionSize,
                    Account = new AccountPayload { Id = primaryAccountId, Label = primaryAccountLabel },
                    TriggeredAt = DateTime.UtcNow.ToString("o"),
                    Indicators = new IndicatorsPayload
                    {
                        Ema9 = ema9Val, Ema21 = ema21Val, Ema50 = ema50Val,
                        Rsi14 = rsiVal, Atr = atrVal, Adx = adxVal,
                        VolumeRatio = volumeRatio,
                        TakeProfitR = takeProfitR,
                        StopLossR = stopLossR,
                        MaxHoldingMinutes = maxHoldingMinutes
                    },
                    MlOutput = new MlOutputPayload
                    {
                        Model = "H1_MFE_ML",
                        Confidence = mfePrediction.ConfidenceScore,
                        ExpectedMfeUsd = mfePrediction.ExpectedMfeDollars
                    },
                    EntryReason = entryReason,
                    ExpectedHoldingMinutes = maxHoldingMinutes
                },
                FilterResults = new FilterResults
                {
                    CounterTrend = counterTrendVerdict,
                    Ema9Distance = ema9DistanceVerdict
                },
                Context = new SignalContext
                {
                    LossesTodaySameDirection = dailyLosses
                }
            };

            try
            {
                using var analystScope = _serviceProvider.CreateScope();
                var analyst = analystScope.ServiceProvider.GetRequiredService<IAnalystReviewer>();
                var verdict = await analyst.ReviewAsync(analystReq);

                _logger.LogInformation("   🧠 ANALYST {Verdict} (conf={Conf:P0}, lat={Ms}ms, tools={Tools}): {Reason}",
                    verdict.Verdict, verdict.Confidence, verdict.LatencyMs, verdict.ToolsUsed ?? 0, verdict.Reasoning);

                if (verdict.Verdict == "BLOCK")
                {
                    _logger.LogWarning("   🚫 ANALYST BLOCKED {Direction} on {Instrument}: {Reason}",
                        mfePrediction.Direction, instrument, verdict.Reasoning);
                    if (verdict.RedFlags.Length > 0)
                        _logger.LogWarning("      Red flags: {Flags}", string.Join(" | ", verdict.RedFlags));
                    _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                    _lastAnalyzedHourCandle = latestCandle.Timestamp;
                    return 0;
                }
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "   ⚠️  Analyst call threw — proceeding fail-open");
            }

            _logger.LogInformation("   🚀 Placing H1 MFE ML trades on {Count} accounts...", availableAccounts.Count);

            int tradesPlaced = 0;
            foreach (var account in availableAccounts)
            {
                try
                {
                    // ONE TRADE PER ACCOUNT RULE - Check Capital.com for orphan positions
                    var existingPosition = await CheckExistingPositionOnAccountAsync(instrument, account.AccountId);
                    if (existingPosition != null)
                    {
                        _logger.LogWarning("   🚫 Account {Label} has existing position (TradeId={TradeId}), skipping",
                            account.Label, existingPosition.TradeId);
                        continue;
                    }

                    await PlaceH1MfeMlTradeOnAccountAsync(
                        mfePrediction.Direction,
                        instrument,
                        currentPrice,
                        entryReason,
                        ema9Val, ema21Val, ema50Val, rsiVal,
                        atrVal, bbVal, macdVal, adxVal,
                        latestCandle.Volume, volumeSma,
                        mfePrediction.ConfidenceScore,
                        account,
                        1.0m
                    );

                    tradesPlaced++;
                }
                catch (Exception ex)
                {
                    _logger.LogError(ex, "Failed to place trade on account {Label} ({AccountId})",
                        account.Label, account.AccountId);
                    // Continue to next account - one failure must not block others
                }
            }

            _logger.LogInformation("   📊 Placed {Count}/{Total} trades successfully", tradesPlaced, availableAccounts.Count);
            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            _lastAnalyzedHourCandle = latestCandle.Timestamp;
            return tradesPlaced;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in CheckH1MfeMlEntryAsync");
            return 0;
        }
    }

    /// <summary>
    /// Place H1 MFE ML trade on a specific Capital.com account
    /// </summary>
    private async Task PlaceH1MfeMlTradeOnAccountAsync(
        string direction,
        string instrument,
        decimal currentPrice,
        string entryReason,
        decimal ema9, decimal ema21, decimal ema50, decimal rsi,
        decimal atr, BollingerBands bb, MACDResult macd, decimal adx,
        decimal? volume, decimal volumeSma,
        decimal mlConfidence,
        H1MfeMlTargetAccount account,
        decimal sizeMultiplier = 1.0m)
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

            // Switch to the target account
            var switched = await capitalComService.SwitchAccountAsync(account.AccountId);
            if (!switched)
            {
                _logger.LogError("Failed to switch to account {Label} ({AccountId}) - aborting trade",
                    account.Label, account.AccountId);
                return;
            }

            // Apply adaptive size reduction (reduces exposure after daily losses)
            decimal baseSize = account.PositionSize;
            decimal fullSize = Math.Floor(baseSize * sizeMultiplier);
            if (fullSize < 1) fullSize = 1; // Minimum 1 contract

            // DCA: Entry 1 gets first split percentage (default 40%) of total size
            var dcaEnabled = _configuration.GetValue<bool>("DCA:Enabled", false);
            var dcaSizeSplit = _configuration.GetSection("DCA:SizeSplitPct").Get<int[]>() ?? new[] { 40, 30, 30 };
            decimal positionSize = fullSize;
            if (dcaEnabled)
            {
                positionSize = Math.Floor(fullSize * dcaSizeSplit[0] / 100m);
                if (positionSize < 1) positionSize = 1;
                _logger.LogInformation("   [{Label}] DCA Entry 1: {Entry1Size} of {FullSize} total ({Pct}%)",
                    account.Label, positionSize, fullSize, dcaSizeSplit[0]);
            }

            if (sizeMultiplier < 1.0m)
            {
                _logger.LogInformation("   [{Label}] 📉 Size reduced: {Base} → {Reduced} ({Multiplier:P0} due to daily losses)",
                    account.Label, baseSize, fullSize, sizeMultiplier);
            }

            _logger.LogInformation("   [{Label}] Opening {Direction} position: Size={Size}, Instrument={Instrument}",
                account.Label, direction, positionSize, instrument);

            // Place market order - use instrument as epic (NATURALGAS)
            var epic = instrument;
            var response = await capitalComService.CreatePositionAsync(
                epic,
                direction,
                positionSize,
                stopLevel: null,
                profitLevel: null
            );

            _logger.LogInformation("   Capital.com response: Status={Status}, DealReference={DealRef}",
                response.DealReference != null ? "SUCCESS" : "FAILED", response.DealReference);

            if (response.DealReference != null)
            {
                await Task.Delay(2000);  // Wait for deal confirmation

                var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);

                if (confirmation.DealStatus == "ACCEPTED")
                {
                    var workingOrderId = confirmation.DealId ?? confirmation.AffectedDeals?.FirstOrDefault()?.DealId;

                    if (string.IsNullOrEmpty(workingOrderId))
                    {
                        _logger.LogError("No dealId in H1 MFE ML confirmation");
                        return;
                    }

                    _logger.LogInformation("   ✅ Trade ACCEPTED: WorkingOrderId={WorkingOrderId}, Size={Size}, Price={Price}",
                        workingOrderId, confirmation.Size, confirmation.Level);

                    // CRITICAL: Wait for position to be fully created, then get the ACTUAL dealId from Capital.com
                    await Task.Delay(1000);

                    var allPositions = await capitalComService.GetAllPositionsAsync();

                    // First try to match by workingOrderId (most reliable)
                    var actualPosition = allPositions.Positions.FirstOrDefault(p =>
                        p.WorkingOrderId != null && p.WorkingOrderId.Equals(workingOrderId, StringComparison.OrdinalIgnoreCase));

                    // Fallback: match by Epic and Direction if workingOrderId doesn't match
                    if (actualPosition == null)
                    {
                        actualPosition = allPositions.Positions.FirstOrDefault(p =>
                            p.Epic.Equals(epic, StringComparison.OrdinalIgnoreCase) &&
                            p.Direction.Equals(direction, StringComparison.OrdinalIgnoreCase));
                    }

                    if (actualPosition == null)
                    {
                        _logger.LogError("Could not find the H1 MFE ML position on Capital.com for {Epic}, WorkingOrderId={WorkingOrderId}",
                            epic, workingOrderId);
                        return;
                    }

                    var dealId = actualPosition.DealId;

                    _logger.LogInformation("Found actual H1 MFE ML position - DealId={ActualDealId}, WorkingOrderId={WorkingOrderId}",
                        dealId, workingOrderId);

                    // Save to database with ACTUAL position dealId and target account
                    decimal entryPrice = confirmation.Level != 0 ? confirmation.Level : currentPrice;

                    // DCA: Create group first to get group_id, then save trade with it
                    int? dcaGroupId = null;
                    if (dcaEnabled)
                    {
                        var hardStopR = _configuration.GetValue<decimal>("DCA:HardStopR", 1.5m);
                        decimal hardStopPrice = direction == "BUY"
                            ? entryPrice - (hardStopR * atr)
                            : entryPrice + (hardStopR * atr);

                        using var conn = new SqlConnection(_connectionString);
                        await conn.OpenAsync();
                        dcaGroupId = await conn.ExecuteScalarAsync<int>(@"
                            INSERT INTO dca_groups (instrument, direction, account_id, group_status, max_entries, entries_filled,
                                entry1_price, entry1_size, avg_entry_price, total_size, initial_atr, hard_stop_price)
                            VALUES (@Instrument, @Direction, @AccountId, 'BUILDING', @MaxEntries, 1,
                                @EntryPrice, @Size, @EntryPrice, @Size, @Atr, @HardStopPrice);
                            SELECT CAST(SCOPE_IDENTITY() as int);",
                            new {
                                Instrument = epic, Direction = direction, AccountId = account.AccountId,
                                MaxEntries = _configuration.GetValue<int>("DCA:MaxEntries", 3),
                                EntryPrice = entryPrice, Size = positionSize, Atr = atr, HardStopPrice = hardStopPrice
                            });

                        _logger.LogInformation("[DCA] Group #{GroupId} CREATED: {Dir} {Instrument} | Entry1 @ {Price:F4} (size={Size}) | ATR={Atr:F4} | Hard stop @ {Stop:F4}",
                            dcaGroupId, direction, epic, entryPrice, positionSize, atr, hardStopPrice);
                    }

                    var tradeId = await SaveH1MfeMlTradeToDatabaseAsync(
                        dealId,
                        epic,
                        direction,
                        entryPrice,
                        entryReason,
                        positionSize,
                        ema9, ema21, ema50, rsi, atr, bb, macd, adx,
                        volume, volumeSma, mlConfidence,
                        account.AccountId,
                        dcaGroupId, 1, dcaSizeSplit[0], "BUILDING"
                    );

                    // Update dca_groups with entry1_trade_id
                    if (dcaEnabled && dcaGroupId.HasValue && tradeId > 0)
                    {
                        using var conn2 = new SqlConnection(_connectionString);
                        await conn2.ExecuteAsync(
                            "UPDATE dca_groups SET entry1_trade_id = @TradeId WHERE group_id = @GroupId",
                            new { TradeId = tradeId, GroupId = dcaGroupId.Value });
                    }

                    // Send SMS notification for new trade entry
                    await _smsService.SendTradeEntryNotificationAsync(
                        $"Codetrend_1HMFEML ({account.Label})",
                        epic,
                        direction,
                        entryPrice,
                        positionSize,
                        entryReason);
                }
                else
                {
                    _logger.LogError("   ❌ Trade REJECTED: Status={Status}",
                        confirmation.DealStatus);
                }
            }
            else
            {
                _logger.LogError("   ❌ Failed to place H1 MFE ML trade");
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error placing H1 MFE ML trade");
        }
    }

    /// <summary>
    /// Save H1 MFE ML trade to database
    /// </summary>
    private async Task<long> SaveH1MfeMlTradeToDatabaseAsync(
        string dealId,
        string epic,
        string direction,
        decimal entryPrice,
        string entryReason,
        decimal size,
        decimal ema9, decimal ema21, decimal ema50, decimal rsi,
        decimal atr, BollingerBands bb, MACDResult macd, decimal adx,
        decimal? volume, decimal volumeSma,
        decimal mlConfidence,
        string accountId,
        int? dcaGroupId = null, int? dcaEntryNumber = null, int? dcaSizePct = null, string? entryBuildPhase = null)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var resolution = "HOUR_MFE_ML";

            var entryEma9 = ema9;
            var entryEma21 = ema21;
            var entryEma50 = ema50;
            var entryRsi = rsi;
            var entryAtr = atr;
            var entryBbUpper = bb.Upper;
            var entryBbMiddle = bb.Middle;
            var entryBbLower = bb.Lower;
            var entryBbWidth = bb.Width;
            var entryMacd = macd.MACD;
            var entryMacdSignal = macd.Signal;
            var entryMacdHistogram = macd.Histogram;
            var entryAdx = adx;
            var entryVolume = volume ?? 0m;
            var entryVolumeSma = volumeSma;
            var entryVolumeRatio = volumeSma > 0 ? (volume ?? 0m) / volumeSma : 1m;

            var sql = @"
            INSERT INTO trades (user_id, bot_id, tradingview_trade_id, capital_deal_id, instrument, timeframe, direction,
                               entry_price, entry_time, entry_reason, size, status, account_id,
                               entry_ema9, entry_ema21, entry_ema50, entry_rsi,
                               entry_atr, entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
                               entry_macd, entry_macd_signal, entry_macd_histogram, entry_adx,
                               entry_volume, entry_volume_sma, entry_volume_ratio,
                               rsi_value, ml_approved, ml_confidence, ml_model_version,
                               dca_group_id, dca_entry_number, dca_size_pct, entry_build_phase,
                               created_at)
            VALUES (1, 1, @TradingViewTradeId, @DealId, @Instrument, @Timeframe, @Direction,
                   @EntryPrice, @EntryTime, @EntryReason, @Size, 'OPEN', @AccountId,
                   @EntryEma9, @EntryEma21, @EntryEma50, @EntryRsi,
                   @EntryAtr, @EntryBbUpper, @EntryBbMiddle, @EntryBbLower, @EntryBbWidth,
                   @EntryMacd, @EntryMacdSignal, @EntryMacdHistogram, @EntryAdx,
                   @EntryVolume, @EntryVolumeSma, @EntryVolumeRatio,
                   @RsiValue, 1, @MlConfidence, 'H1_MFE_ML_v1',
                   @DcaGroupId, @DcaEntryNumber, @DcaSizePct, @EntryBuildPhase,
                   GETUTCDATE());
            SELECT CAST(SCOPE_IDENTITY() as bigint);";

            var tradeId = await connection.ExecuteScalarAsync<long>(sql, new
            {
                TradingViewTradeId = $"H1_MFE_ML_{dealId}",
                DealId = dealId,
                Instrument = epic,
                Timeframe = resolution,
                Direction = direction,
                EntryPrice = entryPrice,
                EntryTime = DateTime.UtcNow,
                EntryReason = entryReason,
                Size = size,
                AccountId = accountId,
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
                RsiValue = entryRsi,
                MlConfidence = mlConfidence,
                DcaGroupId = dcaGroupId,
                DcaEntryNumber = dcaEntryNumber,
                DcaSizePct = dcaSizePct.HasValue ? (decimal?)dcaSizePct.Value : null,
                EntryBuildPhase = entryBuildPhase
            });

            _logger.LogInformation("   💾 H1 MFE ML Trade saved to database: TradeId={TradeId}", tradeId);
            return tradeId;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error saving H1 MFE ML trade to database");
            return 0;
        }
    }

    /// <summary>
    /// Check if there's an existing open H1 MFE ML trade for this instrument
    /// </summary>
    private async Task<OpenTradeRecord?> CheckExistingOpenTradeAsync(string instrument, string resolution, string accountId)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var existingTrade = await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(
                @"SELECT trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                         instrument AS Instrument, timeframe AS Timeframe,
                         direction AS Direction, entry_price AS EntryPrice,
                         entry_time AS EntryTime, size AS Size, account_id AS AccountId
                  FROM trades
                  WHERE instrument = @Instrument
                    AND status = 'OPEN'
                    AND exit_time IS NULL",
                new { Instrument = instrument });

            return existingTrade;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking for existing open H1 MFE ML trade");
            return null;
        }
    }

    /// <summary>
    /// Check if there is ANY existing open position on this account (regardless of direction)
    /// CRITICAL: Only ONE active trade per account - no duplicates, no hedging
    /// DB-only check (same as EventEntryStrategy) — does NOT check Capital.com to avoid
    /// being blocked by manual positions placed directly on the broker.
    /// Orphan monitor handles DB/broker sync every 30 seconds.
    /// </summary>
    private async Task<OpenTradeRecord?> CheckExistingPositionOnAccountAsync(string instrument, string accountId)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var existingTrade = await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(
                @"SELECT trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                         instrument AS Instrument, timeframe AS Timeframe,
                         direction AS Direction, entry_price AS EntryPrice,
                         entry_time AS EntryTime, size AS Size, account_id AS AccountId
                  FROM trades
                  WHERE instrument = @Instrument
                    AND status = 'OPEN'
                    AND exit_time IS NULL",
                new { Instrument = instrument });

            return existingTrade;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking for existing position on H1MfeMl account for {Instrument}",
                instrument);
            return null;
        }
    }

    /// <summary>
    /// Get the exit_time of the most recently closed trade for this instrument+direction (win or loss).
    /// </summary>
    private async Task<DateTime?> GetLastClosedSameDirectionTimeAsync(string direction, string instrument)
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
                Instrument = instrument,
                Direction = direction,
            });
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Error checking same-direction cooldown for {Instrument} {Direction}, allowing trade", instrument, direction);
            return null;
        }
    }

    /// <summary>
    /// Get count of ALL same-direction losses today for this strategy
    /// Wins do NOT reset the counter - only resets on new trading day
    /// Also tracks most recent loss time for cooldown enforcement
    /// </summary>
    private async Task<ConsecutiveLossInfo> GetConsecutiveSameDirectionLossesAsync(string direction, string instrument, string accountId)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            // Calculate start of current trading session
            // Market opens Sunday 23:00 UTC, so trading day starts at 23:00 UTC each day
            var tradingDayStart = GetTradingDayStart();

            _logger.LogDebug("   Adaptive Filter: Current trading day started at {Start:yyyy-MM-dd HH:mm} UTC", tradingDayStart);

            // Get ALL same-direction closed trades today (not just consecutive)
            var recentTrades = await connection.QueryAsync<(string Direction, decimal? ProfitLoss, DateTime? ExitTime)>(
                @"SELECT direction, profit_loss, exit_time
                  FROM trades
                  WHERE instrument = @Instrument
                    AND account_id = @AccountId
                    AND timeframe = 'HOUR_MFE_ML'
                    AND status = 'CLOSED'
                    AND direction = @Direction
                    AND exit_time IS NOT NULL
                    AND exit_time >= @TradingDayStart
                  ORDER BY exit_time DESC",
                new { Instrument = instrument, AccountId = accountId, Direction = direction, TradingDayStart = tradingDayStart });

            var trades = recentTrades.ToList();

            if (trades.Count == 0)
            {
                _logger.LogDebug("   Adaptive Filter: No closed {Direction} trades today - starting fresh", direction);
                return new ConsecutiveLossInfo { ConsecutiveLosses = 0, LastLossTime = null, TotalDailyDirectionLosses = 0 };
            }

            // Count ALL same-direction losses today (wins do NOT reset)
            int totalLosses = 0;
            DateTime? lastLossTime = null;

            foreach (var trade in trades)
            {
                if (trade.ProfitLoss.HasValue && trade.ProfitLoss.Value <= 0)
                {
                    totalLosses++;
                    if (lastLossTime == null)
                    {
                        lastLossTime = trade.ExitTime; // Most recent loss (ordered DESC)
                    }
                }
            }

            // Cap adaptive filter effect at MAX but track real total
            int cappedLosses = Math.Min(totalLosses, MAX_DAILY_DIRECTION_LOSSES_BEFORE_BLOCK);

            if (totalLosses > 0)
            {
                _logger.LogInformation("   📊 Adaptive Filter: Found {Count} total {Direction} losses today (wins do NOT reset counter)",
                    totalLosses, direction);
                if (lastLossTime.HasValue)
                {
                    var hoursSinceLastLoss = (DateTime.UtcNow - lastLossTime.Value).TotalHours;
                    _logger.LogInformation("   ⏱️ Last {Direction} loss was {Hours:F1}h ago at {Time:HH:mm} UTC",
                        direction, hoursSinceLastLoss, lastLossTime.Value);
                }
            }

            return new ConsecutiveLossInfo
            {
                ConsecutiveLosses = cappedLosses,
                LastLossTime = lastLossTime,
                TotalDailyDirectionLosses = totalLosses
            };
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting daily losses for {Direction} {Instrument}",
                direction, instrument);
            return new ConsecutiveLossInfo { ConsecutiveLosses = 0, LastLossTime = null, TotalDailyDirectionLosses = 0 };
        }
    }

    /// <summary>
    /// Get enabled target accounts from configuration (H1MfeMlAccounts array)
    /// Falls back to legacy single-account config if array is not present
    /// </summary>
    private List<H1MfeMlTargetAccount> GetTargetAccounts()
    {
        var accounts = _configuration.GetSection("TradingSystem:H1MfeMlAccounts")
            .Get<List<H1MfeMlTargetAccount>>();

        if (accounts != null && accounts.Count > 0)
        {
            var enabled = accounts.Where(a => a.Enabled).ToList();
            _logger.LogDebug("Loaded {Total} H1 MFE ML target accounts ({Enabled} enabled)",
                accounts.Count, enabled.Count);
            return enabled;
        }

        // Fallback: single account from legacy config
        var accountId = _configuration["CapitalCom:H1MfeMlAccountId"];
        var size = _configuration.GetValue<decimal>("TradingSystem:H1MfeMlPositionSize", 100m);

        if (!string.IsNullOrEmpty(accountId))
        {
            _logger.LogDebug("Using legacy single-account config: {AccountId}", accountId);
            return new List<H1MfeMlTargetAccount>
            {
                new() { AccountId = accountId, PositionSize = size, Label = "H1MfeMl-Primary", Enabled = true, InitialCapital = 0 }
            };
        }

        return new List<H1MfeMlTargetAccount>();
    }

    /// <summary>
    /// Get the start of the current trading day
    /// Trading day starts at 23:00 UTC (when market opens after Sunday)
    /// For Natural Gas: Sunday 23:00 UTC to Friday 22:00 UTC
    /// </summary>
    private DateTime GetTradingDayStart()
    {
        var utcNow = DateTime.UtcNow;
        var hour = utcNow.Hour;
        var dayOfWeek = utcNow.DayOfWeek;

        // If it's Saturday, use Friday 23:00 as the last trading day start
        if (dayOfWeek == DayOfWeek.Saturday)
        {
            return utcNow.Date.AddDays(-1).AddHours(23); // Friday 23:00
        }

        // If it's Sunday before 23:00, market is closed - use previous Friday
        if (dayOfWeek == DayOfWeek.Sunday && hour < 23)
        {
            return utcNow.Date.AddDays(-2).AddHours(23); // Friday 23:00
        }

        // If it's Sunday 23:00 or later, that's when the new trading week starts
        if (dayOfWeek == DayOfWeek.Sunday && hour >= 23)
        {
            return utcNow.Date.AddHours(23); // Sunday 23:00
        }

        // For weekdays (Mon-Fri):
        // Before 23:00 UTC: Trading day started at previous day 23:00 UTC
        // After 23:00 UTC: Trading day started at current day 23:00 UTC
        if (hour < 23)
        {
            // Trading day started yesterday at 23:00 UTC
            return utcNow.Date.AddDays(-1).AddHours(23);
        }
        else
        {
            // Trading day started today at 23:00 UTC
            return utcNow.Date.AddHours(23);
        }
    }
}
