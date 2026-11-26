using Dapper;
using Microsoft.Data.SqlClient;
using TradeLab.Core.DTOs;
using TradeLab.Services;

namespace TradeLab.Services;

/// <summary>
/// Service for handling manual trade signals from Tradeit
/// Simplified version - only saves to trades table (no backtest_trades)
/// User ID is always 1 for this implementation
/// </summary>
public class ManualTradingService
{
    private readonly CapitalComService _capitalComService;
    private readonly IConfiguration _configuration;
    private readonly ILogger<ManualTradingService> _logger;
    private readonly IMarketDataService _marketDataService;
    private readonly IIndicatorService _indicatorService;
    private readonly TradeEventHub _tradeEventHub;
    private readonly string _connectionString;
    private const int USER_ID = 1; // Fixed user ID for this implementation
    private const int BOT_ID = 1; // Fixed bot ID for manual trading

    public ManualTradingService(
        CapitalComService capitalComService,
        IConfiguration configuration,
        ILogger<ManualTradingService> logger,
        IMarketDataService marketDataService,
        IIndicatorService indicatorService,
        TradeEventHub tradeEventHub)
    {
        _capitalComService = capitalComService;
        _configuration = configuration;
        _logger = logger;
        _marketDataService = marketDataService;
        _indicatorService = indicatorService;
        _tradeEventHub = tradeEventHub;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    /// <summary>
    /// Process manual trade signal from TradingView (LONG, SHORT, or EXIT)
    /// </summary>
    public async Task<TradeSignalResponse> ProcessSignalAsync(TradeSignalRequest request)
    {
        try
        {
            // Clean instrument name (remove "CAPITALCOM:" prefix)
            var cleanedInstrument = CleanInstrumentName(request.Instrument);
            request.Instrument = cleanedInstrument;

            _logger.LogInformation(
                "Processing {SignalType} signal for {Instrument}, TradingView TradeId={TradeId}",
                request.SignalType, cleanedInstrument, request.TradeId);

            if (request.SignalType.ToUpper() == "EXIT")
            {
                return await ProcessExitSignalAsync(request);
            }
            else if (request.SignalType.ToUpper() == "LONG" || request.SignalType.ToUpper() == "SHORT")
            {
                return await ProcessEntrySignalAsync(request);
            }
            else
            {
                throw new InvalidOperationException($"Invalid signal type: {request.SignalType}. Must be LONG, SHORT, or EXIT.");
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error processing signal");
            return new TradeSignalResponse
            {
                Status = "error",
                Message = ex.Message
            };
        }
    }

    /// <summary>
    /// Process ENTRY signal (LONG or SHORT)
    /// </summary>
    private async Task<TradeSignalResponse> ProcessEntrySignalAsync(TradeSignalRequest request)
    {
        var direction = request.SignalType.ToUpper() == "LONG" ? "BUY" : "SELL";

        // DCA: split full size into Entry 1 portion (20%)
        var dcaEnabled = _configuration.GetValue<bool>("DCA:Enabled", false);
        var dcaSizeSplit = _configuration.GetSection("DCA:SizeSplitPct").Get<int[]>() ?? new[] { 20, 30, 50 };
        decimal fullSize = request.Size;
        decimal e1Size = request.Size;

        if (dcaEnabled)
        {
            e1Size = Math.Round(fullSize * dcaSizeSplit[0] / 100m, 2);
            if (e1Size <= 0) e1Size = fullSize; // Fallback if split too small
        }

        _logger.LogInformation(
            "Creating {Direction} position for {Instrument} with size {Size}{DcaInfo}, TradingView TradeId={TradeId}",
            direction, request.Instrument, e1Size,
            dcaEnabled ? $" (DCA {dcaSizeSplit[0]}% of {fullSize})" : "",
            request.TradeId);

        // Switch to H1 MFE ML account before creating position
        var tradingAccountId = _configuration["CapitalCom:H1AccountId"];
        if (!string.IsNullOrEmpty(tradingAccountId))
        {
            var switched = await _capitalComService.SwitchAccountAsync(tradingAccountId);
            if (!switched)
            {
                _logger.LogError("Failed to switch to trading account {AccountId}", tradingAccountId);
                throw new InvalidOperationException($"Failed to switch to trading account");
            }
            _logger.LogInformation("Switched to trading account {AccountId}", tradingAccountId);
        }

        // Create position on Capital.com with E1 size only
        var response = await _capitalComService.CreatePositionAsync(
            epic: request.Instrument,
            direction: direction,
            size: e1Size,
            profitLevel: null,  // DCA group handles TP via monitor
            stopLevel: null
        );

        _logger.LogInformation("Position creation initiated - DealReference: {DealReference}", response.DealReference);

        // Wait for deal confirmation
        await Task.Delay(2000);
        var confirmation = await _capitalComService.GetDealConfirmationAsync(response.DealReference);

        if (confirmation == null || !confirmation.DealStatus.Equals("ACCEPTED", StringComparison.OrdinalIgnoreCase))
        {
            throw new InvalidOperationException($"Failed to confirm position creation for {request.Instrument}. Status: {confirmation?.DealStatus}");
        }

        var actualEntryPrice = confirmation.Level != 0 ? confirmation.Level : request.EntryPrice;

        _logger.LogInformation(
            "Position confirmed: WorkingOrderId={WorkingOrderId}, Epic={Epic}, Direction={Direction}, Entry={EntryPrice}",
            confirmation.DealId, confirmation.Epic, confirmation.Direction, actualEntryPrice);

        // CRITICAL: Wait for position to be fully created, then get the ACTUAL dealId from Capital.com
        // The confirmation.DealId is the working order ID, not the actual position dealId
        await Task.Delay(1000);

        var allPositions = await _capitalComService.GetAllPositionsAsync();

        // First try to match by workingOrderId (most reliable)
        var actualPosition = allPositions.Positions.FirstOrDefault(p =>
            p.WorkingOrderId.Equals(confirmation.DealId, StringComparison.OrdinalIgnoreCase));

        // Fallback: match by Epic and Direction if workingOrderId doesn't match
        if (actualPosition == null)
        {
            actualPosition = allPositions.Positions.FirstOrDefault(p =>
                p.Epic.Equals(request.Instrument, StringComparison.OrdinalIgnoreCase) &&
                p.Direction.Equals(direction, StringComparison.OrdinalIgnoreCase));
        }

        if (actualPosition == null)
        {
            _logger.LogError("Could not find the opened position on Capital.com for {Instrument}, WorkingOrderId={WorkingOrderId}",
                request.Instrument, confirmation.DealId);
            throw new InvalidOperationException($"Position was accepted but not found on Capital.com for {request.Instrument}");
        }

        _logger.LogInformation(
            "Found actual position - DealId={ActualDealId}, WorkingOrderId={WorkingOrderId}",
            actualPosition.DealId, actualPosition.WorkingOrderId);

        // Calculate all entry indicators before saving the trade
        var indicators = await CalculateEntryIndicatorsAsync(request.Instrument, request.Timeframe ?? "60");

        // Save to trades table with the ACTUAL position dealId and all calculated indicators
        var dbTradeId = await SaveTradeToDatabase(
            dealId: actualPosition.DealId,  // Use actual position dealId
            dealReference: response.DealReference,  // Save deal reference too
            epic: request.Instrument,
            direction: direction,
            entryPrice: actualEntryPrice,
            size: e1Size,
            timeframe: request.Timeframe ?? "",
            tvTradeId: request.TradeId,  // TradingView's trade_id
            entryReason: request.EntryReason ?? "manual",  // Entry reason
            accountId: tradingAccountId ?? "",  // H1 MFE ML unified account
            entryEma9: indicators.ema9,
            entryEma21: indicators.ema21,
            entryEma50: indicators.ema50,
            entryRsi: indicators.rsi,
            entryAtr: indicators.atr,
            entryBbUpper: indicators.bbUpper,
            entryBbMiddle: indicators.bbMiddle,
            entryBbLower: indicators.bbLower,
            entryBbWidth: indicators.bbWidth,
            entryMacd: indicators.macd,
            entryMacdSignal: indicators.macdSignal,
            entryMacdHistogram: indicators.macdHistogram,
            entryAdx: indicators.adx,
            entryVolume: indicators.volume,
            entryVolumeSma: indicators.volumeSma,
            entryVolumeRatio: indicators.volumeRatio
        );

        _logger.LogInformation(
            "Manual {SignalType} trade saved: DB TradeId={DbTradeId}, TradingView TradeId={TvTradeId}, Capital DealId={DealId}, DealRef={DealRef}",
            request.SignalType, dbTradeId, request.TradeId, actualPosition.DealId, response.DealReference);

        // DCA: create group and link trade so PositionMonitor manages E2/E3, TP, stops
        if (dcaEnabled && dbTradeId > 0)
        {
            await CreateDcaGroupAsync(
                tradeId: dbTradeId,
                instrument: request.Instrument,
                direction: direction,
                accountId: tradingAccountId ?? "",
                entryPrice: actualEntryPrice,
                entrySize: e1Size,
                sizePct: dcaSizeSplit[0]);
        }

        return new TradeSignalResponse
        {
            Status = "success",
            Message = $"{request.SignalType} position opened successfully",
            TradeId = dbTradeId,
            DealId = actualPosition.DealId,
            Instrument = request.Instrument,
            SignalType = request.SignalType,
            EntryPrice = actualEntryPrice
        };
    }

    /// <summary>
    /// Create DCA group for Entry 1 — computes ATR, creates group row, links trade.
    /// PositionMonitor will then manage E2/E3 entries, FixedTP, hard stop, profit decay, etc.
    /// </summary>
    private async Task CreateDcaGroupAsync(long tradeId, string instrument, string direction, string accountId,
        decimal entryPrice, decimal entrySize, int sizePct)
    {
        try
        {
            var atr = await ComputeCurrentAtrAsync(instrument);
            if (atr <= 0)
            {
                _logger.LogWarning("[Manual] DCA: ATR=0, skipping DCA group creation (trade placed with E1 size {Size})", entrySize);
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
                    Instrument = instrument,
                    Direction = direction,
                    AccountId = accountId,
                    MaxEntries = maxEntries,
                    EntryPrice = entryPrice,
                    Size = entrySize,
                    TradeId = tradeId,
                    Atr = atr,
                    HardStopPrice = hardStopPrice
                });

            await connection.ExecuteAsync(@"
                UPDATE trades SET dca_group_id = @GroupId, dca_entry_number = 1,
                    dca_size_pct = @SizePct, entry_build_phase = 'BUILDING'
                WHERE trade_id = @TradeId",
                new { GroupId = dcaGroupId, SizePct = (decimal)sizePct, TradeId = tradeId });

            _logger.LogInformation("[Manual] DCA Group #{GroupId} created: {Dir} {Instrument} | ATR={Atr:F4} | HardStop={Stop:F4} | Entry 1 size={Size}",
                dcaGroupId, direction, instrument, atr, hardStopPrice, entrySize);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[Manual] Error creating DCA group for trade {TradeId}", tradeId);
        }
    }

    /// <summary>
    /// Compute current 14-period ATR from hourly candles for the given instrument
    /// </summary>
    private async Task<decimal> ComputeCurrentAtrAsync(string instrument)
    {
        try
        {
            var fromDate = DateTime.UtcNow.AddDays(-30);
            var toDate = DateTime.UtcNow;
            var candles = await _marketDataService.GetHistoricalCandlesAsync(instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 20)
            {
                _logger.LogWarning("[Manual] Not enough candles for ATR ({Count})", candles.Count);
                return 0m;
            }

            var atrValues = _indicatorService.CalculateATR(candles, 14);
            var latestTs = candles.Last().Timestamp;
            return atrValues.ContainsKey(latestTs) ? atrValues[latestTs] : 0m;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[Manual] Error computing ATR for {Instrument}", instrument);
            return 0m;
        }
    }

    /// <summary>
    /// Process EXIT signal - look up by TradingView trade_id and verify with Capital.com
    /// </summary>
    private async Task<TradeSignalResponse> ProcessExitSignalAsync(TradeSignalRequest request)
    {
        _logger.LogInformation(
            "Processing EXIT for {Instrument}, TradingView TradeId={TradeId}",
            request.Instrument, request.TradeId);

        // Get trade record from database by TradingView's trade_id
        var tradeRecord = await GetTradeByTvTradeIdAsync(request.TradeId);
        if (tradeRecord == null)
        {
            throw new InvalidOperationException($"No trade record found for TradingView TradeId: {request.TradeId}");
        }

        var (dbTradeId, epic, direction, entryPrice, size, dealId) = tradeRecord.Value;

        _logger.LogInformation(
            "Found trade record: DB TradeId={DbTradeId}, DealId={DealId}, Epic={Epic}",
            dbTradeId, dealId, epic);

        // Switch to H1 MFE ML account before getting positions and closing
        var tradingAccountId = _configuration["CapitalCom:H1AccountId"];
        if (!string.IsNullOrEmpty(tradingAccountId))
        {
            var switched = await _capitalComService.SwitchAccountAsync(tradingAccountId);
            if (!switched)
            {
                _logger.LogError("Failed to switch to trading account {AccountId} for EXIT", tradingAccountId);
                throw new InvalidOperationException($"Failed to switch to trading account for closing position");
            }
            _logger.LogInformation("Switched to trading account {AccountId} for EXIT", tradingAccountId);
        }

        // Get all open positions from Capital.com to verify the position still exists
        var allPositions = await _capitalComService.GetAllPositionsAsync();
        var position = allPositions.Positions.FirstOrDefault(p =>
            p.DealId.Equals(dealId, StringComparison.OrdinalIgnoreCase));

        if (position == null)
        {
            _logger.LogWarning(
                "Position not found on Capital.com with DealId={DealId}. Possibly already closed or stopped out.",
                dealId);

            // Close in database with sync issue flag
            await UpdateTradeExitAsync(
                tradeId: dbTradeId,
                exitPrice: request.ExitPrice > 0 ? request.ExitPrice : entryPrice,
                exitTime: DateTime.UtcNow,
                profitLoss: 0,
                exitReason: "SYNC_ISSUE - Position not found on Capital.com"
            );

            return new TradeSignalResponse
            {
                Status = "warning",
                Message = "Position already closed on Capital.com (likely stopped out or manually closed)",
                TradeId = dbTradeId,
                DealId = dealId,
                Instrument = epic,
                SignalType = "EXIT"
            };
        }

        // Get current P/L from Capital.com BEFORE closing (includes point value, fees, commissions)
        decimal profitLoss = position.Upl ?? 0;

        _logger.LogInformation(
            "Position P/L from Capital.com: DealId={DealId}, P/L={ProfitLoss}",
            dealId, profitLoss);

        // Close the position on Capital.com
        _logger.LogInformation("Closing position: DealId={DealId}", dealId);
        var closeResponse = await _capitalComService.ClosePositionAsync(dealId);

        await Task.Delay(2000);
        var closeConfirmation = await _capitalComService.GetDealConfirmationAsync(closeResponse.DealReference);

        if (closeConfirmation == null)
        {
            throw new InvalidOperationException($"Failed to confirm position closure for DealId {dealId}");
        }

        var exitPrice = closeConfirmation.Level != 0 ? closeConfirmation.Level : request.ExitPrice;

        _logger.LogInformation(
            "Position closed: DealId={DealId}, ExitPrice={ExitPrice}, P/L={ProfitLoss}",
            dealId, exitPrice, profitLoss);

        // Update trade in database
        await UpdateTradeExitAsync(
            tradeId: dbTradeId,
            exitPrice: exitPrice,
            exitTime: DateTime.UtcNow,
            profitLoss: profitLoss,
            exitReason: request.ExitReason ?? "signal"
        );

        _logger.LogInformation(
            "Manual EXIT trade updated: DB TradeId={DbTradeId}, TradingView TradeId={TvTradeId}, P/L={ProfitLoss}",
            dbTradeId, request.TradeId, profitLoss);

        // Broadcast trade-closed event to connected SSE clients
        await _tradeEventHub.BroadcastTradeClosedAsync(dbTradeId, epic, profitLoss);

        return new TradeSignalResponse
        {
            Status = "success",
            Message = $"Position closed successfully. P/L: {profitLoss:F2}",
            TradeId = dbTradeId,
            DealId = dealId,
            Instrument = epic,
            SignalType = "EXIT",
            ExitPrice = exitPrice
        };
    }

    /// <summary>
    /// Calculate all indicators at the current moment for manual trade entry
    /// </summary>
    private async Task<(decimal? ema9, decimal? ema21, decimal? ema50, decimal? rsi, decimal? atr,
        decimal? bbUpper, decimal? bbMiddle, decimal? bbLower, decimal? bbWidth,
        decimal? macd, decimal? macdSignal, decimal? macdHistogram, decimal? adx,
        decimal? volume, decimal? volumeSma, decimal? volumeRatio)> CalculateEntryIndicatorsAsync(
        string epic, string timeframe)
    {
        try
        {
            // Fetch historical data (need enough candles for indicator calculation)
            var resolution = timeframe switch
            {
                "15" => "MINUTE_15",
                "60" => "HOUR",
                _ => "HOUR"
            };

            var toDate = DateTime.UtcNow;
            var fromDate = toDate.AddDays(-30); // Get 30 days of data to ensure enough for all indicators

            _logger.LogInformation("Fetching historical data for {Epic} to calculate entry indicators", epic);

            var candles = await _marketDataService.GetHistoricalCandlesAsync(
                epic: epic,
                resolution: resolution,
                from: fromDate,
                to: toDate
            );

            if (candles == null || candles.Count < 50)
            {
                _logger.LogWarning("Insufficient historical data for indicator calculation: {Count} candles", candles?.Count ?? 0);
                return (null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null);
            }

            _logger.LogInformation("Calculating indicators from {Count} candles", candles.Count);

            // Calculate EMAs
            var ema9Dict = _indicatorService.CalculateEMA(candles, 9);
            var ema21Dict = _indicatorService.CalculateEMA(candles, 21);
            var ema50Dict = _indicatorService.CalculateEMA(candles, 50);

            // Calculate RSI
            var rsiDict = _indicatorService.CalculateRSI(candles, 14);

            // Calculate ATR
            var atrDict = _indicatorService.CalculateATR(candles, 14);

            // Calculate Bollinger Bands
            var bbDict = _indicatorService.CalculateBollingerBands(candles, 20, 2.0m);

            // Calculate MACD
            var macdDict = _indicatorService.CalculateMACD(candles, 12, 26, 9);

            // Calculate ADX
            var adxDict = _indicatorService.CalculateADX(candles, 14);

            // Calculate Volume SMA
            var volumeSmaDict = _indicatorService.CalculateVolumeSMA(candles, 20);

            // Get the latest values (most recent candle)
            var latestCandle = candles.OrderByDescending(c => c.Timestamp).First();
            var latestTimestamp = latestCandle.Timestamp;

            var ema9 = ema9Dict.ContainsKey(latestTimestamp) ? ema9Dict[latestTimestamp] : (decimal?)null;
            var ema21 = ema21Dict.ContainsKey(latestTimestamp) ? ema21Dict[latestTimestamp] : (decimal?)null;
            var ema50 = ema50Dict.ContainsKey(latestTimestamp) ? ema50Dict[latestTimestamp] : (decimal?)null;
            var rsi = rsiDict.ContainsKey(latestTimestamp) ? rsiDict[latestTimestamp] : (decimal?)null;
            var atr = atrDict.ContainsKey(latestTimestamp) ? atrDict[latestTimestamp] : (decimal?)null;

            decimal? bbUpper = null, bbMiddle = null, bbLower = null, bbWidth = null;
            if (bbDict.ContainsKey(latestTimestamp))
            {
                var bb = bbDict[latestTimestamp];
                bbUpper = bb.Upper;
                bbMiddle = bb.Middle;
                bbLower = bb.Lower;
                bbWidth = bb.Width;
            }

            decimal? macd = null, macdSignal = null, macdHistogram = null;
            if (macdDict.ContainsKey(latestTimestamp))
            {
                var macdResult = macdDict[latestTimestamp];
                macd = macdResult.MACD;
                macdSignal = macdResult.Signal;
                macdHistogram = macdResult.Histogram;
            }

            var adx = adxDict.ContainsKey(latestTimestamp) ? adxDict[latestTimestamp] : (decimal?)null;

            var volume = latestCandle.Volume;
            var volumeSma = volumeSmaDict.ContainsKey(latestTimestamp) ? volumeSmaDict[latestTimestamp] : (decimal?)null;
            var volumeRatio = volumeSma.HasValue && volumeSma.Value > 0 ? volume / volumeSma.Value : (decimal?)null;

            _logger.LogInformation("Indicators calculated successfully - EMA9: {Ema9}, EMA21: {Ema21}, RSI: {Rsi}, ATR: {Atr}",
                ema9, ema21, rsi, atr);

            return (ema9, ema21, ema50, rsi, atr, bbUpper, bbMiddle, bbLower, bbWidth,
                macd, macdSignal, macdHistogram, adx, volume, volumeSma, volumeRatio);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error calculating entry indicators for {Epic}", epic);
            return (null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null);
        }
    }

    /// <summary>
    /// Save new trade to database with TradingView's trade_id and all calculated indicators
    /// </summary>
    private async Task<long> SaveTradeToDatabase(
        string dealId,
        string dealReference,
        string epic,
        string direction,
        decimal entryPrice,
        decimal size,
        string timeframe,
        string tvTradeId,
        string entryReason,
        string accountId,
        decimal? entryEma9,
        decimal? entryEma21,
        decimal? entryEma50,
        decimal? entryRsi,
        decimal? entryAtr,
        decimal? entryBbUpper,
        decimal? entryBbMiddle,
        decimal? entryBbLower,
        decimal? entryBbWidth,
        decimal? entryMacd,
        decimal? entryMacdSignal,
        decimal? entryMacdHistogram,
        decimal? entryAdx,
        decimal? entryVolume,
        decimal? entryVolumeSma,
        decimal? entryVolumeRatio)
    {
        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);

        var sql = @"
            INSERT INTO trades (
                user_id, bot_id, capital_deal_id, capital_deal_reference, instrument, direction, entry_price, size,
                status, timeframe, tradingview_trade_id, entry_reason, account_id,
                entry_ema9, entry_ema21, entry_ema50, entry_rsi,
                entry_atr, entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
                entry_macd, entry_macd_signal, entry_macd_histogram, entry_adx,
                entry_volume, entry_volume_sma, entry_volume_ratio,
                entry_time, created_at, updated_at
            )
            VALUES (
                @UserId, @BotId, @DealId, @DealReference, @Instrument, @Direction, @EntryPrice, @Size,
                'OPEN', @Timeframe, @TvTradeId, @EntryReason, @AccountId,
                @EntryEma9, @EntryEma21, @EntryEma50, @EntryRsi,
                @EntryAtr, @EntryBbUpper, @EntryBbMiddle, @EntryBbLower, @EntryBbWidth,
                @EntryMacd, @EntryMacdSignal, @EntryMacdHistogram, @EntryAdx,
                @EntryVolume, @EntryVolumeSma, @EntryVolumeRatio,
                @EntryTime, @CreatedAt, @UpdatedAt
            );
            SELECT CAST(SCOPE_IDENTITY() as bigint);";

        var tradeId = await connection.ExecuteScalarAsync<long>(sql, new
        {
            UserId = USER_ID,
            BotId = BOT_ID,
            DealId = dealId,
            DealReference = dealReference,
            Instrument = epic,
            Direction = direction,
            EntryPrice = entryPrice,
            Size = size,
            Timeframe = timeframe,
            TvTradeId = tvTradeId,
            EntryReason = entryReason,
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
            EntryTime = DateTime.UtcNow,
            CreatedAt = DateTime.UtcNow,
            UpdatedAt = DateTime.UtcNow
        });

        return tradeId;
    }

