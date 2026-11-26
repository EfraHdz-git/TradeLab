using TradeLab.Core.Interfaces;
using TradeLab.Core.Models;
using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Services.LiveStrategies;

/// <summary>
/// M15 Trading Strategy Service - Live trading logic for 15-minute entries
/// Adapted from UnifiedMLStrategy15Min for live trading with Capital.com
///
/// KEY FEATURES:
/// - Entry signals checked every 15 minutes (at :00, :15, :30, :45)
/// - Same patterns as H1: EMA21 bounce, EMA50 rejection, RSI overbought
/// - Uses dedicated Capital.com account (configurable via AccountId)
/// - Independent from H1 strategy (can run simultaneously)
/// </summary>
public class M15TradingStrategy
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<M15TradingStrategy> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly SmsNotificationService _smsService;
    private readonly string _connectionString;

    // Track last analyzed M15 candle
    private DateTime _lastAnalyzedM15Candle = DateTime.MinValue;

    // MOMENTUM ENTRY FILTER - ADX thresholds
    private const decimal MIN_ADX_THRESHOLD_SHORT = 10m;  // Reduced from 15 to allow more shorts
    private const decimal MIN_ADX_THRESHOLD_LONG = 10m;   // Reduced from 15 to allow more longs
    private const decimal ADX_BLOCK_LONG_MIN = 35m;
    private const decimal ADX_BLOCK_LONG_MAX = 40m;
    private const decimal ADX_CAP_LONG = 50m;

    // RSI thresholds
    private const decimal RSI_OVERBOUGHT = 70m;

    // ADX SWEET SPOT - Best performing range (no longer using multiplier)
    private const decimal ADX_SWEET_SPOT_MIN = 40m;

    // Adaptive filter settings - tighten requirements after consecutive same-direction losses
    private const int MAX_CONSECUTIVE_LOSSES_TRACKED = 3;
    private const decimal RSI_DECREASE_PER_LOSS_LONG = 5m;     // -5 RSI per loss for longs (base 65 → 60 → 55 → 50)
    private const decimal RSI_INCREASE_PER_LOSS_SHORT = 5m;    // +5 RSI per loss for shorts (base 35 → 40 → 45 → 50)
    private const decimal ADX_INCREASE_PER_LOSS = 3m;          // +3 ADX min per loss (require stronger trend)

    public M15TradingStrategy(
        IServiceProvider serviceProvider,
        ILogger<M15TradingStrategy> logger,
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
    /// Check M15 Entry - Called every 15 minutes
    /// Returns number of trades entered (0 or 1)
    /// </summary>
    public async Task<int> CheckM15EntryAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            // Fetch M15 candles (need enough for indicators)
            var fromDate = DateTime.UtcNow.AddDays(-5);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(instrument, "MINUTE_15", fromDate, toDate);

            if (candles.Count < 50)
            {
                _logger.LogWarning("Not enough M15 candles for {Instrument} entry check", instrument);
                return 0;
            }

            var latestCandle = candles.Last();
            var prevCandle = candles.Count >= 2 ? candles[candles.Count - 2] : null;

            // Candle boundary enforcement - Only at 15-minute marks
            if (latestCandle.Timestamp.Minute % 15 != 0)
            {
                _logger.LogDebug("Skipping M15 entry: Candle not at 15-min boundary (minute={Minute})", latestCandle.Timestamp.Minute);
                return 0;
            }

            // Check if already analyzed
            if (latestCandle.Timestamp <= _lastAnalyzedM15Candle)
            {
                _logger.LogDebug("M15 candle {Time} already analyzed", latestCandle.Timestamp);
                return 0;
            }

            // Check for existing open M15 trade
            var existingTrade = await CheckExistingOpenTradeAsync(instrument, "MINUTE_15");
            if (existingTrade != null)
            {
                _logger.LogInformation("Skipping M15 entry check: Existing {Direction} trade found (TradeId={TradeId})",
                    existingTrade.Direction, existingTrade.TradeId);
                _lastAnalyzedM15Candle = latestCandle.Timestamp;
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
                _logger.LogWarning("Missing indicators for {Instrument} M15 candle at {Time}", instrument, ts);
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
            decimal prevPrice = prevCandle?.ClosePrice ?? currentPrice;

            // Calculate volume SMA
            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;
            decimal volumeRatio = volumeSma > 0 ? (latestCandle.Volume ?? 0m) / volumeSma : 1m;

            _lastAnalyzedM15Candle = latestCandle.Timestamp;

            // === LOG: Starting M15 Strategy Rules Check ===
            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            _logger.LogInformation("📊 M15 STRATEGY RULES CHECK STARTED | {Instrument} | Candle: {CandleTime:yyyy-MM-dd HH:mm} UTC",
                instrument, latestCandle.Timestamp);
            _logger.LogInformation("   Indicators: RSI={Rsi:F2} | ADX={Adx:F2} | EMA9={Ema9:F4} | EMA21={Ema21:F4} | EMA50={Ema50:F4}",
                rsiVal, adxVal, ema9Val, ema21Val, ema50Val);
            _logger.LogInformation("   Price: Open={Open:F4} | High={High:F4} | Low={Low:F4} | Close={Close:F4}",
                latestCandle.OpenPrice, latestCandle.HighPrice, latestCandle.LowPrice, latestCandle.ClosePrice);

            string? direction = null;
            string? entryReason = null;
            decimal positionSize = _configuration.GetValue<decimal>("TradingSystem:M15PositionSize",
                _configuration.GetValue<decimal>("TradingSystem:PositionSize", 500));

            // === GET ADAPTIVE FILTER DATA ===
            // Check for consecutive same-direction losses to tighten entry requirements
            var longLossInfo = await GetConsecutiveSameDirectionLossesAsync("BUY", instrument);
            var shortLossInfo = await GetConsecutiveSameDirectionLossesAsync("SELL", instrument);

            // Calculate adjusted thresholds based on consecutive losses
            decimal adjustedRsiMaxLong = 65m - (longLossInfo.ConsecutiveLosses * RSI_DECREASE_PER_LOSS_LONG);    // 65 → 60 → 55 → 50
            decimal adjustedRsiMinShort = 35m + (shortLossInfo.ConsecutiveLosses * RSI_INCREASE_PER_LOSS_SHORT); // 35 → 40 → 45 → 50
            decimal adjustedAdxMinLong = MIN_ADX_THRESHOLD_LONG + (longLossInfo.ConsecutiveLosses * ADX_INCREASE_PER_LOSS);   // 10 → 13 → 16 → 19
            decimal adjustedAdxMinShort = MIN_ADX_THRESHOLD_SHORT + (shortLossInfo.ConsecutiveLosses * ADX_INCREASE_PER_LOSS); // 10 → 13 → 16 → 19

            if (longLossInfo.ConsecutiveLosses > 0)
            {
                _logger.LogInformation("   🛡️ ADAPTIVE FILTER ACTIVE (LONGS): {Losses} consecutive BUY losses → RSI max: {RsiMax:F0}, ADX min: {AdxMin:F0}",
                    longLossInfo.ConsecutiveLosses, adjustedRsiMaxLong, adjustedAdxMinLong);
            }
            if (shortLossInfo.ConsecutiveLosses > 0)
            {
                _logger.LogInformation("   🛡️ ADAPTIVE FILTER ACTIVE (SHORTS): {Losses} consecutive SELL losses → RSI min: {RsiMin:F0}, ADX min: {AdxMin:F0}",
                    shortLossInfo.ConsecutiveLosses, adjustedRsiMinShort, adjustedAdxMinShort);
            }

            // === PATTERN 1: BOUNCE LONG (EMA21) ===
            _logger.LogInformation("   [RULE 1] M15 BOUNCE LONG Check:");
            _logger.LogInformation("      - PrevCandle.Low ({PrevLow:F4}) <= EMA21*1.005 ({EmaThresh:F4})? {Result}",
                prevCandle?.LowPrice ?? 0, ema21Val * 1.005m, prevCandle != null && prevCandle.LowPrice <= ema21Val * 1.005m);
            _logger.LogInformation("      - PrevClose ({PrevClose:F4}) < EMA21 ({Ema21:F4})? {Result}",
                prevPrice, ema21Val, prevPrice < ema21Val);
            _logger.LogInformation("      - CurrentClose ({CurrentClose:F4}) > EMA21 ({Ema21:F4})? {Result}",
                currentPrice, ema21Val, currentPrice > ema21Val);
            _logger.LogInformation("      - Bullish candle? {Result}", latestCandle.ClosePrice > latestCandle.OpenPrice);
            _logger.LogInformation("      - RSI ({Rsi:F2}) < {RsiMax:F0} (adaptive)? {Result}", rsiVal, adjustedRsiMaxLong, rsiVal < adjustedRsiMaxLong);

            if (prevCandle != null &&
                prevCandle.LowPrice <= ema21Val * 1.005m &&
                prevPrice < ema21Val &&
                currentPrice > ema21Val &&
                latestCandle.ClosePrice > latestCandle.OpenPrice &&
                rsiVal < adjustedRsiMaxLong)
            {
                if (adxVal < adjustedAdxMinLong)
                {
                    _logger.LogWarning("🚫 M15 LONG BLOCKED: ADX {Adx:F1} < {Thresh:F0} (adaptive)", adxVal, adjustedAdxMinLong);
                }
                else if (adxVal >= ADX_BLOCK_LONG_MIN && adxVal < ADX_BLOCK_LONG_MAX)
                {
                    _logger.LogWarning("🚫 M15 LONG BLOCKED: ADX {Adx:F1} in bad zone 35-40", adxVal);
                }
                else if (adxVal >= ADX_CAP_LONG)
                {
                    _logger.LogWarning("🚫 M15 LONG BLOCKED: ADX {Adx:F1} >= {Cap:F0} (capped)", adxVal, ADX_CAP_LONG);
                }
                else
                {
                    direction = "BUY";
                    entryReason = "confirmed_bounce_long_M15";

                    _logger.LogInformation("✅ [M15_LONG] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                        entryReason, positionSize, adxVal, rsiVal);
                }
            }

            // === PATTERN 2: EMA50 REJECTION SHORT ===
            _logger.LogInformation("   [RULE 2] M15 EMA50 REJECTION SHORT Check:");
            _logger.LogInformation("      - PrevCandle.High ({PrevHigh:F4}) >= EMA50*0.995 ({EmaThresh:F4})? {Result}",
                prevCandle?.HighPrice ?? 0, ema50Val * 0.995m, prevCandle != null && prevCandle.HighPrice >= ema50Val * 0.995m);
            _logger.LogInformation("      - PrevClose ({PrevClose:F4}) > EMA50 ({Ema50:F4})? {Result}",
                prevPrice, ema50Val, prevPrice > ema50Val);
            _logger.LogInformation("      - CurrentClose ({CurrentClose:F4}) < EMA50 ({Ema50:F4})? {Result}",
                currentPrice, ema50Val, currentPrice < ema50Val);
            _logger.LogInformation("      - Bearish candle? {Result}", latestCandle.ClosePrice < latestCandle.OpenPrice);
            _logger.LogInformation("      - RSI ({Rsi:F2}) > {RsiMin:F0} (adaptive)? {Result}", rsiVal, adjustedRsiMinShort, rsiVal > adjustedRsiMinShort);

            if (direction == null && prevCandle != null &&
                prevCandle.HighPrice >= ema50Val * 0.995m &&
                prevPrice > ema50Val &&
                currentPrice < ema50Val &&
                latestCandle.ClosePrice < latestCandle.OpenPrice &&
                rsiVal > adjustedRsiMinShort)
            {
                if (adxVal < adjustedAdxMinShort)
                {
                    _logger.LogWarning("🚫 M15 EMA50 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0} (adaptive)", adxVal, adjustedAdxMinShort);
                }
                else
                {
                    direction = "SELL";
                    entryReason = "confirmed_rejection_short_EMA50_M15";

                    _logger.LogInformation("✅ [M15_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                        entryReason, positionSize, adxVal, rsiVal);
                }
            }

            // === PATTERN 3: RSI OVERBOUGHT SHORT ===
            decimal candleBody = latestCandle.OpenPrice - latestCandle.ClosePrice;
            decimal candleRange = latestCandle.HighPrice - latestCandle.LowPrice;

            _logger.LogInformation("   [RULE 3] M15 RSI OVERBOUGHT SHORT Check:");
            _logger.LogInformation("      - RSI ({Rsi:F2}) > {Threshold} (OVERBOUGHT)? {Result}",
                rsiVal, RSI_OVERBOUGHT, rsiVal > RSI_OVERBOUGHT);
            _logger.LogInformation("      - Bearish candle? {Result}", latestCandle.ClosePrice < latestCandle.OpenPrice);
            _logger.LogInformation("      - Body > Range*0.6? {Result}", candleBody > candleRange * 0.6m);

            if (direction == null &&
                rsiVal > RSI_OVERBOUGHT &&
                latestCandle.ClosePrice < latestCandle.OpenPrice &&
                candleBody > candleRange * 0.6m)
            {
                if (adxVal < adjustedAdxMinShort)
                {
                    _logger.LogWarning("🚫 M15 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0} (adaptive)", adxVal, adjustedAdxMinShort);
                }
                else
                {
                    direction = "SELL";
                    entryReason = "rsi_overbought_confirmed_M15";

                    _logger.LogInformation("✅ [M15_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                        entryReason, positionSize, adxVal, rsiVal);
                }
            }

            // No entry signal found
            if (direction == null)
            {
                _logger.LogInformation("📊 M15 STRATEGY RULES CHECK COMPLETED | NO SIGNAL FOUND");
                _logger.LogInformation("   Summary: All 3 M15 rules checked - none matched");
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                return 0;
            }

            // === ONE TRADE PER ACCOUNT RULE ===
            var existingPosition = await CheckExistingPositionOnAccountAsync(instrument);
            if (existingPosition != null)
            {
                _logger.LogWarning("🚫 M15 Entry BLOCKED: Already have {Direction} position open on this account (TradeId={TradeId}). Only one active trade per account allowed.",
                    existingPosition.Direction, existingPosition.TradeId);
                return 0;
            }

            _logger.LogInformation("📊 M15 STRATEGY RULES CHECK COMPLETED | ✅ SIGNAL FOUND: {Direction}", direction);
            _logger.LogInformation("🎯 M15 Rule-Based Entry: {Instrument} {Direction} - {Reason}, Price={Price}, RSI={Rsi:F1}, ADX={Adx:F1}, Size={Size}",
                instrument, direction, entryReason, currentPrice, rsiVal, adxVal, positionSize);
            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");

            // Place live trade on M15 account
            await PlaceM15LiveTradeAsync(
                instrument,
                "MINUTE_15",
                direction,
                currentPrice,
                entryReason!,
                ema9Val, ema21Val, ema50Val, rsiVal,
                atrVal, bbVal.Upper, bbVal.Lower, bbVal.Width,
                macdVal.MACD, macdVal.Signal, adxVal,
                latestCandle.Volume, volumeSma, volumeRatio,
                positionSize
            );

            return 1;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking M15 rule-based entry");
            return 0;
        }
    }

    /// <summary>
    /// Place M15 live trade on the dedicated M15 Capital.com account
    /// </summary>
    private async Task PlaceM15LiveTradeAsync(string epic, string resolution, string direction, decimal currentPrice,
        string entryReason,
        decimal entryEma9, decimal entryEma21, decimal entryEma50, decimal entryRsi,
        decimal? entryAtr, decimal? entryBbUpper, decimal? entryBbLower, decimal? entryBbWidth,
        decimal? entryMacd, decimal? entryMacdSignal, decimal? entryAdx,
        decimal? entryVolume, decimal? entryVolumeSma, decimal? entryVolumeRatio,
        decimal positionSize)
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

            _logger.LogInformation("Placing M15 LIVE {Direction} trade for {Epic} at {Price} with size {Size}",
                direction, epic, currentPrice, positionSize);

            // Authenticate with Capital.com
            var apiKey = _configuration["CapitalCom:ApiKey"];
            var identifier = _configuration["CapitalCom:Identifier"];
            var password = _configuration["CapitalCom:Password"];

            var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
            if (!authenticated)
            {
                _logger.LogError("Failed to authenticate with Capital.com for M15 trade entry");
                return;
            }

            // Switch to M15 account
            var m15AccountId = _configuration["CapitalCom:M15AccountId"];
            if (!string.IsNullOrEmpty(m15AccountId))
            {
                var switched = await capitalComService.SwitchAccountAsync(m15AccountId);
                if (!switched)
                {
                    _logger.LogError("Failed to switch to M15 account {AccountId}", m15AccountId);
                    return;
                }
                _logger.LogInformation("Switched to M15 account: {AccountId}", m15AccountId);
            }
            else
            {
                _logger.LogWarning("M15AccountId not configured - using default account");
            }

            // Create position
            var response = await capitalComService.CreatePositionAsync(
                epic,
                direction,
                positionSize,
                stopLevel: null,
                profitLevel: null);

            if (string.IsNullOrEmpty(response.DealReference))
            {
                _logger.LogError("Failed to create M15 position - no deal reference");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Failed to Create M15 Position",
                    "M15 position creation returned no deal reference",
                    "M15TradingStrategy.PlaceM15LiveTradeAsync",
                    null,
                    $"Epic: {epic}, Direction: {direction}, Size: {positionSize}");
                return;
            }

            _logger.LogInformation("M15 Position created: DealReference={DealRef}", response.DealReference);

            // Wait for confirmation
            await Task.Delay(2000);

            var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);

            if (confirmation.DealStatus != "ACCEPTED")
            {
                _logger.LogError("M15 Position was not accepted: {Status}", confirmation.DealStatus);
                return;
            }

            var workingOrderId = confirmation.DealId ?? confirmation.AffectedDeals?.FirstOrDefault()?.DealId;

            if (string.IsNullOrEmpty(workingOrderId))
            {
                _logger.LogError("No dealId in M15 confirmation");
                return;
            }

            // Get actual position
            await Task.Delay(1000);
            var allPositions = await capitalComService.GetAllPositionsAsync();

            var actualPosition = allPositions.Positions.FirstOrDefault(p =>
                p.WorkingOrderId.Equals(workingOrderId, StringComparison.OrdinalIgnoreCase));

            if (actualPosition == null)
            {
                actualPosition = allPositions.Positions.FirstOrDefault(p =>
                    p.Epic.Equals(epic, StringComparison.OrdinalIgnoreCase) &&
                    p.Direction.Equals(direction, StringComparison.OrdinalIgnoreCase));
            }

            if (actualPosition == null)
            {
                _logger.LogError("Could not find the M15 position on Capital.com");
                return;
            }

            var dealId = actualPosition.DealId;

            _logger.LogInformation("M15 LIVE Trade CONFIRMED: DealId={DealId}, Entry={Entry}, Reason={Reason}",
                dealId, confirmation.Level, entryReason);

            // Save to database
            var entryLevel = confirmation.Level != 0 ? confirmation.Level : currentPrice;
            await SaveM15TradeToDatabaseAsync(dealId, epic, resolution, direction, entryLevel, positionSize,
                entryReason, entryEma9, entryEma21, entryEma50, entryRsi,
                entryAtr, entryBbUpper, entryBbLower, entryBbWidth,
                entryMacd, entryMacdSignal, entryAdx,
                entryVolume, entryVolumeSma, entryVolumeRatio);

            // Send SMS notification for new trade entry
            await _smsService.SendTradeEntryNotificationAsync(
                "M15 Rule-Based",
                epic,
                direction,
                entryLevel,
                positionSize,
                entryReason);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error placing M15 live trade");
            await _emailService.SendCriticalErrorNotificationAsync(
                "Exception During M15 Trade Entry",
                ex.Message,
                "M15TradingStrategy.PlaceM15LiveTradeAsync",
                ex.StackTrace,
                $"Epic: {epic}, Direction: {direction}, Size: {positionSize}");
        }
    }

    /// <summary>
    /// Save M15 trade to database
    /// </summary>
    private async Task<long> SaveM15TradeToDatabaseAsync(string dealId, string epic, string resolution, string direction,
        decimal entryPrice, decimal size, string entryReason,
        decimal entryEma9, decimal entryEma21, decimal entryEma50, decimal entryRsi,
        decimal? entryAtr, decimal? entryBbUpper, decimal? entryBbLower, decimal? entryBbWidth,
        decimal? entryMacd, decimal? entryMacdSignal, decimal? entryAdx,
        decimal? entryVolume, decimal? entryVolumeSma, decimal? entryVolumeRatio)
    {
        using var connection = new SqlConnection(_connectionString);

        var entryBbMiddle = entryBbUpper.HasValue && entryBbLower.HasValue
            ? (entryBbUpper.Value + entryBbLower.Value) / 2
            : (decimal?)null;

        var entryMacdHistogram = entryMacd.HasValue && entryMacdSignal.HasValue
            ? entryMacd.Value - entryMacdSignal.Value
            : (decimal?)null;

        var sql = @"
            INSERT INTO trades (user_id, bot_id, tradingview_trade_id, capital_deal_id, instrument, timeframe, direction,
                               entry_price, entry_time, entry_reason, size, status, account_id,
                               entry_ema9, entry_ema21, entry_ema50, entry_rsi,
                               entry_atr, entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
                               entry_macd, entry_macd_signal, entry_macd_histogram, entry_adx,
                               entry_volume, entry_volume_sma, entry_volume_ratio,
                               rsi_value, ml_approved, ml_confidence, ml_model_version,
                               created_at)
            VALUES (1, 1, @TradingViewTradeId, @DealId, @Instrument, @Timeframe, @Direction,
                   @EntryPrice, @EntryTime, @EntryReason, @Size, 'OPEN', @AccountId,
                   @EntryEma9, @EntryEma21, @EntryEma50, @EntryRsi,
                   @EntryAtr, @EntryBbUpper, @EntryBbMiddle, @EntryBbLower, @EntryBbWidth,
                   @EntryMacd, @EntryMacdSignal, @EntryMacdHistogram, @EntryAdx,
                   @EntryVolume, @EntryVolumeSma, @EntryVolumeRatio,
                   @RsiValue, 1, 1.0, 'M15_RULE_BASED_v1',
                   GETUTCDATE());
            SELECT CAST(SCOPE_IDENTITY() as bigint);";

        // Get M15 account ID from configuration
        var m15AccountId = _configuration["CapitalCom:M15AccountId"];

        var tradeId = await connection.ExecuteScalarAsync<long>(sql, new
        {
            TradingViewTradeId = $"M15_LIVE_{dealId}",
            DealId = dealId,
            Instrument = epic,
            Timeframe = resolution,
            Direction = direction,
            EntryPrice = entryPrice,
            EntryTime = DateTime.UtcNow,
            EntryReason = entryReason,
            Size = size,
            AccountId = m15AccountId,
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
            RsiValue = entryRsi
        });

        _logger.LogInformation("M15 trade saved: TradeId={TradeId}", tradeId);
        return tradeId;
    }

    private async Task<OpenTradeRecord?> CheckExistingOpenTradeAsync(string instrument, string resolution)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            // Get M15 account ID to ensure we only check this account's positions
            var m15AccountId = _configuration["CapitalCom:M15AccountId"];

            return await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(
                @"SELECT trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                         instrument AS Instrument, timeframe AS Timeframe,
                         direction AS Direction, entry_price AS EntryPrice,
                         entry_time AS EntryTime, size AS Size, account_id AS AccountId
                  FROM trades
                  WHERE instrument = @Instrument
                    AND timeframe = @Resolution
                    AND account_id = @AccountId
                    AND status = 'OPEN'
                    AND exit_time IS NULL",
                new { Instrument = instrument, Resolution = resolution, AccountId = m15AccountId });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking for existing M15 trade");
            return null;
        }
    }

    /// <summary>
    /// Check if there is ANY existing open position on this M15 account (regardless of direction)
    /// CRITICAL: Only ONE active trade per account - no duplicates, no hedging
    /// Now also checks Capital.com API as authoritative source and re-syncs orphan positions
    /// Returns the existing trade if found, null otherwise
    /// </summary>
    private async Task<OpenTradeRecord?> CheckExistingPositionOnAccountAsync(string instrument)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            // Get M15 account ID
            var m15AccountId = _configuration["CapitalCom:M15AccountId"];

            // STEP 1: Check DB first (fast)
            var existingTrade = await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(
                @"SELECT trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                         instrument AS Instrument, timeframe AS Timeframe,
                         direction AS Direction, entry_price AS EntryPrice,
                         entry_time AS EntryTime, size AS Size, account_id AS AccountId
                  FROM trades
                  WHERE instrument = @Instrument
                    AND account_id = @AccountId
                    AND status = 'OPEN'
                    AND exit_time IS NULL",
                new { Instrument = instrument, AccountId = m15AccountId });

            if (existingTrade != null)
            {
                return existingTrade;
            }

            // STEP 2: Check Capital.com API (authoritative source)
            // This catches orphan positions that exist in Capital.com but not in DB
            try
            {
                using var scope = _serviceProvider.CreateScope();
                var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

                var apiKey = _configuration["CapitalCom:ApiKey"];
                var identifier = _configuration["CapitalCom:Identifier"];
                var password = _configuration["CapitalCom:Password"];

                if (!string.IsNullOrEmpty(apiKey))
                {
                    var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
                    if (authenticated)
                    {
                        // Switch to this strategy's account
                        await capitalComService.SwitchAccountAsync(m15AccountId!);

                        var positions = await capitalComService.GetAllPositionsAsync();
                        var matchingPosition = positions.Positions.FirstOrDefault(p => p.Epic == instrument);

                        if (matchingPosition != null)
                        {
                            _logger.LogWarning("🚨 ORPHAN POSITION DETECTED: Found position in Capital.com but NOT in DB! DealId={DealId}, Direction={Direction}, Size={Size}",
                                matchingPosition.DealId, matchingPosition.Direction, matchingPosition.Size);

                            // Try to find a recently closed trade in DB that matches this deal ID
                            var orphanMatch = await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(
                                @"SELECT trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                                         instrument AS Instrument, timeframe AS Timeframe,
                                         direction AS Direction, entry_price AS EntryPrice,
                                         entry_time AS EntryTime, size AS Size, account_id AS AccountId
                                  FROM trades
                                  WHERE capital_deal_id = @DealId
                                    AND account_id = @AccountId",
                                new { DealId = matchingPosition.DealId, AccountId = m15AccountId });

                            if (orphanMatch != null)
                            {
                                // Found matching trade - re-open it in DB
                                _logger.LogInformation("🔄 RE-OPENING orphan trade in DB: TradeId={TradeId}, DealId={DealId}",
                                    orphanMatch.TradeId, matchingPosition.DealId);

                                await connection.ExecuteAsync(
                                    @"UPDATE trades
                                      SET status = 'OPEN',
                                          exit_time = NULL,
                                          exit_price = NULL,
                                          profit_loss = NULL,
                                          exit_reason = NULL
                                      WHERE trade_id = @TradeId",
                                    new { TradeId = orphanMatch.TradeId });

                                orphanMatch.Direction = matchingPosition.Direction;
                                return orphanMatch;
                            }
                            else
                            {
                                // No matching trade found - create a blocking record
                                _logger.LogError("❌ CRITICAL: Orphan position in Capital.com has NO matching trade in DB! Manual intervention required. DealId={DealId}",
                                    matchingPosition.DealId);

                                return new OpenTradeRecord
                                {
                                    TradeId = -1,
                                    CapitalDealId = matchingPosition.DealId,
                                    Instrument = instrument,
                                    Direction = matchingPosition.Direction,
                                    EntryPrice = matchingPosition.Level,
                                    Size = matchingPosition.Size,
                                    AccountId = m15AccountId
                                };
                            }
                        }
                    }
                }
            }
            catch (Exception apiEx)
            {
                _logger.LogWarning(apiEx, "Failed to check Capital.com for orphan positions (will rely on DB only)");
            }

            return null;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking for existing position on M15 account for {Instrument}",
                instrument);
            return null;
        }
    }

    /// <summary>
    /// Get count of consecutive same-direction losses for this strategy
    /// Used to apply adaptive filters (tighter requirements after consecutive losses)
    /// RESETS each trading day (Sunday 23:00 UTC is market open)
    /// </summary>
    private async Task<ConsecutiveLossInfo> GetConsecutiveSameDirectionLossesAsync(string direction, string instrument)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var m15AccountId = _configuration["CapitalCom:M15AccountId"];

            // Calculate start of current trading session
            var tradingDayStart = GetTradingDayStart();

            _logger.LogDebug("   M15 Adaptive Filter: Current trading day started at {Start:yyyy-MM-dd HH:mm} UTC", tradingDayStart);

            // Get recent closed trades for this strategy, ordered by exit_time DESC
            // Only count losses from the current trading session
            var recentTrades = await connection.QueryAsync<(string Direction, decimal? ProfitLoss, DateTime? ExitTime)>(
                @"SELECT TOP 10 direction, profit_loss, exit_time
                  FROM trades
                  WHERE instrument = @Instrument
                    AND account_id = @AccountId
                    AND timeframe = 'MINUTE_15'
                    AND status = 'CLOSED'
                    AND exit_time IS NOT NULL
                    AND exit_time >= @TradingDayStart
                  ORDER BY exit_time DESC",
                new { Instrument = instrument, AccountId = m15AccountId, TradingDayStart = tradingDayStart });

            var trades = recentTrades.ToList();

            if (trades.Count == 0)
            {
                _logger.LogDebug("   M15 Adaptive Filter: No closed trades today - starting fresh");
                return new ConsecutiveLossInfo { ConsecutiveLosses = 0, LastLossTime = null };
            }

            int consecutiveLosses = 0;
            DateTime? lastLossTime = null;

            // Count consecutive same-direction losses from most recent
            foreach (var trade in trades)
            {
                // Only count same direction trades
                if (trade.Direction != direction)
                {
                    break; // Different direction trade breaks the streak
                }

                // Check if it's a loss (profit_loss <= 0)
                if (trade.ProfitLoss.HasValue && trade.ProfitLoss.Value <= 0)
                {
                    consecutiveLosses++;
                    if (lastLossTime == null)
                    {
                        lastLossTime = trade.ExitTime;
                    }
                }
                else
                {
                    break; // Win breaks the streak
                }
            }

            // Cap at MAX_CONSECUTIVE_LOSSES_TRACKED
            consecutiveLosses = Math.Min(consecutiveLosses, MAX_CONSECUTIVE_LOSSES_TRACKED);

            if (consecutiveLosses > 0)
            {
                _logger.LogInformation("   📊 M15 Adaptive Filter: Found {Count} consecutive {Direction} losses (today only)",
                    consecutiveLosses, direction);
            }

            return new ConsecutiveLossInfo
            {
                ConsecutiveLosses = consecutiveLosses,
                LastLossTime = lastLossTime
            };
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting M15 consecutive losses for {Direction} {Instrument}",
                direction, instrument);
            return new ConsecutiveLossInfo { ConsecutiveLosses = 0, LastLossTime = null };
        }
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
            return utcNow.Date.AddDays(-1).AddHours(23);
        }

        // If it's Sunday before 23:00, market is closed - use previous Friday
        if (dayOfWeek == DayOfWeek.Sunday && hour < 23)
        {
            return utcNow.Date.AddDays(-2).AddHours(23);
        }

        // If it's Sunday 23:00 or later, that's when the new trading week starts
        if (dayOfWeek == DayOfWeek.Sunday && hour >= 23)
        {
            return utcNow.Date.AddHours(23);
        }

        // For weekdays (Mon-Fri):
        // Before 23:00 UTC: Trading day started at previous day 23:00 UTC
        // After 23:00 UTC: Trading day started at current day 23:00 UTC
        if (hour < 23)
        {
            return utcNow.Date.AddDays(-1).AddHours(23);
        }
        else
        {
            return utcNow.Date.AddHours(23);
        }
    }
}
