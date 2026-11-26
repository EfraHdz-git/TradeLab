using Microsoft.Data.SqlClient;
using Dapper;
using TradeLab.Services.LiveStrategies;

namespace TradeLab.Services;

/// <summary>
/// Position Monitor Service - Runs every 30 seconds when market is open
/// Responsibilities:
/// 1. Orphan trade detection and closure
/// 2. Dynamic stop-loss management
/// 3. Hourly reversal exit decision (at hour boundary only)
/// </summary>
public class PositionMonitorService : BackgroundService
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<PositionMonitorService> _logger;
    private readonly IConfiguration _configuration;
    private readonly TradeEventHub _tradeEventHub;
    private readonly CurrencyConversionService _currencyService;
    private readonly MarketHoursService _marketHoursService;
    private readonly PositionMonitorHub _monitorHub;
    private readonly string _connectionString;

    // Track dynamic stop loss tier per trade (in-memory)
    private readonly Dictionary<long, int> _dynamicStopTiers = new();

    // Track max profit per trade for dynamic incremental stop (in-memory)
    private readonly Dictionary<long, decimal> _maxProfitPerTrade = new();

    // Track last stop level per trade - stops should NEVER give back protected profit
    private readonly Dictionary<long, decimal> _lastStopLevel = new();

    // DCA group tracking: protected profit amount and last protected amount (for change detection)
    private readonly Dictionary<long, decimal> _dcaProtectedProfit = new();
    private readonly Dictionary<long, decimal> _dcaLastProtectedAmount = new();

    // Track DCA groups where E1 has been seen in profit at least once (for profit protection rule)
    private readonly HashSet<long> _dcaE1SeenGreen = new();

    // Emergency stop-loss percentage - loaded from config (default 0.75%)
    private decimal _emergencyStopR = 0.50m;

    // Track last hourly candle analyzed for reversal exit (per trade)
    private readonly Dictionary<long, DateTime> _lastReversalCheckHour = new();

    private static bool _wasMarketOpen = false;

    public PositionMonitorService(
        IServiceProvider serviceProvider,
        ILogger<PositionMonitorService> logger,
        IConfiguration configuration,
        TradeEventHub tradeEventHub,
        CurrencyConversionService currencyService,
        MarketHoursService marketHoursService,
        PositionMonitorHub monitorHub)
    {
        _serviceProvider = serviceProvider;
        _logger = logger;
        _configuration = configuration;
        _tradeEventHub = tradeEventHub;
        _currencyService = currencyService;
        _marketHoursService = marketHoursService;
        _monitorHub = monitorHub;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var config = _configuration.GetSection("PositionMonitor");
        var enabled = config.GetValue<bool>("Enabled", true);

        if (!enabled)
        {
            _logger.LogInformation("=== PositionMonitor is DISABLED ===");
            return;
        }

        var intervalSeconds = config.GetValue<int>("IntervalSeconds", 30);

        // Load R-based emergency stop from DynamicStopLoss config (default 0.50R)
        _emergencyStopR = _configuration.GetValue<decimal>("PositionMonitor:DynamicStopLoss:EmergencyStopR", 0.50m);

        _logger.LogInformation("=== Position Monitor Service Starting ===");
        _logger.LogInformation("  Interval: {Seconds} seconds | Emergency SL: {EmergencyR:F2}R", intervalSeconds, _emergencyStopR);
        _logger.LogInformation("  Features: Orphan detection, Dynamic stops, Hourly reversal");

        // Wait 15 seconds for other services to initialize
        await Task.Delay(TimeSpan.FromSeconds(15), stoppingToken);

        // Wait until next :00 or :30 second boundary
        await WaitUntilNextIntervalAsync(intervalSeconds, stoppingToken);

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                // Check market hours FIRST
                bool isMarketOpen = _marketHoursService.IsMarketOpen();

                if (!isMarketOpen)
                {
                    _wasMarketOpen = false;
                    _logger.LogDebug("Market CLOSED, skipping monitoring");
                    await Task.Delay(TimeSpan.FromMinutes(1), stoppingToken);
                    continue;
                }

                // NEW TRADING DAY DETECTION: Market just opened (transition from closed to open)
                if (!_wasMarketOpen && isMarketOpen)
                {
                    _wasMarketOpen = true;
                    _logger.LogInformation("🌅 NEW TRADING DAY: Market opened");
                }

                await MonitorPositionsAsync();
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error in PositionMonitorService");
            }

            await WaitUntilNextIntervalAsync(intervalSeconds, stoppingToken);
        }

        _logger.LogInformation("=== PositionMonitorService Stopped ===");
    }

    /// <summary>
    /// Wait until the next interval boundary (e.g., :00 or :30 seconds)
    /// </summary>
    private async Task WaitUntilNextIntervalAsync(int intervalSeconds, CancellationToken stoppingToken)
    {
        var now = DateTime.UtcNow;
        int currentSecond = now.Second;

        // Calculate seconds until next boundary (:00 or :30)
        int secondsUntilNext = intervalSeconds - (currentSecond % intervalSeconds);

        if (secondsUntilNext == 0)
        {
            // We're exactly on a boundary, wait for the full interval
            secondsUntilNext = intervalSeconds;
        }

        await Task.Delay(TimeSpan.FromSeconds(secondsUntilNext), stoppingToken);
    }

    private async Task MonitorPositionsAsync()
    {
        // STEP 1: Get open trades from database FIRST
        var openTrades = await GetOpenTradesAsync();

        if (openTrades.Count == 0)
        {
            _logger.LogDebug("No open positions to monitor");
            // Broadcast empty snapshot so clients know there are no positions
            try
            {
                await _monitorHub.BroadcastSnapshotAsync(new MonitorSnapshot
                {
                    Timestamp = DateTime.UtcNow,
                    TotalPositions = 0,
                    TotalPL = 0,
                    Positions = new List<MonitorPosition>(),
                    BlockedSignals = _monitorHub.GetTodaysBlockedSignals()
                });
            }
            catch { /* ignore broadcast errors */ }
            return;
        }

        // STEP 2: Now authenticate (only if we have trades)
        using var scope = _serviceProvider.CreateScope();
        var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

        var apiKey = _configuration["CapitalCom:ApiKey"];
        var identifier = _configuration["CapitalCom:Identifier"];
        var password = _configuration["CapitalCom:Password"];

        if (string.IsNullOrEmpty(apiKey))
        {
            _logger.LogError("Capital.com credentials not configured");
            return;
        }

        var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
        if (!authenticated)
        {
            _logger.LogError("Failed to authenticate with Capital.com");
            return;
        }

        // ═══════════════════════════════════════════════════════════
        // DCA: Load active DCA groups and separate DCA vs non-DCA trades
        // ═══════════════════════════════════════════════════════════
        var dcaGroups = new List<DcaGroup>();
        var dcaEnabled = _configuration.GetValue<bool>("DCA:Enabled", false);
        if (dcaEnabled)
        {
            using var dcaConn = new SqlConnection(_connectionString);
            dcaGroups = (await dcaConn.QueryAsync<DcaGroup>(@"
                SELECT group_id AS GroupId, instrument AS Instrument, direction AS Direction, account_id AS AccountId,
                       group_status AS GroupStatus, max_entries AS MaxEntries, entries_filled AS EntriesFilled,
                       entry1_trade_id AS Entry1TradeId, entry2_trade_id AS Entry2TradeId, entry3_trade_id AS Entry3TradeId,
                       entry2_triggered AS Entry2Triggered, entry3_triggered AS Entry3Triggered,
                       entry1_price AS Entry1Price, entry2_price AS Entry2Price, entry3_price AS Entry3Price,
                       entry1_size AS Entry1Size, entry2_size AS Entry2Size, entry3_size AS Entry3Size,
                       entry2_filled_at AS Entry2FilledAt, entry3_filled_at AS Entry3FilledAt,
                       avg_entry_price AS AvgEntryPrice, total_size AS TotalSize, initial_atr AS InitialAtr,
                       hard_stop_price AS HardStopPrice, created_at AS CreatedAt
                FROM dca_groups WHERE group_status IN ('BUILDING', 'ACTIVE')")).ToList();
        }

        // Identify which trades belong to DCA groups
        var dcaTradeIds = new HashSet<long>();
        foreach (var group in dcaGroups)
        {
            if (group.Entry1TradeId.HasValue) dcaTradeIds.Add(group.Entry1TradeId.Value);
            if (group.Entry2TradeId.HasValue) dcaTradeIds.Add(group.Entry2TradeId.Value);
            if (group.Entry3TradeId.HasValue) dcaTradeIds.Add(group.Entry3TradeId.Value);
        }

        var nonDcaTrades = openTrades.Where(t => !dcaTradeIds.Contains(t.TradeId)).ToList();
        var dcaTrades = openTrades.Where(t => dcaTradeIds.Contains(t.TradeId)).ToList();

        // Clean up tracking for closed trades and inactive DCA groups
        var openTradeIds = openTrades.Select(t => t.TradeId).ToHashSet();
        var activeDcaGroupIds = dcaGroups.Select(g => (long)-g.GroupId).ToHashSet();
        var trackingIdsToRemove = _dynamicStopTiers.Keys
            .Where(id => id >= 0 ? !openTradeIds.Contains(id) : !activeDcaGroupIds.Contains(id))
            .ToList();
        foreach (var id in trackingIdsToRemove)
        {
            _dynamicStopTiers.Remove(id);
            _maxProfitPerTrade.Remove(id);
            _lastStopLevel.Remove(id);
            _lastReversalCheckHour.Remove(id);
            _dcaProtectedProfit.Remove(id);
            _dcaLastProtectedAmount.Remove(id);
        }

        // Group trades by account to minimize account switching
        var tradesByAccount = nonDcaTrades.GroupBy(t => t.AccountId ?? "").ToList();

        // Build summary
        var now = DateTime.UtcNow;
        var totalPL = 0m;
        var actionsTaken = new List<string>();
        int positionsExited = 0;
        var monitorPositions = new List<MonitorPosition>();

        // ═══════════════════════════════════════════════════════════
        // Process DCA groups FIRST (they handle their own trades)
        // ═══════════════════════════════════════════════════════════
        foreach (var group in dcaGroups)
        {
            var groupTrades = dcaTrades.Where(t => t.DcaGroupId == group.GroupId).ToList();
            if (groupTrades.Count == 0) continue;

            try
            {
                // Switch to the group's account
                if (!string.IsNullOrEmpty(group.AccountId))
                {
                    var switched = await capitalComService.SwitchAccountAsync(group.AccountId);
                    if (!switched)
                    {
                        _logger.LogError("[DCA] Failed to switch to account {AccountId} for group #{GroupId}",
                            group.AccountId, group.GroupId);
                        continue;
                    }
                }

                var (groupPL, groupExited, dcaPositions) = await ProcessDcaGroupAsync(group, groupTrades, capitalComService);
                totalPL += groupPL;
                monitorPositions.AddRange(dcaPositions);
                if (groupExited)
                {
                    positionsExited += groupTrades.Count;
                    actionsTaken.Add($"DCA#{group.GroupId}:{group.GroupStatus}_CLOSED");
                }
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "[DCA] Error processing group #{GroupId}", group.GroupId);
            }
        }

        // ═══════════════════════════════════════════════════════════
        // Process non-DCA trades (existing logic unchanged)
        // ═══════════════════════════════════════════════════════════
        foreach (var accountGroup in tradesByAccount)
        {
            var accountId = accountGroup.Key;
            var accountTrades = accountGroup.ToList();

            // Switch to the account for this group of trades
            if (!string.IsNullOrEmpty(accountId))
            {
                var switched = await capitalComService.SwitchAccountAsync(accountId);
                if (!switched)
                {
                    _logger.LogError("Failed to switch to account {AccountId}, skipping {Count} trades",
                        accountId, accountTrades.Count);
                    continue;
                }
            }

            foreach (var trade in accountTrades)
            {
                // Get position by dealId directly using single-position endpoint
                var position = await capitalComService.GetPositionByDealIdAsync(trade.CapitalDealId);

                if (position == null)
                {
                    // ORPHAN TRADE - Position closed externally
                    _logger.LogWarning("ORPHAN: Trade {TradeId} (DealId: {DealId}) not found on Capital.com account {AccountId}",
                        trade.TradeId, trade.CapitalDealId, accountId);
                    await HandleOrphanTradeAsync(trade, capitalComService);
                    continue;
                }

            // Use Capital.com's calculated P/L (already in MXN)
            decimal currentPL = position.Upl ?? 0m;
            decimal currentPrice = trade.Direction == "BUY" ? position.Market.Bid : position.Market.Offer;

            totalPL += currentPL;

            // ── Collect monitor data for this position ──
            {
                var rPerUnit = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:RPerUnit", 1.5m);
                decimal rValue = trade.Size * rPerUnit;
                decimal currentR = rValue > 0 ? currentPL / rValue : 0;
                int tier = _dynamicStopTiers.TryGetValue(trade.TradeId, out var t) ? t : 0;
                decimal maxProfit = _maxProfitPerTrade.TryGetValue(trade.TradeId, out var mp) ? mp : 0;
                decimal stopLevel = _lastStopLevel.TryGetValue(trade.TradeId, out var sl) ? sl : 0;

                // Calculate protected profit from stop level
                decimal protectedProfit = 0;
                if (stopLevel > 0)
                {
                    var pointValue = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:PointValue", 18.5m);
                    protectedProfit = trade.Direction == "BUY"
                        ? (stopLevel - trade.EntryPrice) * trade.Size * pointValue
                        : (trade.EntryPrice - stopLevel) * trade.Size * pointValue;
                }

                // Resolve model display name
                string model = ResolveModelDisplayName(trade);

                // Duration
                var duration = (now - trade.EntryTime).TotalMinutes;
                string durationStr = duration < 60
                    ? $"{(int)duration}m"
                    : duration < 1440
                        ? $"{(int)(duration / 60)}h {(int)(duration % 60)}m"
                        : $"{(int)(duration / 1440)}d {(int)((duration % 1440) / 60)}h";

                var instSect = $"PositionMonitor:InstrumentConfig:{trade.Instrument}";
                var instTier1R = _configuration.GetValue<decimal?>($"{instSect}:Tier1ThresholdR")
                    ?? _configuration.GetValue<decimal>("PositionMonitor:DynamicStopLoss:Tier1:ThresholdR", 0.23m);

                monitorPositions.Add(new MonitorPosition
                {
                    TradeId = trade.TradeId,
                    Instrument = trade.Instrument,
                    Direction = trade.Direction,
                    Model = model,
                    EntryPrice = trade.EntryPrice,
                    CurrentPrice = currentPrice,
                    CurrentPL = currentPL,
                    RValue = rValue,
                    CurrentR = currentR,
                    Tier = tier,
                    MaxProfit = maxProfit,
                    ProtectedProfit = protectedProfit,
                    StopLevel = stopLevel,
                    Size = trade.Size,
                    Duration = durationStr,
                    EntryTime = trade.EntryTime,
                    Tier1ThresholdR = instTier1R,
                    ExitMode = _configuration.GetValue<string>($"{instSect}:ExitMode") ?? "DynamicStop",
                    TakeProfitR = _configuration.GetValue<decimal?>($"{instSect}:TakeProfitR"),
                });
            }

            // PRIORITY 1: Emergency Stop-Loss (0.75% of entry price) - ALWAYS CHECK FIRST
            if (await CheckEmergencyStopLossAsync(trade, position, currentPL, currentPrice, capitalComService))
            {
                positionsExited++;
                actionsTaken.Add($"#{trade.TradeId}:EMERGENCY_SL");
                continue; // Position closed, skip other checks
            }

            // PRIORITY 1.5: EARLY EXIT — DISABLED
            // Early exit for non-performing trades has been removed for all accounts.

            // PRIORITY 1.6: M15 REVERSAL EXIT (runs every 30s, only for MINUTE_15 profitable trades)
            var m15ReversalEnabled = _configuration.GetValue<bool>("PositionMonitor:M15ReversalEnabled", true);
            if (m15ReversalEnabled && trade.Timeframe == "MINUTE_15")
            {
                if (await CheckM15ReversalAsync(trade, position, currentPL, currentPrice, capitalComService))
                {
                    positionsExited++;
                    actionsTaken.Add($"#{trade.TradeId}:M15_REVERSAL");
                    continue; // Position closed, skip other checks
                }
            }

            // PROFIT TRACKING: Show distance to Tier 1 dynamic stop-loss (0.23R)
            if (currentPL > 0)
            {
                LogProfitProgressToTier1(trade, currentPL, currentPrice);
            }

            // PRIORITY 2: Hourly Reversal Check (only for HOUR_MFE_ML trades at hour boundary)
            var reversalEnabled = _configuration.GetValue<bool>("PositionMonitor:MLReversalEnabled", true);
            if (reversalEnabled && trade.Timeframe == "HOUR_MFE_ML")
            {
                if (await CheckHourlyReversalAsync(trade, position, capitalComService))
                {
                    positionsExited++;
                    actionsTaken.Add($"#{trade.TradeId}:HOURLY_REVERSAL");
                    continue;
                }
            }

            // PRIORITY 3: Dynamic Stop-Loss (profit protection)
            await CheckProfitProtectionAsync(trade, position, currentPL, currentPrice, capitalComService);
            }
        }

        // Log cycle summary
        var positionSummary = openTrades.Count == 1
            ? $"#{openTrades[0].TradeId}:${totalPL:F2}"
            : $"{openTrades.Count} pos, Total:${totalPL:F2}";
        var actionsLog = actionsTaken.Count > 0 ? $" | Actions: {string.Join(", ", actionsTaken)}" : "";
        _logger.LogInformation("[MONITOR] {Time:HH:mm} | {Summary}{Actions}", now, positionSummary, actionsLog);

        // Broadcast monitor snapshot to SSE clients
        try
        {
            var snapshot = new MonitorSnapshot
            {
                Timestamp = now,
                TotalPositions = monitorPositions.Count,
                TotalPL = totalPL,
                Positions = monitorPositions,
                BlockedSignals = _monitorHub.GetTodaysBlockedSignals()
            };
            await _monitorHub.BroadcastSnapshotAsync(snapshot);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error broadcasting monitor snapshot");
        }
    }

    private string ResolveModelDisplayName(OpenTradeRecord trade)
    {
        if (trade.Timeframe == "HOUR_MFE_ML") return "H1 MFE ML";

        // Manual trades should not be assigned to a bot model
        var entryReason = trade.EntryReason ?? "";
        if (entryReason.StartsWith("manual", StringComparison.OrdinalIgnoreCase)) return "MANUAL";

        var mv = trade.MlModelVersion ?? "";
        if (mv.StartsWith("GASBERT")) return "GASBERT";
        if (mv.StartsWith("USOII")) return "USOII";
        if (mv.StartsWith("LOI")) return "LOI";
        if (mv.StartsWith("GOI")) return "GOI";
        if (mv.StartsWith("SILVIO")) return "SILVIO";
        if (mv.StartsWith("RUS")) return "RUS";
        if (mv.StartsWith("QUINI")) return "QUINI";
        if (mv.StartsWith("LIBRA")) return "LIBRA";
        if (mv.StartsWith("COOP")) return "COOP";
        if (mv.StartsWith("YENI")) return "YENI";
        if (mv.StartsWith("DUS")) return "DUS";

        // Fallback: resolve from instrument
        var inst = (trade.Instrument ?? "").ToUpper();
        if (inst.Contains("NATURALGAS") || inst.Contains("NATURAL_GAS")) return "GASBERT";
        if (inst.Contains("US100")) return "USOII";
        if (inst.Contains("OIL")) return "LOI";
        if (inst.Contains("GOLD") || inst.Contains("XAU")) return "GOI";
        if (inst.Contains("SILVER") || inst.Contains("XAG")) return "SILVIO";
        if (inst.Contains("EURUSD") || inst.Contains("EUR/USD")) return "RUS";
        if (inst.Contains("US500")) return "QUINI";
        if (inst.Contains("GBPUSD") || inst.Contains("GBP/USD")) return "LIBRA";
        if (inst.Contains("COPPER")) return "COOP";
        if (inst.Contains("USDJPY") || inst.Contains("USD/JPY")) return "YENI";
        if (inst.Contains("AUDUSD") || inst.Contains("AUD/USD")) return "DUS";

        return trade.Timeframe ?? "Unknown";
    }

    /// <summary>
    /// Find position size for an instrument from EventEntry config sections
    /// </summary>
    private decimal FindEventEntryPositionSize(string instrument)
    {
        var eventEntrySection = _configuration.GetSection("EventEntry");
        foreach (var child in eventEntrySection.GetChildren())
        {
            var childInstrument = child["Instrument"];
            if (string.Equals(childInstrument, instrument, StringComparison.OrdinalIgnoreCase))
            {
                return child.GetValue<decimal>("PositionSize", 0);
            }
        }
        return 0;
    }

    private async Task CheckProfitProtectionAsync(
        OpenTradeRecord trade,
        Core.DTOs.Position position,
        decimal currentPL,
        decimal currentPrice,
        CapitalComService capitalComService)
    {
        var config = _configuration.GetSection("PositionMonitor");

        // Only check dynamic stop loss if in profit
        if (currentPL > 0)
        {
            // DYNAMIC STOP LOSS - 2 Tiers
            var dynamicStopEnabled = config.GetValue<bool>("DynamicStopLoss:Enabled", true);

            if (dynamicStopEnabled)
            {
                await UpdateDynamicStopLossAsync(trade, position, currentPL, capitalComService);
            }
        }
    }

    private async Task UpdateDynamicStopLossAsync(
        OpenTradeRecord trade,
        Core.DTOs.Position position,
        decimal currentPL,
        CapitalComService capitalComService)
    {
        var config = _configuration.GetSection("PositionMonitor:DynamicStopLoss");

        // CALCULATE R (Risk Unit) for this trade
        // R = size × RPerUnit (configurable per instrument)
        // NATURALGAS default: 1.5 MXN/unit → 1000 size = 1500 MXN
        // US100: 3400 MXN/unit → 0.1 size = 340 MXN
        var rPerUnit = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:RPerUnit", 1.5m);
        decimal R_mxn = trade.Size * rPerUnit;
        var pointValue = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:PointValue", 18.5m);

        // Per-instrument tier overrides (fall back to global config)
        var instrumentSection = $"PositionMonitor:InstrumentConfig:{trade.Instrument}";
        var tier1R = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier1ThresholdR")
            ?? config.GetValue<decimal>("Tier1:ThresholdR", 0.23m);
        var tier1ProtectedR = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier1ProtectedProfitR")
            ?? config.GetValue<decimal>("Tier1:ProtectedProfitR", 0.13m);
        var tier2IncrementR = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier2IncrementR")
            ?? config.GetValue<decimal>("Tier2:IncrementR", 0.20m);
        var tier2StopIncrementR = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier2StopIncrementR")
            ?? config.GetValue<decimal>("Tier2:StopIncrementR", 0.10m);

        // Convert R multipliers to MXN thresholds for this specific trade
        var tier1Threshold = tier1R * R_mxn;
        var tier1ProtectedProfit = tier1ProtectedR * R_mxn;
        var tier2Threshold = tier1Threshold; // Tier 2 activates immediately after Tier 1
        var tier2IncrementSize = tier2IncrementR * R_mxn;
        var tier2StopIncrement = tier2StopIncrementR * R_mxn;

        // Initialize tracking if needed
        if (!_dynamicStopTiers.ContainsKey(trade.TradeId))
        {
            _dynamicStopTiers[trade.TradeId] = 0;
            _maxProfitPerTrade[trade.TradeId] = 0m;
        }

        // Update max profit tracking
        if (currentPL > _maxProfitPerTrade[trade.TradeId])
        {
            _maxProfitPerTrade[trade.TradeId] = currentPL;
        }

        var currentTier = _dynamicStopTiers[trade.TradeId];
        var maxProfit = _maxProfitPerTrade[trade.TradeId];
        decimal newStopLevel = 0m;
        int targetTier = 0;
        decimal protectedProfit = 0m;
        bool shouldUpdate = false;

        // TIER 2: Dynamic Incremental Stop (activates after Tier 1)
        if (maxProfit >= tier2Threshold && currentTier >= 1)
        {
            // Calculate how many increments we've achieved beyond tier1Threshold
            decimal profitAboveThreshold = maxProfit - tier2Threshold;
            int incrementNumber = (int)Math.Floor(profitAboveThreshold / tier2IncrementSize);

            // Calculate Tier 2 protected profit: tier1ProtectedProfit (base) + (increments * tier2StopIncrement)
            decimal tier2ProtectedProfit = tier1ProtectedProfit + (incrementNumber * tier2StopIncrement);

            // Only update if this is a new increment level
            if (tier2ProtectedProfit > protectedProfit || currentTier == 1)
            {
                targetTier = 2;
                protectedProfit = tier2ProtectedProfit;
                shouldUpdate = true;

                // Cap protected profit to 80% of current P/L so stop is always achievable
                if (protectedProfit > currentPL * 0.80m)
                    protectedProfit = currentPL * 0.80m;

                // Calculate the price offset that represents the protected profit
                decimal priceOffset = protectedProfit / (trade.Size * pointValue);

                if (trade.Direction == "BUY")
                {
                    newStopLevel = trade.EntryPrice + priceOffset;
                }
                else
                {
                    newStopLevel = trade.EntryPrice - priceOffset;
                }
            }
        }
        // TIER 1: Lock profit at threshold
        else if (currentPL >= tier1Threshold && currentTier < 1)
        {
            targetTier = 1;
            protectedProfit = tier1ProtectedProfit;
            shouldUpdate = true;

            // Cap protected profit to 80% of current P/L so stop is always achievable
            if (protectedProfit > currentPL * 0.80m)
                protectedProfit = currentPL * 0.80m;

            // Calculate the price offset that represents the protected profit
            decimal priceOffset = protectedProfit / (trade.Size * pointValue);

            if (trade.Direction == "BUY")
            {
                newStopLevel = trade.EntryPrice + priceOffset;
            }
            else
            {
                newStopLevel = trade.EntryPrice - priceOffset;
            }
        }

        // Execute stop loss update if needed
        if (shouldUpdate && targetTier > 0)
        {
            try
            {
                // Get current price from position to validate stop distance
                // For BUY positions, we'd sell at Bid price; for SELL, we'd buy at Offer price
                decimal currentPrice = trade.Direction == "BUY" ? position.Market.Bid : position.Market.Offer;

                // Capital.com requires minimum stop distance - scale to instrument price
                // 0.05% of entry price: ~6 pips for EURUSD, ~$1 for GOLD, ~10 pts for US100
                decimal minStopDistance = trade.EntryPrice * 0.0005m;
                decimal buffer = minStopDistance * 0.5m;

                // Validate and adjust stop to be on correct side with minimum distance
                if (trade.Direction == "BUY")
                {
                    // For BUY, stop must be BELOW current price with minimum distance
                    if (newStopLevel >= currentPrice - minStopDistance)
                    {
                        // Adjust stop to be just below current price
                        decimal adjustedStop = currentPrice - minStopDistance - buffer;
                        _logger.LogWarning("⚠️ Adjusting stop for Trade #{TradeId}: {Original:F4} → {Adjusted:F4} (must be below current {Current:F4})",
                            trade.TradeId, newStopLevel, adjustedStop, currentPrice);
                        newStopLevel = adjustedStop;

                        // Make sure adjusted stop is still above entry (still locks profit)
                        if (newStopLevel <= trade.EntryPrice)
                        {
                            _logger.LogWarning("⚠️ Skip stop update for Trade #{TradeId}: Adjusted stop {Stop:F4} would be at/below entry {Entry:F4}",
                                trade.TradeId, newStopLevel, trade.EntryPrice);
                            return;
                        }
                    }
                }
                else // SELL
                {
                    // For SELL, stop must be ABOVE current price with minimum distance
                    if (newStopLevel <= currentPrice + minStopDistance)
                    {
                        // Adjust stop to be just above current price
                        decimal adjustedStop = currentPrice + minStopDistance + buffer;
                        _logger.LogWarning("⚠️ Adjusting stop for Trade #{TradeId}: {Original:F4} → {Adjusted:F4} (must be above current {Current:F4})",
                            trade.TradeId, newStopLevel, adjustedStop, currentPrice);
                        newStopLevel = adjustedStop;

                        // Make sure adjusted stop is still below entry (still locks profit)
                        if (newStopLevel >= trade.EntryPrice)
                        {
                            _logger.LogWarning("⚠️ Skip stop update for Trade #{TradeId}: Adjusted stop {Stop:F4} would be at/above entry {Entry:F4}",
                                trade.TradeId, newStopLevel, trade.EntryPrice);
                            return;
                        }
                    }
                }

                // CRITICAL: Never give back protected profit - stop should only move to protect MORE
                if (_lastStopLevel.TryGetValue(trade.TradeId, out decimal lastStop) && lastStop != 0)
                {
                    if (trade.Direction == "BUY")
                    {
                        // For BUY, stop should only move UP (higher stop = more profit protected)
                        if (newStopLevel < lastStop)
                        {
                            _logger.LogWarning("⚠️ Skip stop update for Trade #{TradeId}: New stop {New:F4} < last stop {Last:F4}. Never give back protected profit!",
                                trade.TradeId, newStopLevel, lastStop);
                            return;
                        }
                    }
                    else // SELL
                    {
                        // For SELL, stop should only move DOWN (lower stop = more profit protected)
                        if (newStopLevel > lastStop)
                        {
                            _logger.LogWarning("⚠️ Skip stop update for Trade #{TradeId}: New stop {New:F4} > last stop {Last:F4}. Never give back protected profit!",
                                trade.TradeId, newStopLevel, lastStop);
                            return;
                        }
                    }
                }

                // Switch to the correct account before updating stop loss
                if (!string.IsNullOrEmpty(trade.AccountId))
                {
                    var switched = await capitalComService.SwitchAccountAsync(trade.AccountId);
                    if (!switched)
                    {
                        _logger.LogError("Failed to switch to account {AccountId} for updating stop loss on Trade {TradeId}",
                            trade.AccountId, trade.TradeId);
                        return; // Don't update if we can't switch accounts
                    }
                }

                await capitalComService.UpdatePositionWithStopLevelAsync(trade.CapitalDealId, newStopLevel);
                _dynamicStopTiers[trade.TradeId] = targetTier;
                _lastStopLevel[trade.TradeId] = newStopLevel; // Track this stop level

                // Calculate ACTUAL protected profit from the stop level (not the variable)
                // This ensures the log shows what we're actually protecting
                decimal priceOffset = Math.Abs(newStopLevel - trade.EntryPrice);
                decimal actualProtectedProfit = priceOffset * trade.Size * pointValue;

                // Calculate R multiples for logging
                decimal currentPL_R = currentPL / R_mxn;
                decimal maxProfit_R = maxProfit / R_mxn;
                decimal actualProtectedProfit_R = actualProtectedProfit / R_mxn;

                if (targetTier == 2)
                {
                    _logger.LogInformation("🎯 DYNAMIC STOP (Tier 2 - Incremental): Trade {TradeId} - Max P/L ${MaxPL:F2} ({MaxR:F2}R) → Stop protects ${Protected:F2} ({ProtectedR:F2}R) @ {StopLevel:F4} | 1R=${R:F2}",
                        trade.TradeId, maxProfit, maxProfit_R, actualProtectedProfit, actualProtectedProfit_R, newStopLevel, R_mxn);
                }
                else
                {
                    _logger.LogInformation("🎯 DYNAMIC STOP (Tier {Tier}): Trade {TradeId} - P/L ${PL:F2} ({PLR:F2}R) → Stop protects ${Protected:F2} ({ProtectedR:F2}R) @ {StopLevel:F4} | 1R=${R:F2}",
                        targetTier, trade.TradeId, currentPL, currentPL_R, actualProtectedProfit, actualProtectedProfit_R, newStopLevel, R_mxn);
                }
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Failed to update dynamic stop for Trade {TradeId}", trade.TradeId);
            }
        }
    }

    private async Task HandleOrphanTradeAsync(
        OpenTradeRecord trade,
        CapitalComService capitalComService)
    {
        var pointValue = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:PointValue", 18.5m);
        try
        {
            // Fetch activity from Capital.com to get closure details
            var activity = await capitalComService.GetAccountActivityByDealIdAsync(trade.CapitalDealId);

            if (activity == null || activity.Activities.Count == 0)
            {
                _logger.LogError("No activity found for orphan Trade {TradeId}", trade.TradeId);
                await CloseOrphanTradeInDatabaseAsync(trade, trade.EntryPrice, DateTime.UtcNow, 0m, "external_closure_unknown");
                return;
            }

            // Check if position was EXECUTED (opened successfully)
            var executedActivity = activity.Activities
                .Where(a => (a.Type == "WORKING_ORDER" || a.Type == "POSITION") &&
                           a.Status == "EXECUTED" &&
                           a.DealId == trade.CapitalDealId)
                .OrderByDescending(a => a.DateUTC)
                .FirstOrDefault();

            // Find the CLOSE activity
            var closeActivity = activity.Activities
                .Where(a => a.Type == "POSITION" && a.Status == "ACCEPTED" && a.DealId == trade.CapitalDealId)
                .OrderByDescending(a => a.DateUTC)
                .FirstOrDefault();

            if (closeActivity == null)
            {
                // If position was EXECUTED but no close activity, it's still open (just not in positions list yet)
                if (executedActivity != null)
                {
                    _logger.LogInformation("Position {TradeId} (DealId: {DealId}) is EXECUTED but not in positions list (API delay/cache) - keeping OPEN in database",
                        trade.TradeId, trade.CapitalDealId);
                    return; // Keep trade as OPEN in database
                }

                _logger.LogError("No close activity found for orphan Trade {TradeId}", trade.TradeId);
                await CloseOrphanTradeInDatabaseAsync(trade, trade.EntryPrice, DateTime.UtcNow, 0m, "external_closure_no_activity");
                return;
            }

            var exitPrice = closeActivity.Level ?? trade.EntryPrice;
            var exitTime = closeActivity.DateUTC;

            // Get P/L and exit price from deal confirmation
            decimal profitLoss = 0m;
            try
            {
                var closeDealReference = $"p_{trade.CapitalDealId}";
                var confirmation = await capitalComService.GetDealConfirmationAsync(closeDealReference);

                // Use confirmation.Level for exit price (more reliable than activity.Level)
                if (confirmation != null && confirmation.Level != 0)
                {
                    exitPrice = confirmation.Level;
                }

                if (confirmation?.Profit.HasValue == true)
                {
                    var rawProfit = confirmation.Profit.Value;
                    profitLoss = await _currencyService.ConvertProfitToMxnAsync(
                        rawProfit, confirmation.ProfitCurrency, trade.TradeId, _logger);
                }
                else
                {
                    // Calculate manually
                    decimal priceMove = trade.Direction == "BUY"
                        ? exitPrice - trade.EntryPrice
                        : trade.EntryPrice - exitPrice;
                    profitLoss = priceMove * trade.Size * pointValue;
                }
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Failed to get confirmation for orphan Trade {TradeId}, calculating P/L manually", trade.TradeId);

                decimal priceMove = trade.Direction == "BUY"
                    ? exitPrice - trade.EntryPrice
                    : trade.EntryPrice - exitPrice;
                profitLoss = priceMove * trade.Size * pointValue;
            }

            // Determine exit reason
            string exitReason = profitLoss > 0 ? "take_profit_hit" : "stop_loss_hit";

            // Check if dynamic stop was active
            if (_dynamicStopTiers.ContainsKey(trade.TradeId) && _dynamicStopTiers[trade.TradeId] > 0)
            {
                exitReason = "dynamic_stop_hit";
            }

            _logger.LogInformation("Orphan Trade {TradeId} closed externally: Exit={Exit}, P/L=${PL} MXN, Reason={Reason}",
                trade.TradeId, exitPrice, profitLoss, exitReason);

            await CloseOrphanTradeInDatabaseAsync(trade, exitPrice, exitTime, profitLoss, exitReason);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error handling orphan Trade {TradeId}", trade.TradeId);
            await CloseOrphanTradeInDatabaseAsync(trade, trade.EntryPrice, DateTime.UtcNow, 0m, "external_closure_error");
        }
    }

    private async Task CloseOrphanTradeInDatabaseAsync(
        OpenTradeRecord trade,
        decimal exitPrice,
        DateTime exitTime,
        decimal profitLoss,
        string exitReason)
    {
        decimal profitLossPercentage = 0;
        if (trade.EntryPrice != 0)
        {
            var priceMove = trade.Direction == "BUY" ? (exitPrice - trade.EntryPrice) : (trade.EntryPrice - exitPrice);
            profitLossPercentage = (priceMove / trade.EntryPrice) * 100m;
        }

        // Calculate exit indicators
        decimal exitRsi = 0, exitEma9 = 0, exitEma21 = 0, exitEma50 = 0;
        decimal? exitAtr = null, exitBbUpper = null, exitBbMiddle = null, exitBbLower = null, exitBbWidth = null;
        decimal? exitMacd = null, exitMacdSignal = null, exitMacdHistogram = null, exitAdx = null;

        try
        {
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

            var fromDate = exitTime.AddDays(-5);
            var candles = await marketDataService.GetHistoricalCandlesAsync(trade.Instrument, "MINUTE_15", fromDate, exitTime);

            if (candles.Count >= 50)
            {
                var latestCandle = candles.Last();
                var ts = latestCandle.Timestamp;

                var rsi = indicatorService.CalculateRSI(candles, 14);
                var ema9 = indicatorService.CalculateEMA(candles, 9);
                var ema21 = indicatorService.CalculateEMA(candles, 21);
                var ema50 = indicatorService.CalculateEMA(candles, 50);
                var atr = indicatorService.CalculateATR(candles, 14);
                var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
                var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);
                var adx = indicatorService.CalculateADX(candles, 14);

                if (rsi.ContainsKey(ts)) exitRsi = rsi[ts];
                if (ema9.ContainsKey(ts)) exitEma9 = ema9[ts];
                if (ema21.ContainsKey(ts)) exitEma21 = ema21[ts];
                if (ema50.ContainsKey(ts)) exitEma50 = ema50[ts];
                if (atr.ContainsKey(ts)) exitAtr = atr[ts];
                if (bb.ContainsKey(ts))
                {
                    exitBbUpper = bb[ts].Upper;
                    exitBbMiddle = bb[ts].Middle;
                    exitBbLower = bb[ts].Lower;
                    exitBbWidth = exitBbUpper - exitBbLower;
                }
                if (macd.ContainsKey(ts))
                {
                    exitMacd = macd[ts].MACD;
                    exitMacdSignal = macd[ts].Signal;
                    exitMacdHistogram = macd[ts].Histogram;
                }
                if (adx.ContainsKey(ts)) exitAdx = adx[ts];
            }
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to calculate exit indicators for orphan Trade {TradeId}", trade.TradeId);
        }

        using var connection = new SqlConnection(_connectionString);
        await connection.ExecuteAsync(
            @"UPDATE trades
              SET exit_price = @ExitPrice,
                  exit_time = @ExitTime,
                  exit_reason = @ExitReason,
                  status = 'CLOSED',
                  profit_loss = @ProfitLoss,
                  profit_loss_percentage = @ProfitLossPercentage,
                  exit_rsi = @ExitRsi,
                  exit_ema9 = @ExitEma9,
                  exit_ema21 = @ExitEma21,
                  exit_ema50 = @ExitEma50,
                  exit_atr = @ExitAtr,
                  exit_bb_upper = @ExitBbUpper,
                  exit_bb_middle = @ExitBbMiddle,
                  exit_bb_lower = @ExitBbLower,
                  exit_bb_width = @ExitBbWidth,
                  exit_macd = @ExitMacd,
                  exit_macd_signal = @ExitMacdSignal,
                  exit_macd_histogram = @ExitMacdHistogram,
                  exit_adx = @ExitAdx,
                  updated_at = GETUTCDATE()
              WHERE trade_id = @TradeId",
            new
            {
                TradeId = trade.TradeId,
                ExitPrice = exitPrice,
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

        _logger.LogInformation("Orphan Trade {TradeId} updated in database: P/L=${PL} ({Percent:F2}%), Reason={Reason}",
            trade.TradeId, profitLoss, profitLossPercentage, exitReason);

        // If P/L is 0 due to unknown closure, add to recovery queue
        if (profitLoss == 0 && (exitReason.Contains("unknown") || exitReason.Contains("error") || exitReason.Contains("no_activity")))
        {
            await AddToPnlRecoveryQueueAsync(trade, exitTime);
        }

        await _tradeEventHub.BroadcastTradeClosedAsync(trade.TradeId, trade.Instrument, profitLoss);

        // Remove from tracking
        _dynamicStopTiers.Remove(trade.TradeId);
        _maxProfitPerTrade.Remove(trade.TradeId);
        _lastStopLevel.Remove(trade.TradeId);
        _lastReversalCheckHour.Remove(trade.TradeId);
    }

    /// <summary>
    /// Add trade to P/L recovery queue for background retry
    /// </summary>
    private async Task AddToPnlRecoveryQueueAsync(OpenTradeRecord trade, DateTime exitTime)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);

            // Check if already in queue
            var existing = await connection.QueryFirstOrDefaultAsync<int?>(
                "SELECT id FROM pending_pnl_recovery WHERE trade_id = @TradeId AND status = 'PENDING'",
                new { TradeId = trade.TradeId });

            if (existing.HasValue)
            {
                _logger.LogDebug("Trade {TradeId} already in P/L recovery queue", trade.TradeId);
                return;
            }

            await connection.ExecuteAsync(
                @"INSERT INTO pending_pnl_recovery
                  (trade_id, capital_deal_id, account_id, instrument, direction, entry_price, entry_time, size, exit_time, status)
                  VALUES
                  (@TradeId, @CapitalDealId, @AccountId, @Instrument, @Direction, @EntryPrice, @EntryTime, @Size, @ExitTime, 'PENDING')",
                new
                {
                    TradeId = trade.TradeId,
                    CapitalDealId = trade.CapitalDealId,
                    AccountId = trade.AccountId ?? "",
                    Instrument = trade.Instrument,
                    Direction = trade.Direction,
                    EntryPrice = trade.EntryPrice,
                    EntryTime = trade.EntryTime,
                    Size = trade.Size,
                    ExitTime = exitTime
                });

            _logger.LogWarning("📋 Trade {TradeId} added to P/L recovery queue (DealId: {DealId})",
                trade.TradeId, trade.CapitalDealId);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to add Trade {TradeId} to P/L recovery queue", trade.TradeId);
        }
    }

    private async Task ClosePositionAsync(
        OpenTradeRecord trade,
        Core.DTOs.Position position,
        decimal profitLoss,
        decimal currentPrice,
        string exitReason,
        CapitalComService capitalComService)
    {
        try
        {
            _logger.LogInformation("Closing Trade {TradeId} (DealId: {DealId}), P/L=${PL}, Reason={Reason}",
                trade.TradeId, trade.CapitalDealId, profitLoss, exitReason);

            // Switch to the correct account before closing
            if (!string.IsNullOrEmpty(trade.AccountId))
            {
                var switched = await capitalComService.SwitchAccountAsync(trade.AccountId);
                if (!switched)
                {
                    _logger.LogError("Failed to switch to account {AccountId} for Trade {TradeId}",
                        trade.AccountId, trade.TradeId);
                    // Try to close anyway - position might still be accessible
                }
                else
                {
                    _logger.LogDebug("Switched to account {AccountId} for closing Trade {TradeId}",
                        trade.AccountId, trade.TradeId);
                }
            }

            // Close position on Capital.com
            var closeResponse = await capitalComService.ClosePositionAsync(trade.CapitalDealId);
            await Task.Delay(2000);

            var confirmation = await capitalComService.GetDealConfirmationAsync(closeResponse.DealReference);

            if (confirmation.DealStatus != "ACCEPTED")
            {
                _logger.LogError("Position closure rejected: {Status}", confirmation.DealStatus);
                return;
            }

            var exitPrice = confirmation.Level != 0 ? confirmation.Level : currentPrice;
            var exitTime = DateTime.UtcNow;

            // Get actual P/L from confirmation (handles USD, JPY, MXN, etc.)
            if (confirmation.Profit.HasValue)
            {
                profitLoss = await _currencyService.ConvertProfitToMxnAsync(
                    confirmation.Profit.Value, confirmation.ProfitCurrency, trade.TradeId, _logger);
            }

            decimal profitLossPercentage = 0;
            if (trade.EntryPrice != 0)
            {
                var priceMove = trade.Direction == "BUY" ? (exitPrice - trade.EntryPrice) : (trade.EntryPrice - exitPrice);
                profitLossPercentage = (priceMove / trade.EntryPrice) * 100m;
            }

            // Calculate exit indicators (from 15min candles)
            decimal exitRsi = 0, exitEma9 = 0, exitEma21 = 0, exitEma50 = 0;
            decimal? exitAtr = null, exitBbUpper = null, exitBbMiddle = null, exitBbLower = null, exitBbWidth = null;
            decimal? exitMacd = null, exitMacdSignal = null, exitMacdHistogram = null, exitAdx = null;

            try
            {
                using var scope = _serviceProvider.CreateScope();
                var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
                var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();

                var fromDate = exitTime.AddDays(-5);
                var candles = await marketDataService.GetHistoricalCandlesAsync(trade.Instrument, "MINUTE_15", fromDate, exitTime);

                if (candles.Count >= 50)
                {
                    var latestCandle = candles.Last();

                    var rsi = indicatorService.CalculateRSI(candles, 14);
                    var ema9 = indicatorService.CalculateEMA(candles, 9);
                    var ema21 = indicatorService.CalculateEMA(candles, 21);
                    var ema50 = indicatorService.CalculateEMA(candles, 50);
                    var atr = indicatorService.CalculateATR(candles, 14);
                    var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
                    var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);
                    var adx = indicatorService.CalculateADX(candles, 14);

                    if (rsi.ContainsKey(latestCandle.Timestamp)) exitRsi = rsi[latestCandle.Timestamp];
                    if (ema9.ContainsKey(latestCandle.Timestamp)) exitEma9 = ema9[latestCandle.Timestamp];
                    if (ema21.ContainsKey(latestCandle.Timestamp)) exitEma21 = ema21[latestCandle.Timestamp];
                    if (ema50.ContainsKey(latestCandle.Timestamp)) exitEma50 = ema50[latestCandle.Timestamp];
                    if (atr.ContainsKey(latestCandle.Timestamp)) exitAtr = atr[latestCandle.Timestamp];

                    if (bb.ContainsKey(latestCandle.Timestamp))
                    {
                        exitBbUpper = bb[latestCandle.Timestamp].Upper;
                        exitBbMiddle = bb[latestCandle.Timestamp].Middle;
                        exitBbLower = bb[latestCandle.Timestamp].Lower;
                        exitBbWidth = exitBbUpper - exitBbLower;
                    }

                    if (macd.ContainsKey(latestCandle.Timestamp))
                    {
                        exitMacd = macd[latestCandle.Timestamp].MACD;
                        exitMacdSignal = macd[latestCandle.Timestamp].Signal;
                        exitMacdHistogram = macd[latestCandle.Timestamp].Histogram;
                    }

                    if (adx.ContainsKey(latestCandle.Timestamp)) exitAdx = adx[latestCandle.Timestamp];
                }
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Failed to calculate exit indicators for Trade {TradeId}", trade.TradeId);
            }

            // Update database with ALL fields
            using var connection = new SqlConnection(_connectionString);
            await connection.ExecuteAsync(
                @"UPDATE trades
                  SET exit_price = @ExitPrice,
                      exit_time = @ExitTime,
                      exit_reason = @ExitReason,
                      status = 'CLOSED',
                      profit_loss = @ProfitLoss,
                      profit_loss_percentage = @ProfitLossPercentage,
                      exit_rsi = @ExitRsi,
                      exit_ema9 = @ExitEma9,
                      exit_ema21 = @ExitEma21,
                      exit_ema50 = @ExitEma50,
                      exit_atr = @ExitAtr,
                      exit_bb_upper = @ExitBbUpper,
                      exit_bb_middle = @ExitBbMiddle,
                      exit_bb_lower = @ExitBbLower,
                      exit_bb_width = @ExitBbWidth,
                      exit_macd = @ExitMacd,
                      exit_macd_signal = @ExitMacdSignal,
                      exit_macd_histogram = @ExitMacdHistogram,
                      exit_adx = @ExitAdx,
                      updated_at = GETUTCDATE()
                  WHERE trade_id = @TradeId",
                new
                {
                    TradeId = trade.TradeId,
                    ExitPrice = exitPrice,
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

            _logger.LogInformation("Trade {TradeId} closed: P/L=${PL} ({Percent:F2}%), Reason={Reason}",
                trade.TradeId, profitLoss, profitLossPercentage, exitReason);

            await _tradeEventHub.BroadcastTradeClosedAsync(trade.TradeId, trade.Instrument, profitLoss);

            // Remove from tracking
            _dynamicStopTiers.Remove(trade.TradeId);
            _maxProfitPerTrade.Remove(trade.TradeId);
            _lastStopLevel.Remove(trade.TradeId);
            _lastReversalCheckHour.Remove(trade.TradeId);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error closing Trade {TradeId}", trade.TradeId);
        }
    }

    private async Task<List<OpenTradeRecord>> GetOpenTradesAsync()
    {
        using var connection = new SqlConnection(_connectionString);

        var trades = await connection.QueryAsync<OpenTradeRecord>(
            @"SELECT
                trade_id AS TradeId,
                capital_deal_id AS CapitalDealId,
                instrument AS Instrument,
                timeframe AS Timeframe,
                direction AS Direction,
                entry_price AS EntryPrice,
                entry_time AS EntryTime,
                size AS Size,
                account_id AS AccountId,
                ml_model_version AS MlModelVersion,
                entry_reason AS EntryReason,
                dca_group_id AS DcaGroupId,
                dca_entry_number AS DcaEntryNumber
              FROM trades
              WHERE status = 'OPEN' AND capital_deal_id IS NOT NULL
              ORDER BY entry_time DESC");

        return trades.ToList();
    }

    /// <summary>
    /// Gets worst P/L from trade snapshots (for max drawdown calculation)
    /// </summary>
    private async Task<decimal> GetMaxDrawdownForTradeAsync(long tradeId, decimal currentPL)
    {
        try
        {
            using var connection = new SqlConnection(_connectionString);

            var minPL = await connection.ExecuteScalarAsync<decimal?>(
                @"SELECT MIN(snapshot_profit_loss)
                  FROM trade_snapshots
                  WHERE trade_id = @TradeId",
                new { TradeId = tradeId });

            // Compare snapshot min with current PL
            return Math.Min(minPL ?? currentPL, currentPL);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Error getting max drawdown for Trade {TradeId}, using current PL", tradeId);
            return currentPL;
        }
    }

    /// <summary>
    /// R-Based Emergency Stop-Loss: closes when P/L reaches -EmergencyStopR * R
    /// Example: NG size=1000, RPerUnit=1.5, R=M$1500, at 0.50R → stop at -M$750
    /// This prevents catastrophic losses and closes position immediately
    /// </summary>
    private async Task<bool> CheckEmergencyStopLossAsync(
        OpenTradeRecord trade,
        Core.DTOs.Position position,
        decimal currentPL,
        decimal currentPrice,
        CapitalComService capitalComService)
    {
        try
        {
            // Calculate R for this instrument
            var rPerUnit = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:RPerUnit", 1.5m);
            decimal R_mxn = trade.Size * rPerUnit;
            decimal stopLossMxn = _emergencyStopR * R_mxn;

            // Calculate proximity to stop (how close we are as percentage)
            decimal proximityPct = stopLossMxn > 0
                ? (Math.Abs(currentPL) / stopLossMxn) * 100m
                : 0m;

            if (currentPL <= -stopLossMxn)
            {
                string exitReason = $"🚨 EMERGENCY STOP-LOSS: P/L ${currentPL:F2} <= -${stopLossMxn:F2} ({_emergencyStopR:F2}R) | R=${R_mxn:F2} | Entry={trade.EntryPrice:F4}, Current={currentPrice:F4}";

                _logger.LogWarning(
                    "[EMERGENCY SL] 🚨 Trade #{TradeId} TRIGGERED - {Dir} {Instrument} | P/L: ${PL:F2} <= -${StopMxn:F2} ({StopR:F2}R) | R=${R:F2} (Size={Size} x RPerUnit={RPU})",
                    trade.TradeId, trade.Direction, trade.Instrument, currentPL, stopLossMxn, _emergencyStopR, R_mxn, trade.Size, rPerUnit);

                await ClosePositionAsync(trade, position, currentPL, currentPrice, exitReason, capitalComService);
                return true;
            }
            else if (currentPL < 0) // Log proximity for ANY losing trade
            {
                _logger.LogInformation(
                    "⚠️ [HARD STOP] Trade #{TradeId} {Proximity:F0}% to CLOSURE - {Dir} {Instrument} | P/L: ${PL:F2} / -${StopMxn:F2} ({StopR:F2}R) | R=${R:F2}",
                    trade.TradeId, proximityPct, trade.Direction, trade.Instrument, currentPL, stopLossMxn, _emergencyStopR, R_mxn);
            }

            return false;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking emergency stop-loss for Trade #{TradeId}", trade.TradeId);
            return false;
        }
    }

    /// <summary>
    /// Early Exit for Non-Performing Trades - Only applies to LOSING trades
    /// Exit timing varies by strategy/account:
    /// - H1 MFE ML (H1MfeMlAccountId): 2 hours (TEMPORARILY changed from 30 minutes)
    /// - H1 Rule-Based (H1AccountId): 2 hours
    /// - M15 Rule-Based (M15AccountId): 2 hours
    /// This prevents holding onto losing trades that aren't working out
    /// </summary>
    private async Task<bool> CheckEarlyExitAsync(
        OpenTradeRecord trade,
        Core.DTOs.Position position,
        decimal currentPL,
        decimal currentPrice,
        CapitalComService capitalComService)
    {
        try
        {
            // Get account IDs from configuration
            var h1MfeMlAccountId = _configuration["CapitalCom:H1MfeMlAccountId"] ?? "";

            // Determine early exit hours based on trade TIMEFRAME (not account)
            // All HOUR_MFE_ML trades get 5 hours regardless of which account they're on
            // H1 Rule-Based and M15 Rule-Based: 2 hours (2.0h)
            decimal earlyExitHours = trade.Timeframe == "HOUR_MFE_ML" ? 5.0m : 2.0m;

            // Check if trade age >= threshold AND current P/L is negative (in loss)
            var tradeAge = DateTime.UtcNow - trade.EntryTime;

            if (tradeAge.TotalHours >= (double)earlyExitHours && currentPL < 0)
            {
                string exitReason = $"early_exit";

                _logger.LogWarning(
                    "🎯 EARLY EXIT (LOSING TRADE): Trade #{TradeId} {Direction} held {Minutes:F0}min (threshold: {Threshold}h) | Current P/L=${PL:F2}",
                    trade.TradeId, trade.Direction, tradeAge.TotalMinutes, earlyExitHours, currentPL);

                await ClosePositionAsync(trade, position, currentPL, currentPrice, exitReason, capitalComService);
                return true;
            }

            return false;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking early exit for Trade #{TradeId}", trade.TradeId);
            return false;
        }
    }

    /// <summary>
    /// Logs profit progress toward Tier 1 dynamic stop-loss activation threshold (0.23R)
    /// Shows how close profitable trades are to activating profit protection
    /// Only logs when Tier 1 hasn't been activated yet (currentTier == 0)
    /// </summary>
    private void LogProfitProgressToTier1(OpenTradeRecord trade, decimal currentPL, decimal currentPrice)
    {
        try
        {
            // Check if Tier 1 has already been activated
            if (_dynamicStopTiers.ContainsKey(trade.TradeId) && _dynamicStopTiers[trade.TradeId] >= 1)
            {
                // Tier 1 already activated, don't show progress anymore
                return;
            }

            // Calculate R (Risk Unit) for this trade
            var rPerUnit = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:RPerUnit", 1.5m);
            decimal R_mxn = trade.Size * rPerUnit;

            // Get Tier 1 threshold — per-instrument override or global fallback
            var config = _configuration.GetSection("PositionMonitor:DynamicStopLoss");
            var instrumentSection = $"PositionMonitor:InstrumentConfig:{trade.Instrument}";
            var tier1R = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier1ThresholdR")
                ?? config.GetValue<decimal>("Tier1:ThresholdR", 0.23m);
            var tier1Threshold = tier1R * R_mxn;

            // Calculate current profit in R units
            decimal currentProfitR = currentPL / R_mxn;

            // Calculate percentage progress to Tier 1 threshold
            decimal progressToTier1Pct = (currentProfitR / tier1R) * 100m;

            // Log progress to Tier 1
            _logger.LogInformation(
                "💰 [TIER 1 TARGET] Trade #{TradeId} {Progress:F0}% to TIER 1 - {Dir} @ {Entry:F4} → {Current:F4} | Profit: {CurrentR:F2}R / {Tier1R}R | P/L: ${PL:F2}",
                trade.TradeId, progressToTier1Pct, trade.Direction, trade.EntryPrice, currentPrice, currentProfitR, tier1R, currentPL);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error logging profit progress for Trade #{TradeId}", trade.TradeId);
        }
    }

    /// <summary>
    /// M15 Reversal Exit Check - Runs every 30 seconds for M15 profitable trades only
    /// Uses reversal model to detect potential trend reversals
    /// Exits when reversal probability >= threshold
    /// </summary>
    private async Task<bool> CheckM15ReversalAsync(
        OpenTradeRecord trade,
        Core.DTOs.Position position,
        decimal currentPL,
        decimal currentPrice,
        CapitalComService capitalComService)
    {
        try
        {
            // Only apply to M15 trades
            var m15AccountId = _configuration["CapitalCom:M15AccountId"] ?? "";
            if (trade.AccountId != m15AccountId)
            {
                return false; // Not an M15 trade, skip
            }

            // Only apply to profitable trades
            if (currentPL <= 0)
            {
                return false; // Not profitable, skip
            }

            // Get reversal threshold from config
            var reversalThreshold = _configuration.GetValue<decimal>("PositionMonitor:M15ReversalThreshold", 0.40m);

            // Fetch M15 candles for reversal model
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();
            var mlService = scope.ServiceProvider.GetRequiredService<MLPredictionService>();

            var fromDate = DateTime.UtcNow.AddDays(-5);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(trade.Instrument, "MINUTE_15", fromDate, toDate);

            if (candles.Count < 50)
            {
                _logger.LogDebug("Not enough M15 candles for reversal check on Trade {TradeId}", trade.TradeId);
                return false;
            }

            var latestCandle = candles.Last();
            var ts = latestCandle.Timestamp;

            // Calculate indicators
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
                return false;
            }

            var ema9Val = ema9[ts];
            var ema21Val = ema21[ts];
            var ema50Val = ema50[ts];
            var rsiVal = rsi[ts];
            var atrVal = atr[ts];
            var adxVal = adx[ts];
            var bbVal = bb[ts];
            var macdVal = macd[ts];

            decimal midPrice = (position.Market.Bid + position.Market.Offer) / 2m;

            // Calculate volume SMA
            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;

            // Calculate trade metrics for reversal model
            var tradeAge = DateTime.UtcNow - trade.EntryTime;
            var timeInMinutes = (int)tradeAge.TotalMinutes;

            decimal profitPct = trade.Direction == "BUY"
                ? ((midPrice - trade.EntryPrice) / trade.EntryPrice) * 100m
                : ((trade.EntryPrice - midPrice) / trade.EntryPrice) * 100m;

            decimal maxDrawdownMxn = await GetMaxDrawdownForTradeAsync(trade.TradeId, currentPL);
            decimal maxDrawdownPct = trade.EntryPrice > 0 && trade.Size > 0
                ? (maxDrawdownMxn / (trade.EntryPrice * trade.Size)) * 100m
                : 0m;

            // Build reversal request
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
                    max_drawdown_pct = (float)maxDrawdownPct,
                    time_in_trade_minutes = timeInMinutes,
                    entry_price = (float)trade.EntryPrice,
                    direction = trade.Direction == "BUY" ? 1 : -1
                }
            };

            var reversalPrediction = await mlService.PredictReversalAsync(reversalRequest);

            if (reversalPrediction == null || !reversalPrediction.Success)
            {
                return false;
            }

            // Calculate proximity to reversal threshold (like hard stop proximity)
            decimal proximityToReversalPct = reversalThreshold > 0
                ? (reversalPrediction.ProbabilityReversal / reversalThreshold) * 100m
                : 0m;

            // Log reversal status (similar to hard stop format)
            if (reversalPrediction.ProbabilityReversal >= reversalThreshold)
            {
                // REVERSAL TRIGGERED - Close position
                string exitReason = $"m15_reversal_{reversalPrediction.ProbabilityReversal:F2}";

                _logger.LogWarning(
                    "🔮 [M15 REVERSAL] Trade #{TradeId} TRIGGERED - {Dir} @ {Entry:F4} | Reversal: {RevProb:P2} >= {Thresh:P0} | P/L: ${PL:F2}",
                    trade.TradeId, trade.Direction, trade.EntryPrice, reversalPrediction.ProbabilityReversal, reversalThreshold, currentPL);

                await ClosePositionAsync(trade, position, currentPL, currentPrice, exitReason, capitalComService);
                return true;
            }
            else
            {
                // Log progress to reversal threshold (like hard stop progress)
                _logger.LogInformation(
                    "🔮 [M15 REVERSAL] Trade #{TradeId} {Proximity:F0}% to EXIT - {Dir} @ {Entry:F4} → {Current:F4} | Reversal: {RevProb:P2}/{Thresh:P0} | P/L: ${PL:F2}",
                    trade.TradeId, proximityToReversalPct, trade.Direction, trade.EntryPrice, currentPrice, reversalPrediction.ProbabilityReversal, reversalThreshold, currentPL);
            }

            return false;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in CheckM15ReversalAsync for Trade #{TradeId}", trade.TradeId);
            return false;
        }
    }

    /// <summary>
    /// Hourly Reversal Exit Check - Only runs at hourly candle close for H1/H1MfeMl profitable trades
    /// Primary signal: MFE direction flip (hourly trend change)
    /// Secondary signal: Reversal probability >= threshold (warning only)
    /// </summary>
    private async Task<bool> CheckHourlyReversalAsync(OpenTradeRecord trade, Core.DTOs.Position position, CapitalComService capitalComService)
    {
        try
        {
            decimal currentPL = position.Upl ?? 0m;

            // PATH 1: LOSING TRADES (PL < 0) - NO REVERSAL EXIT
            // Only hard stop (emergency stop-loss) will exit losing trades
            if (currentPL < 0)
            {
                _logger.LogDebug("✅ REVERSAL SKIP (LOSS): Trade {TradeId} - P/L ${PL:F2} | No reversal exit for losing trades (hard stop only)",
                    trade.TradeId, currentPL);
                return false;
            }

            // PATH 2: PROFITABLE TRADES - Only check at HOURLY candle close
            // This prevents premature exits on 15-min/30-sec noise

            // Get current hour boundary (truncate to hour)
            var now = DateTime.UtcNow;
            var currentHourBoundary = new DateTime(now.Year, now.Month, now.Day, now.Hour, 0, 0, DateTimeKind.Utc);

            // Only run reversal check within first 2 minutes of the hour (allows for timing variance)
            if (now.Minute > 2)
            {
                _logger.LogDebug("⏳ REVERSAL SKIP: Not at hourly boundary (minute={Minute}), Trade {TradeId} P/L=${PL:F2}",
                    now.Minute, trade.TradeId, currentPL);
                return false;
            }

            // Check if we already analyzed this hourly candle for this trade
            if (_lastReversalCheckHour.TryGetValue(trade.TradeId, out var lastCheck) && lastCheck >= currentHourBoundary)
            {
                _logger.LogDebug("⏳ REVERSAL SKIP: Hour {Hour} already checked for Trade {TradeId}",
                    currentHourBoundary.Hour, trade.TradeId);
                return false;
            }

            // Mark this hour as checked for this trade
            _lastReversalCheckHour[trade.TradeId] = currentHourBoundary;

            _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
            _logger.LogInformation("🕐 HOURLY MFE MODEL CONSULTATION | Trade {TradeId} ({Dir}) | P/L=${PL:F2} | {Hour}:00 UTC",
                trade.TradeId, trade.Direction, currentPL, currentHourBoundary.Hour);

            // Fetch HOUR candles for MFE direction check
            using var scope = _serviceProvider.CreateScope();
            var marketDataService = scope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var indicatorService = scope.ServiceProvider.GetRequiredService<IIndicatorService>();
            var mlService = scope.ServiceProvider.GetRequiredService<MLPredictionService>();

            var fromDate = DateTime.UtcNow.AddDays(-60);
            var toDate = DateTime.UtcNow;
            var candles = await marketDataService.GetHistoricalCandlesAsync(trade.Instrument, "HOUR", fromDate, toDate);

            if (candles.Count < 50)
            {
                _logger.LogWarning("Not enough HOUR candles for reversal check on Trade {TradeId}", trade.TradeId);
                return false;
            }

            var latestCandle = candles.Last();

            // Calculate indicators for MFE model
            var ema9 = indicatorService.CalculateEMA(candles, 9);
            var ema21 = indicatorService.CalculateEMA(candles, 21);
            var ema50 = indicatorService.CalculateEMA(candles, 50);
            var rsi = indicatorService.CalculateRSI(candles, 14);
            var adx = indicatorService.CalculateADX(candles, 14);
            var atr = indicatorService.CalculateATR(candles, 14);
            var bb = indicatorService.CalculateBollingerBands(candles, 20, 2);
            var macd = indicatorService.CalculateMACD(candles, 12, 26, 9);

            var ts = latestCandle.Timestamp;

            if (!(ema9.ContainsKey(ts) && ema21.ContainsKey(ts) && ema50.ContainsKey(ts) &&
                  rsi.ContainsKey(ts) && adx.ContainsKey(ts) && atr.ContainsKey(ts) &&
                  bb.ContainsKey(ts) && macd.ContainsKey(ts)))
            {
                _logger.LogWarning("Missing indicators for hourly reversal check on Trade {TradeId}", trade.TradeId);
                return false;
            }

            var ema9Val = ema9[ts];
            var ema21Val = ema21[ts];
            var ema50Val = ema50[ts];
            var rsiVal = rsi[ts];
            var atrVal = atr[ts];
            var adxVal = adx[ts];
            var bbVal = bb[ts];
            var macdVal = macd[ts];

            decimal midPrice = (position.Market.Bid + position.Market.Offer) / 2m;
            decimal executionPrice = trade.Direction == "BUY" ? position.Market.Bid : position.Market.Offer;

            // Calculate volume SMA
            var last20Candles = candles.TakeLast(20).ToList();
            decimal volumeSma = last20Candles.Average(c => (decimal?)c.Volume) ?? 0m;

            // Log indicators being sent to MFE model
            _logger.LogInformation("   📈 MFE Model Input Indicators:");
            _logger.LogInformation("      Price: Mid={Mid:F4} | Bid={Bid:F4} | Offer={Offer:F4}",
                midPrice, position.Market.Bid, position.Market.Offer);
            _logger.LogInformation("      EMAs: EMA9={Ema9:F4} | EMA21={Ema21:F4} | EMA50={Ema50:F4}",
                ema9Val, ema21Val, ema50Val);
            _logger.LogInformation("      RSI={Rsi:F2} | ADX={Adx:F2} | ATR={Atr:F4}",
                rsiVal, adxVal, atrVal);
            _logger.LogInformation("      MACD={Macd:F4} | Signal={Signal:F4} | Hist={Hist:F4}",
                macdVal.MACD, macdVal.Signal, macdVal.Histogram);
            _logger.LogInformation("      BB: Upper={Upper:F4} | Lower={Lower:F4} | Width={Width:F4}",
                bbVal.Upper, bbVal.Lower, bbVal.Width);
            _logger.LogInformation("      Volume={Vol:F0} | VolumeSMA={VolSma:F0}",
                latestCandle.Volume ?? 0, volumeSma);

            // ═══════════════════════════════════════════════════════════
            // STEP 1: Call MFE H1 Model to get predicted direction
            // ═══════════════════════════════════════════════════════════
            var mfePrediction = await mlService.PredictMfeEntryAsync(
                midPrice,
                ema9Val, ema21Val, ema50Val, rsiVal, atrVal, adxVal,
                macdVal.MACD, macdVal.Signal, macdVal.Histogram,
                bbVal.Upper, bbVal.Lower, bbVal.Width,
                latestCandle.Volume, volumeSma, latestCandle.Timestamp
            );

            if (mfePrediction == null || !mfePrediction.Success)
            {
                _logger.LogWarning("   ❌ MFE Model FAILED for Trade {TradeId}", trade.TradeId);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                return false;
            }

            // Log MFE model results
            _logger.LogInformation("   🤖 MFE Model Results:");
            _logger.LogInformation("      Predicted Direction: {MfeDir} | Trade Direction: {TradeDir}",
                mfePrediction.Direction, trade.Direction);
            _logger.LogInformation("      Confidence: {Conf:P2} | Expected MFE: ${Mfe:F2} ({Ticks:F1} ticks)",
                mfePrediction.ConfidenceScore, mfePrediction.ExpectedMfeDollars, mfePrediction.ExpectedMfeTicks);

            // Check if MFE direction has FLIPPED (opposite to trade direction)
            bool mfeDirectionFlipped = mfePrediction.Direction != trade.Direction;
            _logger.LogInformation("      Direction Match: {Match} | Flipped: {Flipped}",
                mfePrediction.Direction == trade.Direction ? "YES ✅" : "NO ❌", mfeDirectionFlipped);

            // ═══════════════════════════════════════════════════════════
            // STEP 2: Call Reversal Model
            // ═══════════════════════════════════════════════════════════
            var tradeAge = DateTime.UtcNow - trade.EntryTime;
            var timeInMinutes = (int)tradeAge.TotalMinutes;

            decimal profitPct = trade.Direction == "BUY"
                ? ((midPrice - trade.EntryPrice) / trade.EntryPrice) * 100m
                : ((trade.EntryPrice - midPrice) / trade.EntryPrice) * 100m;

            decimal maxDrawdownMxn = await GetMaxDrawdownForTradeAsync(trade.TradeId, currentPL);
            decimal maxDrawdownPct = trade.EntryPrice > 0 && trade.Size > 0
                ? (maxDrawdownMxn / (trade.EntryPrice * trade.Size)) * 100m
                : 0m;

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
                    max_drawdown_pct = (float)maxDrawdownPct,
                    time_in_trade_minutes = timeInMinutes,
                    entry_price = (float)trade.EntryPrice,
                    direction = trade.Direction == "BUY" ? 1 : -1
                }
            };

            var reversalPrediction = await mlService.PredictReversalAsync(reversalRequest);

            if (reversalPrediction == null || !reversalPrediction.Success)
            {
                _logger.LogWarning("   ❌ Reversal Model FAILED for Trade {TradeId}", trade.TradeId);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");
                return false;
            }

            // Log Reversal model results
            _logger.LogInformation("   🔮 Reversal Model Results:");
            _logger.LogInformation("      Reversal Probability: {RevProb:P2} | Threshold: {Thresh:P0}",
                reversalPrediction.ProbabilityReversal, _configuration.GetValue<decimal>("PositionMonitor:ReversalThreshold", 0.50m));

            // ═══════════════════════════════════════════════════════════
            // DECISION LOGIC (MFE flip is primary signal):
            // 1. IF MFE direction flipped → Close immediately (hourly trend changed)
            // 2. ELSE IF reversal probability >= threshold → Close with warning
            // 3. ELSE → Continue with dynamic trailing stop
            // ═══════════════════════════════════════════════════════════
            var reversalThreshold = _configuration.GetValue<decimal>("PositionMonitor:ReversalThreshold", 0.50m);
            bool reversalSignal = reversalPrediction.ProbabilityReversal >= reversalThreshold;

            // Log decision factors
            _logger.LogInformation("   📋 Decision Factors:");
            _logger.LogInformation("      MFE Direction Flipped: {Flipped} | Reversal Signal: {RevSignal}",
                mfeDirectionFlipped, reversalPrediction.ProbabilityReversal >= reversalThreshold);

            if (mfeDirectionFlipped)
            {
                // PRIMARY SIGNAL: MFE direction has flipped - hourly trend changed
                string exitReason = $"mfe_direction_flip_{mfePrediction.Direction}_rev_{reversalPrediction.ProbabilityReversal:F2}";

                _logger.LogWarning("   🔴 DECISION: EXIT (MFE FLIP)");
                _logger.LogWarning("      MFE now favors {MfeDir} (opposite to trade {TradeDir}) → CLOSING",
                    mfePrediction.Direction, trade.Direction);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");

                await ClosePositionAsync(trade, position, currentPL, executionPrice, exitReason, capitalComService);
                return true;
            }
            else if (reversalSignal)
            {
                // WARNING ONLY: Reversal probability high but MFE hasn't confirmed - don't close, just log
                _logger.LogWarning("   🟡 DECISION: HOLD (WARNING)");
                _logger.LogWarning("      Reversal signal high ({RevProb:P2}) but MFE still {MfeDir} → WATCHING",
                    reversalPrediction.ProbabilityReversal, mfePrediction.Direction);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");

                return false; // Don't close, just warn
            }
            else
            {
                // HOLD: No exit signals, continue with dynamic trailing stop
                _logger.LogInformation("   ✅ DECISION: HOLD");
                _logger.LogInformation("      MFE confirms {MfeDir} | Reversal {RevProb:P2} < {Thresh:P0} → CONTINUE",
                    mfePrediction.Direction, reversalPrediction.ProbabilityReversal, reversalThreshold);
                _logger.LogInformation("═══════════════════════════════════════════════════════════════════════════════");

                return false;
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in CheckHourlyReversalAsync for Trade {TradeId}", trade.TradeId);
            return false;
        }
    }

    // ═══════════════════════════════════════════════════════════════════════════
    // DCA (Dollar Cost Averaging) Methods
    // ═══════════════════════════════════════════════════════════════════════════

    /// <summary>
    /// Process a DCA group as a unit. Returns (groupPL, wasGroupClosed).
    /// </summary>
    private async Task<(decimal groupPL, bool closed, List<MonitorPosition> positions)> ProcessDcaGroupAsync(
        DcaGroup group,
        List<OpenTradeRecord> groupTrades,
        CapitalComService capitalComService)
    {
        // Get current positions and compute group-level metrics
        decimal groupPL = 0m;
        decimal currentPrice = 0m;
        var positionsByTrade = new Dictionary<long, Core.DTOs.Position>();
        var dcaMonitorPositions = new List<MonitorPosition>();

        foreach (var trade in groupTrades)
        {
            var position = await capitalComService.GetPositionByDealIdAsync(trade.CapitalDealId);
            if (position == null)
            {
                _logger.LogWarning("[DCA] ORPHAN: Trade #{TradeId} in group #{GroupId} not found on Capital.com",
                    trade.TradeId, group.GroupId);
                await HandleOrphanTradeAsync(trade, capitalComService);
                continue;
            }
            positionsByTrade[trade.TradeId] = position;
            decimal tradePL = position.Upl ?? 0m;
            groupPL += tradePL;
            // Use exit price (bid for BUY, offer for SELL) from latest position
            currentPrice = trade.Direction == "BUY" ? position.Market.Bid : position.Market.Offer;

            // Build MonitorPosition for this DCA trade
            var rPerUnitTrade = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{trade.Instrument}:RPerUnit", 1.5m);
            decimal rValue = trade.Size * rPerUnitTrade;
            decimal currentR = rValue > 0 ? tradePL / rValue : 0;
            var now = DateTime.UtcNow;
            var duration = (now - trade.EntryTime).TotalMinutes;
            string durationStr = duration < 60
                ? $"{(int)duration}m"
                : duration < 1440
                    ? $"{(int)(duration / 60)}h {(int)(duration % 60)}m"
                    : $"{(int)(duration / 1440)}d {(int)((duration % 1440) / 60)}h";

            string model = ResolveModelDisplayName(trade);

            var instSection = $"PositionMonitor:InstrumentConfig:{trade.Instrument}";
            var instTier1R = _configuration.GetValue<decimal?>($"{instSection}:Tier1ThresholdR")
                ?? _configuration.GetValue<decimal>("PositionMonitor:DynamicStopLoss:Tier1:ThresholdR", 0.23m);
            var instExitMode = _configuration.GetValue<string>($"{instSection}:ExitMode") ?? "DynamicStop";
            var instTakeProfitR = _configuration.GetValue<decimal?>($"{instSection}:TakeProfitR");

            dcaMonitorPositions.Add(new MonitorPosition
            {
                TradeId = trade.TradeId,
                Instrument = trade.Instrument,
                Direction = trade.Direction,
                Model = $"DCA {model}",
                EntryPrice = trade.EntryPrice,
                CurrentPrice = currentPrice,
                CurrentPL = tradePL,
                RValue = rValue,
                CurrentR = currentR,
                Tier = 0,
                MaxProfit = 0,
                ProtectedProfit = 0,
                StopLevel = group.HardStopPrice,
                Size = trade.Size,
                Duration = durationStr,
                EntryTime = trade.EntryTime,
                Tier1ThresholdR = instTier1R,
                ExitMode = instExitMode,
                TakeProfitR = instTakeProfitR,
                DcaGroupId = group.GroupId,
                DcaEntriesFilled = group.EntriesFilled,
                DcaMaxEntries = group.MaxEntries,
                DcaStatus = group.GroupStatus
            });
        }

        if (positionsByTrade.Count == 0)
        {
            _logger.LogWarning("[DCA] Group #{GroupId} has no valid positions, marking CLOSED", group.GroupId);
            await CloseDcaGroupInDbAsync(group.GroupId, "no_valid_positions", 0m);
            return (0m, true, new List<MonitorPosition>());
        }

        // Calculate R in MXN for the group
        var rPerUnit = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{group.Instrument}:RPerUnit", 1.5m);
        decimal R_mxn_total = group.TotalSize * rPerUnit;

        // ═══════════════════════════════════════════════════════════
        // PRIORITY 1: HARD STOP — PRICE-BASED (not P/L)
        // ═══════════════════════════════════════════════════════════
        bool hardStopHit = group.Direction == "BUY"
            ? currentPrice <= group.HardStopPrice
            : currentPrice >= group.HardStopPrice;

        if (hardStopHit)
        {
            _logger.LogWarning("[DCA] 🚨 HARD STOP: Group #{GroupId} {Dir} {Instrument} | Price {Price:F4} hit stop {Stop:F4} | P/L: ${PL:F2} | Entries: {Filled}/{Max}",
                group.GroupId, group.Direction, group.Instrument, currentPrice, group.HardStopPrice, groupPL, group.EntriesFilled, group.MaxEntries);
            await CloseAllDcaPositionsAsync(group, groupTrades, positionsByTrade, "hard_stop", capitalComService);
            return (groupPL, true, dcaMonitorPositions);
        }

        // Calculate proximity metrics
        decimal priceDistToStop = group.Direction == "BUY"
            ? currentPrice - group.HardStopPrice
            : group.HardStopPrice - currentPrice;
        decimal stopProximityR = group.InitialAtr > 0 ? priceDistToStop / group.InitialAtr : 0;

        // Calculate price drop from Entry 1 in R units
        decimal priceDrop = group.Direction == "BUY"
            ? (group.Entry1Price ?? group.AvgEntryPrice) - currentPrice
            : currentPrice - (group.Entry1Price ?? group.AvgEntryPrice);
        decimal currentDropR = group.InitialAtr > 0 ? priceDrop / group.InitialAtr : 0;

        // Populate DCA fields for SSE broadcast
        var hardStopRConfig = _configuration.GetValue<decimal>("DCA:HardStopR", 1.5m);
        decimal? nextTriggerRValue = null;
        if (group.GroupStatus == "BUILDING")
        {
            var e2R = _configuration.GetValue<decimal>("DCA:Entry2TriggerR", 0.5m);
            var e3R = _configuration.GetValue<decimal>("DCA:Entry3TriggerR", 1.0m);
            if (group.EntriesFilled == 1 && !group.Entry2Triggered) nextTriggerRValue = e2R;
            else if (group.EntriesFilled == 2 && !group.Entry3Triggered) nextTriggerRValue = e3R;
        }
        foreach (var pos in dcaMonitorPositions)
        {
            pos.DcaDropR = Math.Max(0, currentDropR);
            pos.DcaNextTriggerR = nextTriggerRValue;
            pos.DcaHardStopR = hardStopRConfig;
            pos.DcaStopProximityR = Math.Max(0, stopProximityR);
        }

        if (group.GroupStatus == "BUILDING")
        {
            // Determine next entry target
            var entry2TriggerR = _configuration.GetValue<decimal>("DCA:Entry2TriggerR", 0.5m);
            var entry3TriggerR = _configuration.GetValue<decimal>("DCA:Entry3TriggerR", 1.0m);
            string nextEntry;
            decimal nextTriggerR;
            decimal pctToNext;

            if (group.EntriesFilled == 1 && !group.Entry2Triggered)
            {
                nextTriggerR = entry2TriggerR;
                pctToNext = nextTriggerR > 0 ? Math.Min(currentDropR / nextTriggerR * 100, 999) : 0;
                nextEntry = $"Entry2: {currentDropR:F2}R / {nextTriggerR:F1}R ({pctToNext:F0}%)";
            }
            else if (group.EntriesFilled == 2 && !group.Entry3Triggered)
            {
                nextTriggerR = entry3TriggerR;
                pctToNext = nextTriggerR > 0 ? Math.Min(currentDropR / nextTriggerR * 100, 999) : 0;
                nextEntry = $"Entry3: {currentDropR:F2}R / {nextTriggerR:F1}R ({pctToNext:F0}%)";
            }
            else
            {
                nextEntry = "all triggered";
            }

            _logger.LogInformation("[DCA] Group #{GroupId} BUILDING | Price: {Price:F4} | Entry1: {E1:F4} | Drop: {Drop:F2}R | Next: {Next} | Stop: {Stop:F4} ({StopR:F2}R away) | P/L: ${PL:F2} | Entries: {Filled}/{Max}",
                group.GroupId, currentPrice, group.Entry1Price ?? group.AvgEntryPrice, currentDropR, nextEntry, group.HardStopPrice, stopProximityR, groupPL, group.EntriesFilled, group.MaxEntries);

            var (buildPL, buildClosed) = await ProcessBuildingPhaseAsync(group, groupTrades, positionsByTrade, groupPL, currentPrice, R_mxn_total, capitalComService);
            EnrichDcaMonitorPositions(dcaMonitorPositions, group);
            return (buildPL, buildClosed, dcaMonitorPositions);
        }
        else // ACTIVE
        {
            _logger.LogInformation("[DCA] Group #{GroupId} ACTIVE | Price: {Price:F4} | Avg: {Avg:F4} | Stop: {Stop:F4} ({StopR:F2}R away) | P/L: ${PL:F2} | Entries: {Filled}/{Max}",
                group.GroupId, currentPrice, group.AvgEntryPrice, group.HardStopPrice, stopProximityR, groupPL, group.EntriesFilled, group.MaxEntries);

            var (activePL, activeClosed) = await ProcessActivePhaseAsync(group, groupTrades, positionsByTrade, groupPL, currentPrice, R_mxn_total, capitalComService);
            EnrichDcaMonitorPositions(dcaMonitorPositions, group);
            return (activePL, activeClosed, dcaMonitorPositions);
        }
    }

    /// <summary>
    /// Enrich DCA monitor positions with tracking data (tier, maxProfit, protectedProfit, stopLevel)
    /// after the active/building phase has updated the dictionaries.
    /// </summary>
    private void EnrichDcaMonitorPositions(List<MonitorPosition> positions, DcaGroup group)
    {
        long groupTrackingId = -group.GroupId;
        int tier = _dynamicStopTiers.TryGetValue(groupTrackingId, out var t) ? t : 0;
        decimal maxProfit = _maxProfitPerTrade.TryGetValue(groupTrackingId, out var mp) ? mp : 0;
        decimal stopLevel = _lastStopLevel.TryGetValue(groupTrackingId, out var sl) ? sl : group.HardStopPrice;
        decimal protectedProfit = _dcaProtectedProfit.TryGetValue(groupTrackingId, out var pp) ? pp : 0;

        foreach (var pos in positions)
        {
            pos.Tier = tier;
            pos.MaxProfit = maxProfit;
            pos.ProtectedProfit = protectedProfit;
            pos.StopLevel = stopLevel;
        }
    }

    /// <summary>
    /// BUILDING phase: check entry triggers, early profit cancel, MFE flip
    /// </summary>
    private async Task<(decimal groupPL, bool closed)> ProcessBuildingPhaseAsync(
        DcaGroup group,
        List<OpenTradeRecord> groupTrades,
        Dictionary<long, Core.DTOs.Position> positionsByTrade,
        decimal groupPL,
        decimal currentPrice,
        decimal R_mxn_total,
        CapitalComService capitalComService)
    {
        var now = DateTime.UtcNow;

        // ═══════════════════════════════════════════════════════════
        // EARLY PROFIT CHECK: if group is profitable enough, go ACTIVE
        // ═══════════════════════════════════════════════════════════
        var earlyProfitCancelR = _configuration.GetValue<decimal>("DCA:EarlyProfitCancelR", 0.3m);
        decimal earlyProfitThreshold = earlyProfitCancelR * R_mxn_total;

        if (groupPL >= earlyProfitThreshold)
        {
            _logger.LogInformation("[DCA] Group #{GroupId} EARLY PROFIT → ACTIVE: P/L ${PL:F2} >= ${Threshold:F2} ({R:F1}R) | Cancelling remaining entries",
                group.GroupId, groupPL, earlyProfitThreshold, earlyProfitCancelR);

            using var conn = new SqlConnection(_connectionString);
            await conn.ExecuteAsync(
                "UPDATE dca_groups SET group_status = 'ACTIVE' WHERE group_id = @GroupId",
                new { GroupId = group.GroupId });

            return (groupPL, false); // Not closed, just transitioned
        }

        // ═══════════════════════════════════════════════════════════
        // TIME-BASED EARLY EXIT: if group is profitable and stale, take profit
        // 2+ hours since E1, group profitable, no new entry in last hour
        // ═══════════════════════════════════════════════════════════
        if (groupPL > 0 && group.EntriesFilled >= 1)
        {
            var e1Trade = groupTrades.FirstOrDefault(t => t.DcaEntryNumber == 1);
            if (e1Trade != null)
            {
                double hoursSinceE1 = (now - e1Trade.EntryTime).TotalHours;
                var lastEntry = groupTrades.OrderByDescending(t => t.EntryTime).First();
                double hoursSinceLastEntry = (now - lastEntry.EntryTime).TotalHours;

                if (hoursSinceE1 >= 2 && hoursSinceLastEntry >= 1)
                {
                    _logger.LogWarning("[DCA] Group #{GroupId} ⏰ TIME-BASED EARLY EXIT: {Hours:F1}h since E1, group profitable P/L ${PL:F2} | Closing all",
                        group.GroupId, hoursSinceE1, groupPL);
                    await CloseAllDcaPositionsAsync(group, groupTrades, positionsByTrade, "time_based_early_exit", capitalComService);
                    return (groupPL, true);
                }
            }
        }

        // ═══════════════════════════════════════════════════════════
        // ENTRY TRIGGERS: check if price has dropped enough for entries 2/3
        // ═══════════════════════════════════════════════════════════
        var minTimeBetweenMinutes = _configuration.GetValue<int>("DCA:MinTimeBetweenEntriesMinutes", 5);

        // Calculate price drop from Entry 1 price in R units
        decimal priceDrop = group.Direction == "BUY"
            ? (group.Entry1Price ?? group.AvgEntryPrice) - currentPrice
            : currentPrice - (group.Entry1Price ?? group.AvgEntryPrice);
        decimal priceDropR = group.InitialAtr > 0 ? priceDrop / group.InitialAtr : 0;

        // ENTRY 2 TRIGGER
        var entry2TriggerR = _configuration.GetValue<decimal>("DCA:Entry2TriggerR", 0.5m);
        if (group.EntriesFilled == 1 && !group.Entry2Triggered && priceDropR >= entry2TriggerR)
        {
            // Minimum time guard
            var timeSinceGroup = (now - group.CreatedAt).TotalMinutes;
            if (timeSinceGroup < minTimeBetweenMinutes)
            {
                _logger.LogInformation("[DCA] Group #{GroupId} Entry 2 trigger met ({DropR:F2}R) but min time guard: {Elapsed:F1}min < {Min}min",
                    group.GroupId, priceDropR, timeSinceGroup, minTimeBetweenMinutes);
            }
            else
            {
                _logger.LogInformation("[DCA] Group #{GroupId} ENTRY 2 TRIGGERED: price dropped {DropR:F2}R (trigger: {Trigger:F1}R)",
                    group.GroupId, priceDropR, entry2TriggerR);
                var sizeSplit = _configuration.GetSection("DCA:SizeSplitPct").Get<int[]>() ?? new[] { 40, 30, 30 };
                await PlaceDcaEntryAsync(group, 2, sizeSplit[1], currentPrice, capitalComService);
            }
        }

        // ENTRY 3 TRIGGER
        var entry3TriggerR = _configuration.GetValue<decimal>("DCA:Entry3TriggerR", 1.0m);
        if (group.EntriesFilled == 2 && !group.Entry3Triggered && priceDropR >= entry3TriggerR)
        {
            // Minimum time guard (from Entry 2 fill time)
            var timeSinceEntry2 = group.Entry2FilledAt.HasValue
                ? (now - group.Entry2FilledAt.Value).TotalMinutes
                : double.MaxValue;

            if (timeSinceEntry2 < minTimeBetweenMinutes)
            {
                _logger.LogInformation("[DCA] Group #{GroupId} Entry 3 trigger met ({DropR:F2}R) but min time guard: {Elapsed:F1}min < {Min}min",
                    group.GroupId, priceDropR, timeSinceEntry2, minTimeBetweenMinutes);
            }
            else
            {
                _logger.LogInformation("[DCA] Group #{GroupId} ENTRY 3 TRIGGERED: price dropped {DropR:F2}R (trigger: {Trigger:F1}R)",
                    group.GroupId, priceDropR, entry3TriggerR);
                var sizeSplit = _configuration.GetSection("DCA:SizeSplitPct").Get<int[]>() ?? new[] { 40, 30, 30 };
                await PlaceDcaEntryAsync(group, 3, sizeSplit[2], currentPrice, capitalComService);

                // Max entries reached → transition to ACTIVE
                _logger.LogInformation("[DCA] Group #{GroupId} ALL ENTRIES FILLED → ACTIVE", group.GroupId);
                using var conn = new SqlConnection(_connectionString);
                await conn.ExecuteAsync(
                    "UPDATE dca_groups SET group_status = 'ACTIVE' WHERE group_id = @GroupId",
                    new { GroupId = group.GroupId });
            }
        }

        return (groupPL, false);
    }

    /// <summary>
    /// ACTIVE phase: group-level profit protection and reversal checks
    /// </summary>
    private async Task<(decimal groupPL, bool closed)> ProcessActivePhaseAsync(
        DcaGroup group,
        List<OpenTradeRecord> groupTrades,
        Dictionary<long, Core.DTOs.Position> positionsByTrade,
        decimal groupPL,
        decimal currentPrice,
        decimal R_mxn_total,
        CapitalComService capitalComService)
    {
        // ═══════════════════════════════════════════════════════════
        // FIXED TAKE PROFIT — close all when group P/L >= TakeProfitR × R
        // ═══════════════════════════════════════════════════════════
        var instrumentSection = $"PositionMonitor:InstrumentConfig:{group.Instrument}";
        var exitMode = _configuration.GetValue<string>($"{instrumentSection}:ExitMode") ?? "DynamicStop";

        if (exitMode == "FixedTP" && groupPL > 0)
        {
            var takeProfitR = _configuration.GetValue<decimal>($"{instrumentSection}:TakeProfitR", 0.50m);
            decimal takeProfitAmount = takeProfitR * R_mxn_total;

            if (groupPL >= takeProfitAmount)
            {
                _logger.LogInformation("[DCA] Group #{GroupId} 🎯 FIXED TP HIT: P/L ${PL:F2} >= ${Target:F2} ({TPR:F2}R) | Closing all {Count} entries",
                    group.GroupId, groupPL, takeProfitAmount, takeProfitR, groupTrades.Count);
                await CloseAllDcaPositionsAsync(group, groupTrades, positionsByTrade, $"fixed_tp_hit_{takeProfitR:F2}R", capitalComService);
                return (groupPL, true);
            }

            // Time-based STUCK exit for FixedTP groups — close only when the trade is
            // not working (small positive P/L, sitting too long). If P/L is ≥30% of TP,
            // the trade is making real progress — let it run for the full TP.
            // Rule (inverted 2026-05-12): close if 3h+ since E1, ≥1h since last entry,
            // AND 0 < P/L < 30% of TP target.
            {
                var e1Trade = groupTrades.FirstOrDefault(t => t.DcaEntryNumber == 1);
                if (e1Trade != null)
                {
                    var now = DateTime.UtcNow;
                    double hoursSinceE1 = (now - e1Trade.EntryTime).TotalHours;
                    var lastEntry = groupTrades.OrderByDescending(t => t.EntryTime).First();
                    double hoursSinceLastEntry = (now - lastEntry.EntryTime).TotalHours;
                    decimal stuckThreshold = 0.30m * takeProfitAmount;

                    if (hoursSinceE1 >= 3
                        && hoursSinceLastEntry >= 1
                        && groupPL > 0
                        && groupPL < stuckThreshold)
                    {
                        _logger.LogWarning("[DCA] Group #{GroupId} ⏰ TIME-BASED STUCK EXIT: {Hours:F1}h since E1, P/L ${PL:F2} < 30%% of TP ${MinPL:F2} (full TP ${TP:F2}) — trade not progressing, closing all",
                            group.GroupId, hoursSinceE1, groupPL, stuckThreshold, takeProfitAmount);
                        await CloseAllDcaPositionsAsync(group, groupTrades, positionsByTrade, "time_based_stuck_exit", capitalComService);
                        return (groupPL, true);
                    }
                }
            }

            // Log progress toward TP
            decimal pctToTP = groupPL / takeProfitAmount * 100;
            if (pctToTP >= 50)
            {
                _logger.LogInformation("[DCA] Group #{GroupId} TP progress: ${PL:F2} / ${Target:F2} ({Pct:F0}%)",
                    group.GroupId, groupPL, takeProfitAmount, pctToTP);
            }

            return (groupPL, false);
        }

        // ═══════════════════════════════════════════════════════════
        // TIME-BASED STUCK EXIT (ACTIVE phase) — close ONLY if trade is not progressing.
        // Rule (inverted 2026-05-12): close if 3h+ since E1, ≥1h since last entry,
        // AND 0 < P/L < 30% of TP target. If ≥30%, the trade is working — let it run.
        // ═══════════════════════════════════════════════════════════
        {
            var takeProfitR_active = _configuration.GetValue<decimal>($"{instrumentSection}:TakeProfitR", 0.50m);
            decimal takeProfitAmount_active = takeProfitR_active * R_mxn_total;
            decimal stuckThreshold_active = 0.30m * takeProfitAmount_active;

            if (groupPL > 0 && groupPL < stuckThreshold_active)
            {
                var e1Trade = groupTrades.FirstOrDefault(t => t.DcaEntryNumber == 1);
                if (e1Trade != null)
                {
                    var now = DateTime.UtcNow;
                    double hoursSinceE1 = (now - e1Trade.EntryTime).TotalHours;
                    var lastEntry = groupTrades.OrderByDescending(t => t.EntryTime).First();
                    double hoursSinceLastEntry = (now - lastEntry.EntryTime).TotalHours;

                    if (hoursSinceE1 >= 3 && hoursSinceLastEntry >= 1)
                    {
                        _logger.LogWarning("[DCA] Group #{GroupId} ⏰ TIME-BASED STUCK EXIT (ACTIVE): {Hours:F1}h since E1, P/L ${PL:F2} < 30%% of TP ${MinPL:F2} (full TP ${TP:F2}) — trade not progressing, closing all",
                            group.GroupId, hoursSinceE1, groupPL, stuckThreshold_active, takeProfitAmount_active);
                        await CloseAllDcaPositionsAsync(group, groupTrades, positionsByTrade, "time_based_stuck_exit", capitalComService);
                        return (groupPL, true);
                    }
                }
            }
        }

        // ═══════════════════════════════════════════════════════════
        // PROFIT DECAY PROTECTION — close if P/L drops below 60% of peak
        // Catches reversals early before they wipe out all gains
        // ═══════════════════════════════════════════════════════════
        if (group.GroupStatus == "ACTIVE")
        {
            long profitTrackingId = -group.GroupId;
            if (!_maxProfitPerTrade.ContainsKey(profitTrackingId))
                _maxProfitPerTrade[profitTrackingId] = 0m;
            if (groupPL > _maxProfitPerTrade[profitTrackingId])
                _maxProfitPerTrade[profitTrackingId] = groupPL;

            decimal peakGroupPL = _maxProfitPerTrade[profitTrackingId];

            // Only activate after peak > $20 (meaningful profit, not noise)
            if (peakGroupPL > 20m)
            {
                decimal decayThreshold = peakGroupPL * 0.60m; // 60% of peak
                if (groupPL < decayThreshold && groupPL > 0)
                {
                    _logger.LogWarning("[DCA] Group #{GroupId} 📉 PROFIT DECAY: P/L ${Current:F2} < 60% of peak ${Peak:F2} (floor=${Floor:F2}) | Closing all",
                        group.GroupId, groupPL, peakGroupPL, decayThreshold);
                    await CloseAllDcaPositionsAsync(group, groupTrades, positionsByTrade, "profit_decay_protection", capitalComService);
                    return (groupPL, true);
                }
            }
        }

        // ═══════════════════════════════════════════════════════════
        // GROUP-LEVEL DYNAMIC PROFIT PROTECTION (Tier 1 / Tier 2)
        // Converts protected P/L to a stop PRICE and places it on Capital.com
        // ═══════════════════════════════════════════════════════════
        if (groupPL > 0)
        {
            var config = _configuration.GetSection("PositionMonitor:DynamicStopLoss");
            var dynamicStopEnabled = config.GetValue<bool>("Enabled", true);

            if (dynamicStopEnabled)
            {
                // Per-instrument tier overrides (fall back to global config)
                var tier1R = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier1ThresholdR")
                    ?? config.GetValue<decimal>("Tier1:ThresholdR", 0.23m);
                var tier1ProtectedR = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier1ProtectedProfitR")
                    ?? config.GetValue<decimal>("Tier1:ProtectedProfitR", 0.13m);
                var tier2IncrementR = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier2IncrementR")
                    ?? config.GetValue<decimal>("Tier2:IncrementR", 0.20m);
                var tier2StopIncrementR = _configuration.GetValue<decimal?>($"{instrumentSection}:Tier2StopIncrementR")
                    ?? config.GetValue<decimal>("Tier2:StopIncrementR", 0.10m);

                decimal tier1Threshold = tier1R * R_mxn_total;
                decimal tier1ProtectedProfit = tier1ProtectedR * R_mxn_total;

                // Use a synthetic trade ID for group-level tracking (negative to avoid conflicts)
                long groupTrackingId = -group.GroupId;

                if (!_dynamicStopTiers.ContainsKey(groupTrackingId))
                {
                    _dynamicStopTiers[groupTrackingId] = 0;
                    _maxProfitPerTrade[groupTrackingId] = 0m;
                }

                if (groupPL > _maxProfitPerTrade[groupTrackingId])
                    _maxProfitPerTrade[groupTrackingId] = groupPL;

                var currentTier = _dynamicStopTiers[groupTrackingId];
                var maxProfit = _maxProfitPerTrade[groupTrackingId];

                decimal protectedProfit = 0m;
                bool shouldUpdateStops = false;
                string tierLabel = "";

                // Tier 2: incremental
                if (maxProfit >= tier1Threshold && currentTier >= 1)
                {
                    decimal profitAboveThreshold = maxProfit - tier1Threshold;
                    int incrementNumber = (int)Math.Floor(profitAboveThreshold / (tier2IncrementR * R_mxn_total));
                    decimal tier2ProtectedProfit = tier1ProtectedProfit + (incrementNumber * tier2StopIncrementR * R_mxn_total);
                    protectedProfit = tier2ProtectedProfit;

                    if (_dynamicStopTiers[groupTrackingId] < 2)
                    {
                        _dynamicStopTiers[groupTrackingId] = 2;
                        shouldUpdateStops = true;
                        tierLabel = "Tier 2";
                        _logger.LogInformation("[DCA] Group #{GroupId} DYNAMIC STOP Tier 2: Max P/L ${Max:F2} | Protecting ${Protected:F2}",
                            group.GroupId, maxProfit, tier2ProtectedProfit);
                    }
                    // Check if increment changed (new higher tier2ProtectedProfit)
                    else if (!_dcaLastProtectedAmount.ContainsKey(groupTrackingId) || tier2ProtectedProfit != _dcaLastProtectedAmount[groupTrackingId])
                    {
                        shouldUpdateStops = true;
                        tierLabel = "Tier 2 update";
                    }
                }
                // Tier 1: initial lock
                else if (groupPL >= tier1Threshold && currentTier < 1)
                {
                    _dynamicStopTiers[groupTrackingId] = 1;
                    protectedProfit = tier1ProtectedProfit;
                    shouldUpdateStops = true;
                    tierLabel = "Tier 1";
                    _logger.LogInformation("[DCA] Group #{GroupId} DYNAMIC STOP Tier 1 ACTIVATED: P/L ${PL:F2} >= ${Threshold:F2} | Protecting ${Protected:F2}",
                        group.GroupId, groupPL, tier1Threshold, tier1ProtectedProfit);
                }

                // Place/update stop on Capital.com for each position
                if (shouldUpdateStops && protectedProfit > 0 && group.TotalSize > 0)
                {
                    var pointValue = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{group.Instrument}:PointValue", 18.5m);
                    // Convert group protected P/L to price offset from avg entry
                    decimal priceOffset = protectedProfit / (group.TotalSize * pointValue);
                    // Calculate the stop price: for BUY, stop below entry; for SELL, stop above entry
                    decimal stopPrice = group.Direction == "BUY"
                        ? group.AvgEntryPrice + priceOffset
                        : group.AvgEntryPrice - priceOffset;

                    _logger.LogInformation("[DCA] Group #{GroupId} {Tier}: Placing stop on Capital.com @ {StopPrice:F4} (protecting ${Protected:F2}) on {Count} positions",
                        group.GroupId, tierLabel, stopPrice, protectedProfit, groupTrades.Count);

                    foreach (var trade in groupTrades)
                    {
                        if (positionsByTrade.ContainsKey(trade.TradeId))
                        {
                            try
                            {
                                await capitalComService.UpdatePositionWithStopLevelAsync(trade.CapitalDealId, stopPrice);
                                _logger.LogInformation("[DCA] Group #{GroupId} Stop placed on Trade #{TradeId} (dealId={DealId}) @ {Stop:F4}",
                                    group.GroupId, trade.TradeId, trade.CapitalDealId, stopPrice);
                            }
                            catch (Exception ex)
                            {
                                _logger.LogError(ex, "[DCA] Group #{GroupId} Failed to place stop on Trade #{TradeId}", group.GroupId, trade.TradeId);
                            }
                        }
                    }

                    _lastStopLevel[groupTrackingId] = stopPrice; // Store actual stop price for monitor display
                    _dcaProtectedProfit[groupTrackingId] = protectedProfit; // Store protected P/L for monitor display
                    _dcaLastProtectedAmount[groupTrackingId] = protectedProfit; // Track by protected P/L to detect changes
                }
            }
        }

        return (groupPL, false);
    }

    /// <summary>
    /// Place a DCA entry (Entry 2 or Entry 3) on Capital.com
    /// </summary>
    private async Task PlaceDcaEntryAsync(
        DcaGroup group,
        int entryNumber,
        int sizePct,
        decimal currentPrice,
        CapitalComService capitalComService)
    {
        try
        {
            // Resolve total position size from E1's actual placed size — the ground truth
            // for what base THIS group was opened with, regardless of whether E1 came from
            // H1MfeMl, EventEntry, the manual UI, the discovery scout, or a future strategy.
            // Eliminates the Gasbert-config-drift bug that affected H1MfeMl (fixed 2026-05-04)
            // and now manual trades (2026-05-12 — group 1199 placed E1=1200 but E2/E3 fell
            // back to Gasbert's 1500 base producing E2=450, E3=750 instead of 1800/3000).
            var sizeSplit = _configuration.GetSection("DCA:SizeSplitPct").Get<int[]>() ?? new[] { 20, 30, 50 };
            int e1Pct = sizeSplit.Length > 0 ? sizeSplit[0] : 20;

            decimal fullPositionSize = 0;
            if (group.Entry1Size.HasValue && group.Entry1Size.Value > 0 && e1Pct > 0)
            {
                fullPositionSize = group.Entry1Size.Value * 100m / e1Pct;
                _logger.LogInformation("[DCA] Group #{GroupId} fullPositionSize={Full} derived from E1 size {E1Size} ({E1Pct}%)",
                    group.GroupId, fullPositionSize, group.Entry1Size.Value, e1Pct);
            }
            else
            {
                // Fallback: legacy owner-timeframe lookup if E1.Size is somehow missing.
                _logger.LogWarning("[DCA] Group #{GroupId} E1.Size missing — falling back to config lookup", group.GroupId);
                string? ownerTimeframe = null;
                if (group.Entry1TradeId.HasValue)
                {
                    using var ownerConn = new SqlConnection(_connectionString);
                    await ownerConn.OpenAsync();
                    ownerTimeframe = await ownerConn.ExecuteScalarAsync<string?>(
                        "SELECT timeframe FROM trades WHERE trade_id = @Id",
                        new { Id = group.Entry1TradeId.Value });
                }
                if (ownerTimeframe == "HOUR_MFE_ML")
                {
                    var accounts = _configuration.GetSection("TradingSystem:H1MfeMlAccounts").Get<List<H1MfeMlTargetAccount>>() ?? new();
                    var account = accounts.FirstOrDefault(a => a.AccountId == group.AccountId);
                    if (account != null) fullPositionSize = account.PositionSize;
                }
                else
                {
                    fullPositionSize = FindEventEntryPositionSize(group.Instrument);
                    if (fullPositionSize <= 0)
                    {
                        var accounts = _configuration.GetSection("TradingSystem:H1MfeMlAccounts").Get<List<H1MfeMlTargetAccount>>() ?? new();
                        var account = accounts.FirstOrDefault(a => a.AccountId == group.AccountId);
                        if (account != null) fullPositionSize = account.PositionSize;
                    }
                }
            }

            if (fullPositionSize <= 0)
            {
                _logger.LogError("[DCA] Cannot determine position size for group #{GroupId} ({Instrument}, account {AccountId})",
                    group.GroupId, group.Instrument, group.AccountId);
                return;
            }

            // For fractional sizes (e.g., 0.08 US100), round to 2 decimals; for integer sizes, floor
            decimal entrySize = fullPositionSize >= 1
                ? Math.Floor(fullPositionSize * sizePct / 100m)
                : Math.Round(fullPositionSize * sizePct / 100m, 2);
            if (entrySize <= 0) entrySize = fullPositionSize; // Fallback

            _logger.LogInformation("[DCA] Placing Entry {EntryNum} for group #{GroupId}: {Dir} {Instrument} size={Size} ({Pct}%)",
                entryNumber, group.GroupId, group.Direction, group.Instrument, entrySize, sizePct);

            // Place position on Capital.com
            var response = await capitalComService.CreatePositionAsync(
                group.Instrument, group.Direction, entrySize, stopLevel: null, profitLevel: null);

            if (response.DealReference == null)
            {
                _logger.LogError("[DCA] Failed to place Entry {EntryNum} for group #{GroupId}", entryNumber, group.GroupId);
                return;
            }

            await Task.Delay(2000);
            var confirmation = await capitalComService.GetDealConfirmationAsync(response.DealReference);

            if (confirmation.DealStatus != "ACCEPTED")
            {
                _logger.LogError("[DCA] Entry {EntryNum} REJECTED for group #{GroupId}: {Status}",
                    entryNumber, group.GroupId, confirmation.DealStatus);
                return;
            }

            var workingOrderId = confirmation.DealId ?? confirmation.AffectedDeals?.FirstOrDefault()?.DealId;
            if (string.IsNullOrEmpty(workingOrderId))
            {
                _logger.LogError("[DCA] No dealId in Entry {EntryNum} confirmation for group #{GroupId}", entryNumber, group.GroupId);
                return;
            }

            // Get actual position dealId
            await Task.Delay(1000);
            var allPositions = await capitalComService.GetAllPositionsAsync();
            var actualPosition = allPositions.Positions.FirstOrDefault(p =>
                p.WorkingOrderId != null && p.WorkingOrderId.Equals(workingOrderId, StringComparison.OrdinalIgnoreCase));

            // Fallback: newest position for this instrument+direction that we don't already track
            if (actualPosition == null)
            {
                var trackedDealIds = new HashSet<string>();
                using var checkConn = new SqlConnection(_connectionString);
                var existingDealIds = await checkConn.QueryAsync<string>(
                    "SELECT capital_deal_id FROM trades WHERE dca_group_id = @GroupId AND status = 'OPEN'",
                    new { GroupId = group.GroupId });
                trackedDealIds = existingDealIds.ToHashSet();

                actualPosition = allPositions.Positions.FirstOrDefault(p =>
                    p.Epic.Equals(group.Instrument, StringComparison.OrdinalIgnoreCase) &&
                    p.Direction.Equals(group.Direction, StringComparison.OrdinalIgnoreCase) &&
                    !trackedDealIds.Contains(p.DealId));
            }

            if (actualPosition == null)
            {
                _logger.LogError("[DCA] Could not find Entry {EntryNum} position on Capital.com for group #{GroupId}",
                    entryNumber, group.GroupId);
                return;
            }

            var dealId = actualPosition.DealId;
            decimal entryPrice = confirmation.Level != 0 ? confirmation.Level : currentPrice;

            // Determine timeframe and model version from Entry 1 trade
            string timeframe = "HOUR_MFE_ML";
            string modelVersion = "H1_MFE_ML_v1";
            string tvPrefix = "H1_MFE_ML_DCA";
            if (group.Entry1TradeId.HasValue)
            {
                using var tfConn = new SqlConnection(_connectionString);
                var entry1Info = await tfConn.QueryFirstOrDefaultAsync<dynamic>(
                    "SELECT timeframe, ml_model_version FROM trades WHERE trade_id = @TradeId",
                    new { TradeId = group.Entry1TradeId.Value });
                if (entry1Info != null)
                {
                    timeframe = (string)(entry1Info.timeframe ?? timeframe);
                    modelVersion = (string)(entry1Info.ml_model_version ?? modelVersion);
                    tvPrefix = timeframe == "HOUR_EVENT_ENTRY" ? "EVENT_ENTRY_DCA" : "H1_MFE_ML_DCA";
                }
            }

            // Save trade to database
            using var connection = new SqlConnection(_connectionString);
            await connection.OpenAsync();

            var tradeId = await connection.ExecuteScalarAsync<long>(@"
                INSERT INTO trades (user_id, bot_id, tradingview_trade_id, capital_deal_id, instrument, timeframe, direction,
                                   entry_price, entry_time, entry_reason, size, status, account_id,
                                   entry_atr, ml_approved, ml_confidence, ml_model_version,
                                   dca_group_id, dca_entry_number, dca_size_pct, entry_build_phase,
                                   created_at)
                VALUES (1, 1, @TvTradeId, @DealId, @Instrument, @Timeframe, @Direction,
                       @EntryPrice, @EntryTime, @EntryReason, @Size, 'OPEN', @AccountId,
                       @EntryAtr, 1, 0, @ModelVersion,
                       @DcaGroupId, @EntryNumber, @SizePct, 'BUILDING',
                       GETUTCDATE());
                SELECT CAST(SCOPE_IDENTITY() as bigint);",
                new
                {
                    TvTradeId = $"{tvPrefix}{entryNumber}_{dealId}",
                    DealId = dealId,
                    Instrument = group.Instrument,
                    Timeframe = timeframe,
                    Direction = group.Direction,
                    EntryPrice = entryPrice,
                    EntryTime = DateTime.UtcNow,
                    EntryReason = $"DCA_Entry{entryNumber}_Group{group.GroupId}",
                    Size = entrySize,
                    AccountId = group.AccountId,
                    EntryAtr = group.InitialAtr,
                    ModelVersion = modelVersion,
                    DcaGroupId = group.GroupId,
                    EntryNumber = entryNumber,
                    SizePct = (decimal)sizePct
                });

            // Calculate new weighted average price and hard stop
            decimal newTotalSize = group.TotalSize + entrySize;
            decimal newAvgPrice = ((group.AvgEntryPrice * group.TotalSize) + (entryPrice * entrySize)) / newTotalSize;
            var hardStopR = _configuration.GetValue<decimal>("DCA:HardStopR", 1.5m);
            decimal newHardStop = group.Direction == "BUY"
                ? newAvgPrice - (hardStopR * group.InitialAtr)
                : newAvgPrice + (hardStopR * group.InitialAtr);

            // Update dca_groups
            string entryTradeIdCol = entryNumber == 2 ? "entry2_trade_id" : "entry3_trade_id";
            string entryPriceCol = entryNumber == 2 ? "entry2_price" : "entry3_price";
            string entrySizeCol = entryNumber == 2 ? "entry2_size" : "entry3_size";
            string entryTriggeredCol = entryNumber == 2 ? "entry2_triggered" : "entry3_triggered";
            string entryFilledAtCol = entryNumber == 2 ? "entry2_filled_at" : "entry3_filled_at";

            await connection.ExecuteAsync($@"
                UPDATE dca_groups SET
                    {entryTradeIdCol} = @TradeId,
                    {entryPriceCol} = @EntryPrice,
                    {entrySizeCol} = @EntrySize,
                    {entryTriggeredCol} = 1,
                    {entryFilledAtCol} = @FilledAt,
                    entries_filled = entries_filled + 1,
                    avg_entry_price = @NewAvgPrice,
                    total_size = @NewTotalSize,
                    hard_stop_price = @NewHardStop
                WHERE group_id = @GroupId",
                new
                {
                    TradeId = tradeId,
                    EntryPrice = entryPrice,
                    EntrySize = entrySize,
                    FilledAt = DateTime.UtcNow,
                    NewAvgPrice = newAvgPrice,
                    NewTotalSize = newTotalSize,
                    NewHardStop = newHardStop,
                    GroupId = group.GroupId
                });

            _logger.LogInformation("[DCA] Group #{GroupId} Entry {EntryNum} FILLED: {Dir} {Instrument} @ {Price:F4} (size={Size}) | Avg price: {OldAvg:F4}→{NewAvg:F4} | Hard stop: {OldStop:F4}→{NewStop:F4} | Entries: {Filled}/{Max}",
                group.GroupId, entryNumber, group.Direction, group.Instrument, entryPrice, entrySize,
                group.AvgEntryPrice, newAvgPrice, group.HardStopPrice, newHardStop,
                group.EntriesFilled + 1, group.MaxEntries);

            // Update in-memory group state for remaining logic in this cycle
            group.EntriesFilled++;
            group.AvgEntryPrice = newAvgPrice;
            group.TotalSize = newTotalSize;
            group.HardStopPrice = newHardStop;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "[DCA] Error placing Entry {EntryNum} for group #{GroupId}", entryNumber, group.GroupId);
        }
    }

    /// <summary>
    /// Close ALL positions in a DCA group concurrently
    /// </summary>
    private async Task CloseAllDcaPositionsAsync(
        DcaGroup group,
        List<OpenTradeRecord> groupTrades,
        Dictionary<long, Core.DTOs.Position> positionsByTrade,
        string closeReason,
        CapitalComService capitalComService)
    {
        _logger.LogInformation("[DCA] Closing ALL positions for group #{GroupId} ({Count} trades) — reason: {Reason}",
            group.GroupId, groupTrades.Count, closeReason);

        var pointValue = _configuration.GetValue<decimal>($"PositionMonitor:InstrumentConfig:{group.Instrument}:PointValue", 18.5m);
        decimal totalGroupPnl = 0m;

        // Close all positions concurrently
        var closeTasks = groupTrades
            .Where(t => positionsByTrade.ContainsKey(t.TradeId))
            .Select(async trade =>
            {
                try
                {
                    var closeResponse = await capitalComService.ClosePositionAsync(trade.CapitalDealId);
                    return (trade, closeResponse, error: (Exception?)null);
                }
                catch (Exception ex)
                {
                    return (trade, closeResponse: (dynamic)null!, error: ex);
                }
            })
            .ToList();

        var results = await Task.WhenAll(closeTasks);

        // Process confirmations
        await Task.Delay(2000); // Wait for all closures to settle

        // Calculate exit indicators once for the group (all trades share same instrument)
        decimal exitRsi = 0, exitEma9 = 0, exitEma21 = 0, exitEma50 = 0;
        decimal? exitAtr = null, exitBbUpper = null, exitBbMiddle = null, exitBbLower = null, exitBbWidth = null;
        decimal? exitMacd = null, exitMacdSignal = null, exitMacdHistogram = null, exitAdx = null;
        try
        {
            using var indScope = _serviceProvider.CreateScope();
            var mds = indScope.ServiceProvider.GetRequiredService<IMarketDataService>();
            var ins = indScope.ServiceProvider.GetRequiredService<IIndicatorService>();
            var candles = await mds.GetHistoricalCandlesAsync(group.Instrument, "MINUTE_15", DateTime.UtcNow.AddDays(-5), DateTime.UtcNow);
            if (candles.Count >= 50)
            {
                var ts = candles.Last().Timestamp;
                var rsi = ins.CalculateRSI(candles, 14);
                var ema9 = ins.CalculateEMA(candles, 9);
                var ema21 = ins.CalculateEMA(candles, 21);
                var ema50 = ins.CalculateEMA(candles, 50);
                var atr = ins.CalculateATR(candles, 14);
                var bb = ins.CalculateBollingerBands(candles, 20, 2);
                var macd = ins.CalculateMACD(candles, 12, 26, 9);
                var adx = ins.CalculateADX(candles, 14);
                if (rsi.ContainsKey(ts)) exitRsi = rsi[ts];
                if (ema9.ContainsKey(ts)) exitEma9 = ema9[ts];
                if (ema21.ContainsKey(ts)) exitEma21 = ema21[ts];
                if (ema50.ContainsKey(ts)) exitEma50 = ema50[ts];
                if (atr.ContainsKey(ts)) exitAtr = atr[ts];
                if (bb.ContainsKey(ts)) { exitBbUpper = bb[ts].Upper; exitBbMiddle = bb[ts].Middle; exitBbLower = bb[ts].Lower; exitBbWidth = exitBbUpper - exitBbLower; }
                if (macd.ContainsKey(ts)) { exitMacd = macd[ts].MACD; exitMacdSignal = macd[ts].Signal; exitMacdHistogram = macd[ts].Histogram; }
                if (adx.ContainsKey(ts)) exitAdx = adx[ts];
            }
        }
        catch (Exception ex) { _logger.LogWarning(ex, "[DCA] Failed to calculate exit indicators for group #{GroupId}", group.GroupId); }

        foreach (var (trade, closeResponse, error) in results)
        {
            try
            {
                if (error != null)
                {
                    _logger.LogError(error, "[DCA] Failed to close Trade #{TradeId} in group #{GroupId}",
                        trade.TradeId, group.GroupId);
                    continue;
                }

                decimal profitLoss = 0m;
                decimal exitPrice = trade.EntryPrice;
                var exitTime = DateTime.UtcNow;

                if (closeResponse?.DealReference != null)
                {
                    var confirmation = await capitalComService.GetDealConfirmationAsync(closeResponse.DealReference);
                    if (confirmation?.DealStatus == "ACCEPTED")
                    {
                        exitPrice = confirmation.Level != 0 ? confirmation.Level : exitPrice;
                        if (confirmation.Profit.HasValue)
                        {
                            profitLoss = await _currencyService.ConvertProfitToMxnAsync(
                                confirmation.Profit.Value, confirmation.ProfitCurrency, trade.TradeId, _logger);
                        }
                    }
                }

                // Fallback: use Capital.com's UPL
                if (profitLoss == 0m && positionsByTrade.ContainsKey(trade.TradeId))
                {
                    profitLoss = positionsByTrade[trade.TradeId].Upl ?? 0m;
                    var pos = positionsByTrade[trade.TradeId];
                    exitPrice = trade.Direction == "BUY" ? pos.Market.Bid : pos.Market.Offer;
                }

                totalGroupPnl += profitLoss;

                decimal profitLossPercentage = 0;
                if (trade.EntryPrice != 0)
                {
                    var priceMove = trade.Direction == "BUY" ? (exitPrice - trade.EntryPrice) : (trade.EntryPrice - exitPrice);
                    profitLossPercentage = (priceMove / trade.EntryPrice) * 100m;
                }

                // Update trade in database
                using var tradeConn = new SqlConnection(_connectionString);
                await tradeConn.ExecuteAsync(@"
                    UPDATE trades SET exit_price = @ExitPrice, exit_time = @ExitTime,
                        exit_reason = @ExitReason, status = 'CLOSED',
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
                        TradeId = trade.TradeId,
                        ExitPrice = exitPrice,
                        ExitTime = exitTime,
                        ExitReason = $"dca_{closeReason}",
                        ProfitLoss = profitLoss,
                        ProfitLossPercentage = profitLossPercentage,
                        ExitRsi = exitRsi, ExitEma9 = exitEma9, ExitEma21 = exitEma21, ExitEma50 = exitEma50,
                        ExitAtr = exitAtr, ExitBbUpper = exitBbUpper, ExitBbMiddle = exitBbMiddle,
                        ExitBbLower = exitBbLower, ExitBbWidth = exitBbWidth,
                        ExitMacd = exitMacd, ExitMacdSignal = exitMacdSignal, ExitMacdHistogram = exitMacdHistogram,
                        ExitAdx = exitAdx
                    });

                _logger.LogInformation("[DCA] Trade #{TradeId} (Entry {Entry}) closed: P/L ${PL:F2} | Exit @ {Exit:F4}",
                    trade.TradeId, trade.DcaEntryNumber, profitLoss, exitPrice);

                // Clean up tracking dicts
                _dynamicStopTiers.Remove(trade.TradeId);
                _maxProfitPerTrade.Remove(trade.TradeId);
                _lastStopLevel.Remove(trade.TradeId);
                _lastReversalCheckHour.Remove(trade.TradeId);

                await _tradeEventHub.BroadcastTradeClosedAsync(trade.TradeId, trade.Instrument, profitLoss);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "[DCA] Error processing close confirmation for Trade #{TradeId}", trade.TradeId);
            }
        }

        // Clean up group-level tracking
        long groupTrackingId = -group.GroupId;
        _dynamicStopTiers.Remove(groupTrackingId);
        _maxProfitPerTrade.Remove(groupTrackingId);
        _dcaE1SeenGreen.Remove(group.GroupId);

        // Update dca_groups
        await CloseDcaGroupInDbAsync(group.GroupId, closeReason, totalGroupPnl);

        _logger.LogInformation("[DCA] Group #{GroupId} CLOSED: reason={Reason} | Total P/L: ${PL:F2} | Entries used: {Filled}/{Max} | Avg price: {Avg:F4}",
            group.GroupId, closeReason, totalGroupPnl, group.EntriesFilled, group.MaxEntries, group.AvgEntryPrice);
    }

    private async Task CloseDcaGroupInDbAsync(int groupId, string closeReason, decimal totalPnl)
    {
        using var conn = new SqlConnection(_connectionString);
        await conn.ExecuteAsync(@"
            UPDATE dca_groups SET group_status = 'CLOSED', closed_at = GETUTCDATE(),
                close_reason = @CloseReason, total_pnl = @TotalPnl
            WHERE group_id = @GroupId",
            new { GroupId = groupId, CloseReason = closeReason, TotalPnl = totalPnl });
    }
}