    /// <summary>
    /// Get trade details by TradingView's trade_id
    /// </summary>
    private async Task<(long trade_id, string epic, string direction, decimal entry_price, decimal size, string deal_id)?>
        GetTradeByTvTradeIdAsync(string tvTradeId)
    {
        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);

        var sql = @"
            SELECT trade_id, instrument, direction, entry_price, size, capital_deal_id
            FROM trades
            WHERE tradingview_trade_id = @TvTradeId AND status = 'OPEN' AND user_id = @UserId";

        var result = await connection.QueryFirstOrDefaultAsync<dynamic>(sql, new
        {
            TvTradeId = tvTradeId,
            UserId = USER_ID
        });

        if (result == null)
            return null;

        return ((long)result.trade_id, (string)result.instrument, (string)result.direction,
                (decimal)result.entry_price, (decimal)result.size, (string)result.capital_deal_id);
    }

    /// <summary>
    /// Update trade with exit information
    /// </summary>
    private async Task UpdateTradeExitAsync(
        long tradeId,
        decimal exitPrice,
        DateTime exitTime,
        decimal profitLoss,
        string exitReason)
    {
        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);

        var sql = @"
            UPDATE trades
            SET exit_price = @ExitPrice,
                exit_time = @ExitTime,
                profit_loss = @ProfitLoss,
                exit_reason = @ExitReason,
                status = 'CLOSED',
                updated_at = @UpdatedAt
            WHERE trade_id = @TradeId";

        await connection.ExecuteAsync(sql, new
        {
            TradeId = tradeId,
            ExitPrice = exitPrice,
            ExitTime = exitTime,
            ProfitLoss = profitLoss,
            ExitReason = exitReason,
            UpdatedAt = DateTime.UtcNow
        });
    }

    /// <summary>
    /// Get trades for a specific instrument and resolution, or all trades if not specified
    /// </summary>
    public async Task<List<object>> GetTradesAsync(string? epic = null, string? resolution = null)
    {
        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);

        var sql = @"
            SELECT
                trade_id,
                tradingview_trade_id,
                instrument,
                direction,
                entry_price,
                entry_time,
                exit_price,
                exit_time,
                profit_loss,
                size,
                status,
                timeframe,
                entry_reason,
                exit_reason,
                ml_approved,
                account_id
            FROM trades
            WHERE user_id = @UserId";

        var parameters = new { UserId = USER_ID, Epic = epic, Resolution = resolution };

        if (!string.IsNullOrWhiteSpace(epic))
        {
            sql += " AND instrument = @Epic";
        }

        if (!string.IsNullOrWhiteSpace(resolution))
        {
            sql += " AND timeframe = @Resolution";
        }

        sql += " ORDER BY entry_time DESC";

        var trades = await connection.QueryAsync<dynamic>(sql, parameters);
        return trades.Select(t => (object)t).ToList();
    }

    /// <summary>
    /// Remove "CAPITALCOM:" prefix from instrument name
    /// </summary>
    private string CleanInstrumentName(string instrument)
    {
        if (string.IsNullOrWhiteSpace(instrument))
            return instrument;

        return instrument.Replace("CAPITALCOM:", "", StringComparison.OrdinalIgnoreCase).Trim();
    }
}
