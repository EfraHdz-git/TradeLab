using TradeLab.Core.Interfaces;
using TradeLab.Core.Models;
using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Services.LiveStrategies;

/// <summary>
/// H1 Trading Strategy Service - Live trading logic for hourly entries
/// Adapted from TradingDecisionService for better code organization
///
/// KEY FEATURES:
/// - Entry signals checked every hour (at :00)
/// - Same patterns as M15: EMA21 bounce, EMA50 rejection, RSI overbought
/// - Uses dedicated Capital.com account (configurable via H1AccountId)
/// - Independent from M15 strategy (can run simultaneously)
/// </summary>
public class H1TradingStrategy
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<H1TradingStrategy> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly SmsNotificationService _smsService;
    private readonly string _connectionString;

    // Track last analyzed H1 candle
    private DateTime _lastAnalyzedHourCandle = DateTime.MinValue;

    // MOMENTUM ENTRY FILTER - ADX thresholds
    private const decimal MIN_ADX_THRESHOLD_SHORT = 10m;  // Reduced from 15 to allow more shorts
    private const decimal MIN_ADX_THRESHOLD_LONG = 10m;   // Reduced from 15 to allow more longs
    private const decimal ADX_BLOCK_LONG_MIN = 35m;       // Block longs if ADX between 35-40
    private const decimal ADX_BLOCK_LONG_MAX = 40m;       // Block longs if ADX between 35-40
    private const decimal ADX_CAP_LONG = 50m;             // Cap longs at ADX 50 (no entries above)

    // RSI thresholds
    private const decimal RSI_OVERBOUGHT = 70m;

    // ADX SWEET SPOT - Best performing range (no longer using multiplier)
    private const decimal ADX_SWEET_SPOT_MIN = 40m;

    public H1TradingStrategy(
        IServiceProvider serviceProvider,
        ILogger<H1TradingStrategy> logger,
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
    /// Check H1 Entry - Called every hour at :00
    /// Returns number of trades entered (0 or 1)
    /// </summary>
    public async Task<int> CheckH1EntryAsync()
    {
        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var instrument = _configuration["TradingSystem:Instrument"] ?? "NATURALGAS";

            // Fetch HOUR candles
            var fromDate = DateTime.UtcNow.AddDays(-60);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 50)
            {
                _logger.LogWarning("Not enough HOUR candles for {Instrument} entry check", instrument);
                return 0;
            }

            var latestCandle = candles.Last();
            var prevCandle = candles.Count >= 2 ? candles[candles.Count - 2] : null;

            // Candle boundary enforcement - Only analyze hourly candles at :00 minutes
            if (latestCandle.Timestamp.Minute != 0)
            {
                _logger.LogDebug("Skipping H1 entry: Candle not at hour boundary (minute={Minute})", latestCandle.Timestamp.Minute);
                return 0;
            }

            // Check if already analyzed
            if (latestCandle.Timestamp <= _lastAnalyzedHourCandle)
            {
                _logger.LogDebug("HOUR candle {Time} already analyzed", latestCandle.Timestamp);
                return 0;
            }

            // Check for existing open trade
            var existingTrade = await CheckExistingOpenTradeAsync(instrument, "HOUR");
            if (existingTrade != null)
            {
                _logger.LogInformation("Skipping H1 entry check: Existing {Direction} trade found (TradeId={TradeId}, DealId={DealId})",
                    existingTrade.Direction, existingTrade.TradeId, existingTrade.CapitalDealId);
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
            var prevTs = prevCandle?.Timestamp;

            // Validate indicators
            if (!(ema9.ContainsKey(ts) && ema21.ContainsKey(ts) && ema50.ContainsKey(ts) &&
                  rsi.ContainsKey(ts) && adx.ContainsKey(ts) && atr.ContainsKey(ts) &&
                  bb.ContainsKey(ts) && macd.ContainsKey(ts)))
            {
                _logger.LogWarning("Missing indicators for {Instrument} H1 candle at {Time}", instrument, ts);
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

            // Calculate volume SMA and ratio
            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;
            decimal volumeRatio = volumeSma > 0 ? (latestCandle.Volume ?? 0m) / volumeSma : 1m;

            _lastAnalyzedHourCandle = latestCandle.Timestamp;

            // === LOG: Starting H1 Strategy Rules Check ===
            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            _logger.LogInformation("📊 H1 STRATEGY RULES CHECK STARTED | {Instrument} | Candle: {CandleTime:yyyy-MM-dd HH:mm} UTC",
                instrument, latestCandle.Timestamp);
            _logger.LogInformation("   Indicators: RSI={Rsi:F2} | ADX={Adx:F2} | EMA9={Ema9:F4} | EMA21={Ema21:F4} | EMA50={Ema50:F4}",
                rsiVal, adxVal, ema9Val, ema21Val, ema50Val);
            _logger.LogInformation("   Price: Open={Open:F4} | High={High:F4} | Low={Low:F4} | Close={Close:F4}",
                latestCandle.OpenPrice, latestCandle.HighPrice, latestCandle.LowPrice, latestCandle.ClosePrice);
            if (prevCandle != null)
            {
                _logger.LogInformation("   Prev Candle: Open={Open:F4} | High={High:F4} | Low={Low:F4} | Close={Close:F4}",
                    prevCandle.OpenPrice, prevCandle.HighPrice, prevCandle.LowPrice, prevCandle.ClosePrice);
            }

            string? direction = null;
            string? entryReason = null;
            decimal positionSize = _configuration.GetValue<decimal>("TradingSystem:PositionSize", 500);

            // === PATTERN 1: BOUNCE LONG ===
            // Confirmed bounce from EMA21 support
            _logger.LogInformation("   [RULE 1] BOUNCE LONG Check:");
            _logger.LogInformation("      - PrevCandle.Low ({PrevLow:F4}) <= EMA21*1.005 ({EmaThresh:F4})? {Result}",
                prevCandle?.LowPrice ?? 0, ema21Val * 1.005m, prevCandle != null && prevCandle.LowPrice <= ema21Val * 1.005m);
            _logger.LogInformation("      - PrevClose ({PrevClose:F4}) < EMA21 ({Ema21:F4})? {Result}",
                prevPrice, ema21Val, prevPrice < ema21Val);
            _logger.LogInformation("      - CurrentClose ({CurrentClose:F4}) > EMA21 ({Ema21:F4})? {Result}",
                currentPrice, ema21Val, currentPrice > ema21Val);
            _logger.LogInformation("      - Bullish candle (Close > Open)? {Result}", latestCandle.ClosePrice > latestCandle.OpenPrice);
            _logger.LogInformation("      - RSI ({Rsi:F2}) < 65? {Result}", rsiVal, rsiVal < 65);

            if (prevCandle != null &&
                prevCandle.LowPrice <= ema21Val * 1.005m &&  // Prev touched EMA21
                prevPrice < ema21Val &&                      // Prev closed below
                currentPrice > ema21Val &&                   // Current closed ABOVE - CONFIRMATION!
                latestCandle.ClosePrice > latestCandle.OpenPrice &&  // Bullish candle
                rsiVal < 65)                                 // Not overbought
            {
                // ADX filter for longs - min threshold
                if (adxVal < MIN_ADX_THRESHOLD_LONG)
                {
                    _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} < {Thresh:F0}", adxVal, MIN_ADX_THRESHOLD_LONG);
                }
                // ADX block zone for longs - ADX 35-40 is a bad zone
                else if (adxVal >= ADX_BLOCK_LONG_MIN && adxVal < ADX_BLOCK_LONG_MAX)
                {
                    _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} in bad zone 35-40", adxVal);
                }
                // ADX cap for longs - no entries above 50
                else if (adxVal >= ADX_CAP_LONG)
                {
                    _logger.LogWarning("🚫 LONG BLOCKED: ADX {Adx:F1} >= {Cap:F0} (capped)", adxVal, ADX_CAP_LONG);
                }
                else
                {
                    direction = "BUY";
                    entryReason = "confirmed_bounce_long";

                    _logger.LogInformation("✅ [RULES_LONG] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                        entryReason, positionSize, adxVal, rsiVal);
                }
            }

            // === PATTERN 2: EMA50 REJECTION SHORT ===
            // Confirmed rejection from EMA50 resistance (matches UnifiedMLStrategy exactly)
            _logger.LogInformation("   [RULE 2] EMA50 REJECTION SHORT Check:");
            _logger.LogInformation("      - PrevCandle.High ({PrevHigh:F4}) >= EMA50*0.995 ({EmaThresh:F4})? {Result}",
                prevCandle?.HighPrice ?? 0, ema50Val * 0.995m, prevCandle != null && prevCandle.HighPrice >= ema50Val * 0.995m);
            _logger.LogInformation("      - PrevClose ({PrevClose:F4}) > EMA50 ({Ema50:F4})? {Result}",
                prevPrice, ema50Val, prevPrice > ema50Val);
            _logger.LogInformation("      - CurrentClose ({CurrentClose:F4}) < EMA50 ({Ema50:F4})? {Result}",
                currentPrice, ema50Val, currentPrice < ema50Val);
            _logger.LogInformation("      - Bearish candle (Close < Open)? {Result}", latestCandle.ClosePrice < latestCandle.OpenPrice);
            _logger.LogInformation("      - RSI ({Rsi:F2}) > 35? {Result}", rsiVal, rsiVal > 35);

            if (direction == null && prevCandle != null &&
                prevCandle.HighPrice >= ema50Val * 0.995m &&         // Prev touched EMA50
                prevPrice > ema50Val &&                               // Prev closed above
                currentPrice < ema50Val &&                            // Current closed BELOW - CONFIRMATION!
                latestCandle.ClosePrice < latestCandle.OpenPrice &&   // Bearish candle
                rsiVal > 35)                                          // Not oversold
            {
                // ADX filter for EMA50 rejection shorts
                if (adxVal < MIN_ADX_THRESHOLD_SHORT)
                {
                    _logger.LogWarning("🚫 EMA50 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0}", adxVal, MIN_ADX_THRESHOLD_SHORT);
                }
                else
                {
                    direction = "SELL";
                    entryReason = "confirmed_rejection_short_EMA50";

                    _logger.LogInformation("✅ [RULES_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                        entryReason, positionSize, adxVal, rsiVal);
                }
            }

            // === PATTERN 3: RSI OVERBOUGHT SHORT ===
            // Extreme RSI overbought + bearish reversal candle
            decimal candleBody = latestCandle.OpenPrice - latestCandle.ClosePrice;
            decimal candleRange = latestCandle.HighPrice - latestCandle.LowPrice;
            decimal bodyRatio = candleRange > 0 ? candleBody / candleRange : 0;

            _logger.LogInformation("   [RULE 3] RSI OVERBOUGHT SHORT Check:");
            _logger.LogInformation("      - RSI ({Rsi:F2}) > {Threshold} (OVERBOUGHT)? {Result}",
                rsiVal, RSI_OVERBOUGHT, rsiVal > RSI_OVERBOUGHT);
            _logger.LogInformation("      - Bearish candle (Close < Open)? {Result}", latestCandle.ClosePrice < latestCandle.OpenPrice);
            _logger.LogInformation("      - Body ({Body:F4}) > Range*0.6 ({RangeThresh:F4})? {Result} (BodyRatio: {Ratio:F2})",
                candleBody, candleRange * 0.6m, candleBody > candleRange * 0.6m, bodyRatio);

            if (direction == null &&
                rsiVal > RSI_OVERBOUGHT &&
                latestCandle.ClosePrice < latestCandle.OpenPrice &&
                (latestCandle.OpenPrice - latestCandle.ClosePrice) > (latestCandle.HighPrice - latestCandle.LowPrice) * 0.6m)
            {
                // ADX filter for shorts
                if (adxVal < MIN_ADX_THRESHOLD_SHORT)
                {
                    _logger.LogWarning("🚫 SHORT BLOCKED: ADX {Adx:F1} < {Thresh:F0}", adxVal, MIN_ADX_THRESHOLD_SHORT);
                }
                else
                {
                    direction = "SELL";
                    entryReason = "rsi_overbought_confirmed";

                    _logger.LogInformation("✅ [RULES_SHORT] {Pattern} | Size: {Size} | ADX: {Adx:F1} | RSI: {Rsi:F1}",
                        entryReason, positionSize, adxVal, rsiVal);
                }
            }

            // No entry signal found
            if (direction == null)
            {
                _logger.LogInformation("📊 H1 STRATEGY RULES CHECK COMPLETED | NO SIGNAL FOUND");
                _logger.LogInformation("   Summary: All 3 rules checked - none matched current market conditions");
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                return 0;
            }

            // === ONE TRADE PER ACCOUNT RULE ===
            var existingPosition = await CheckExistingPositionOnAccountAsync(instrument);
            if (existingPosition != null)
            {
                _logger.LogWarning("🚫 H1 Entry BLOCKED: Already have {Direction} position open on this account (TradeId={TradeId}). Only one active trade per account allowed.",
                    existingPosition.Direction, existingPosition.TradeId);
                return 0;
            }

            _logger.LogInformation("📊 H1 STRATEGY RULES CHECK COMPLETED | ✅ SIGNAL FOUND: {Direction}", direction);
            _logger.LogInformation("🎯 H1 Rule-Based Entry: {Instrument} {Direction} - {Reason}, Price={Price}, RSI={Rsi:F1}, ADX={Adx:F1}, Size={Size}",
                instrument, direction, entryReason, currentPrice, rsiVal, adxVal, positionSize);
            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");

            // Place live trade on H1 account
            await PlaceH1LiveTradeAsync(
                instrument,
                "HOUR",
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
            _logger.LogError(ex, "Error checking H1 rule-based entry");
            return 0;
        }
    }

    /// <summary>
    /// Place H1 live trade on the dedicated H1 Capital.com account
    /// </summary>
    private async Task PlaceH1LiveTradeAsync(string epic, string resolution, string direction, decimal currentPrice,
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

            _logger.LogInformation("Placing H1 LIVE {Direction} trade for {Epic} at {Price} with size {Size}",
                direction, epic, currentPrice, positionSize);

            // Authenticate with Capital.com
            var apiKey = _configuration["CapitalCom:ApiKey"];
            var identifier = _configuration["CapitalCom:Identifier"];
            var password = _configuration["CapitalCom:Password"];

            var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
            if (!authenticated)
            {
                _logger.LogError("Failed to authenticate with Capital.com for H1 trade entry");
                return;
            }

            // Switch to H1 account
            var h1AccountId = _configuration["CapitalCom:H1AccountId"];
            if (!string.IsNullOrEmpty(h1AccountId))
            {
                var switched = await capitalComService.SwitchAccountAsync(h1AccountId);
                if (!switched)
                {
                    _logger.LogError("Failed to switch to H1 account {AccountId}", h1AccountId);
                    return;
                }
                _logger.LogInformation("Switched to H1 account: {AccountId}", h1AccountId);
            }
            else
            {
                _logger.LogWarning("H1AccountId not configured - using default account");
            }

            // Create position via Capital.com API (no fixed SL/TP - PositionMonitor handles exits)
            var response = await capitalComService.CreatePositionAsync(
                epic,
                direction,
                positionSize,
                stopLevel: null,
                profitLevel: null);

            if (string.IsNullOrEmpty(response.DealReference))
            {
                _logger.LogError("Failed to create H1 position - no deal reference");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Failed to Create H1 Position",
                    "H1 position creation returned no deal reference from Capital.com",
                    "H1TradingStrategy.PlaceH1LiveTradeAsync",
                    null,
                    $"Epic: {epic}, Direction: {direction}, Size: {positionSize}, Entry Price: {currentPrice}");
                return;
            }

            _logger.LogInformation("H1 Position created: DealReference={DealRef}", response.DealReference);

            // Wait for confirmation
            await Task.Delay(2000);

            var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);

            if (confirmation.DealStatus != "ACCEPTED")
            {
                _logger.LogError("H1 Position was not accepted: {Status}", confirmation.DealStatus);
                await _emailService.SendCriticalErrorNotificationAsync(
                    "H1 Position Not Accepted",
                    $"Capital.com rejected the H1 position with status: {confirmation.DealStatus}",
                    "H1TradingStrategy.PlaceH1LiveTradeAsync",
                    null,
                    $"Epic: {epic}, Direction: {direction}, Size: {positionSize}, DealReference: {response.DealReference}");
                return;
            }

            var workingOrderId = confirmation.DealId ?? confirmation.AffectedDeals?.FirstOrDefault()?.DealId;

            if (string.IsNullOrEmpty(workingOrderId))
            {
                _logger.LogError("No dealId in H1 confirmation");
                await _emailService.SendCriticalErrorNotificationAsync(
                    "Missing H1 Deal ID",
                    "H1 position confirmation did not contain a deal ID",
                    "H1TradingStrategy.PlaceH1LiveTradeAsync",
                    null,
                    $"Epic: {epic}, Direction: {direction}, DealReference: {response.DealReference}, DealStatus: {confirmation.DealStatus}");
                return;
            }

            _logger.LogInformation("H1 Position confirmed - WorkingOrderId={WorkingOrderId}, Epic={Epic}, Direction={Direction}, Entry={EntryPrice}",
                workingOrderId, epic, direction, confirmation.Level);

            // CRITICAL: Wait for position to be fully created, then get the ACTUAL dealId from Capital.com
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
                _logger.LogError("Could not find the H1 position on Capital.com for {Epic}, WorkingOrderId={WorkingOrderId}",
                    epic, workingOrderId);
                await _emailService.SendCriticalErrorNotificationAsync(
                    "H1 Position Not Found",
                    "H1 position was accepted but not found on Capital.com",
                    "H1TradingStrategy.PlaceH1LiveTradeAsync",
                    null,
                    $"Epic: {epic}, Direction: {direction}, WorkingOrderId: {workingOrderId}");
                return;
            }

            var dealId = actualPosition.DealId;

            _logger.LogInformation("Found actual H1 position - DealId={ActualDealId}, WorkingOrderId={WorkingOrderId}",
                dealId, workingOrderId);

            _logger.LogInformation("H1 LIVE RULE-BASED Trade CONFIRMED: DealId={DealId}, Entry={Entry}, Reason={Reason}",
                dealId, confirmation.Level, entryReason);

            // Save trade to trades table with all indicators (no ML fields)
            var entryLevel = confirmation.Level != 0 ? confirmation.Level : currentPrice;
            var tradeId = await SaveH1TradeToDatabaseAsync(dealId, epic, resolution, direction, entryLevel, positionSize,
                entryReason, entryEma9, entryEma21, entryEma50, entryRsi,
                entryAtr, entryBbUpper, entryBbLower, entryBbWidth,
                entryMacd, entryMacdSignal, entryAdx,
                entryVolume, entryVolumeSma, entryVolumeRatio);

            _logger.LogInformation("H1 LIVE RULE-BASED trade saved: TradeId={TradeId}, Reason={Reason}",
                tradeId, entryReason);

            // Send SMS notification for new trade entry
            await _smsService.SendTradeEntryNotificationAsync(
                "H1 Rule-Based",
                epic,
                direction,
                entryLevel,
                positionSize,
                entryReason);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error placing H1 live trade");
            await _emailService.SendCriticalErrorNotificationAsync(
                "Exception During H1 Trade Entry",
                ex.Message,
                "H1TradingStrategy.PlaceH1LiveTradeAsync",
                ex.StackTrace,
                $"Epic: {epic}, Direction: {direction}, Size: {positionSize}, Entry Price: {currentPrice}");
        }
    }

    /// <summary>
    /// Save H1 trade to database with ALL entry indicators (no ML fields)
    /// </summary>
    private async Task<long> SaveH1TradeToDatabaseAsync(string dealId, string epic, string resolution, string direction,
        decimal entryPrice, decimal size, string entryReason,
        decimal entryEma9, decimal entryEma21, decimal entryEma50, decimal entryRsi,
        decimal? entryAtr, decimal? entryBbUpper, decimal? entryBbLower, decimal? entryBbWidth,
        decimal? entryMacd, decimal? entryMacdSignal, decimal? entryAdx,
        decimal? entryVolume, decimal? entryVolumeSma, decimal? entryVolumeRatio)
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
                   @RsiValue, 1, 1.0, 'RULE_BASED_v1',
                   GETUTCDATE());
            SELECT CAST(SCOPE_IDENTITY() as bigint);";

        // Get H1 account ID from configuration
        var h1AccountId = _configuration["CapitalCom:H1AccountId"];

        var tradeId = await connection.ExecuteScalarAsync<long>(sql, new
        {
            TradingViewTradeId = $"LIVE_{dealId}",
            DealId = dealId,
            Instrument = epic,
            Timeframe = resolution,
            Direction = direction,
            EntryPrice = entryPrice,
            EntryTime = DateTime.UtcNow,
            EntryReason = entryReason,
            Size = size,
            AccountId = h1AccountId,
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

        _logger.LogInformation("H1 trade saved: TradeId={TradeId}", tradeId);
        return tradeId;
    }

    /// <summary>
    /// Check if there is an existing open trade for the given instrument and resolution
    /// CRITICAL: Prevents multiple trades on same timeframe (no hedging allowed)
    /// Returns the existing trade if found, null otherwise
    /// </summary>
    private async Task<OpenTradeRecord?> CheckExistingOpenTradeAsync(string instrument, string resolution)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            // Get H1 account ID to ensure we only check this account's positions
            var h1AccountId = _configuration["CapitalCom:H1AccountId"];

            var existingTrade = await connection.QueryFirstOrDefaultAsync<OpenTradeRecord>(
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
                new { Instrument = instrument, Resolution = resolution, AccountId = h1AccountId });

            return existingTrade;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking for existing open trade on {Instrument} {Resolution}",
                instrument, resolution);
            return null;
        }
    }

    /// <summary>
    /// Check if there is ANY existing open position on this H1 account (regardless of direction)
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

            // Get H1 account ID
            var h1AccountId = _configuration["CapitalCom:H1AccountId"];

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
                new { Instrument = instrument, AccountId = h1AccountId });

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
                        await capitalComService.SwitchAccountAsync(h1AccountId!);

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
                                new { DealId = matchingPosition.DealId, AccountId = h1AccountId });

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
                                    AccountId = h1AccountId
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
            _logger.LogError(ex, "Error checking for existing position on H1 account for {Instrument}",
                instrument);
            return null;
        }
    }
}
