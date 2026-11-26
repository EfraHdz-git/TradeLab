using System.Data;
using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Services;

/// <summary>
/// Background service that periodically records P/L snapshots for open trades
/// Purpose: Track historical max drawdown for ML exit model (snapshot_max_drawdown feature)
/// Runs every 30 seconds to capture P/L history for high-frequency ML exit decisions
///
/// OPTIMIZATIONS:
/// - Only stores LOSING snapshots (PL < 0) - cuts table size ~60%
/// - Bulk inserts for performance (single DB round-trip)
/// - Snapshot age safeguard (prevents duplicate writes within 30-sec window)
/// - Auto-purges snapshots older than 20 days (no value for ML, reduces bloat)
/// </summary>
public class TradeSnapshotService : BackgroundService
{
    private readonly IServiceScopeFactory _scopeFactory;
    private readonly ILogger<TradeSnapshotService> _logger;
    private readonly MarketHoursService _marketHoursService;
    private readonly TimeSpan _interval = TimeSpan.FromSeconds(30);
    private readonly TimeSpan _snapshotRetention = TimeSpan.FromDays(20);

    public TradeSnapshotService(
        IServiceScopeFactory scopeFactory,
        ILogger<TradeSnapshotService> logger,
        MarketHoursService marketHoursService)
    {
        _scopeFactory = scopeFactory;
        _logger = logger;
        _marketHoursService = marketHoursService;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("═══════════════════════════════════════════════════════════");
        _logger.LogInformation("    TRADE SNAPSHOT SERVICE - Starting");
        _logger.LogInformation("    Interval: Every {Seconds} seconds | Retention: {Days} days", _interval.TotalSeconds, _snapshotRetention.TotalDays);
        _logger.LogInformation("═══════════════════════════════════════════════════════════");

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                // Check market hours FIRST - only record snapshots when market is open
                if (!_marketHoursService.IsMarketOpen())
                {
                    _logger.LogDebug("[SNAPSHOTS] Market CLOSED, skipping snapshot cycle");
                    await Task.Delay(_interval, stoppingToken);
                    continue;
                }

                await RecordTradeSnapshotsAsync(stoppingToken);
                await PurgeOldSnapshotsAsync(stoppingToken);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "[SNAPSHOTS] Error in execution cycle");
            }

            try
            {
                await Task.Delay(_interval, stoppingToken);
            }
            catch (OperationCanceledException)
            {
                _logger.LogInformation("[SNAPSHOTS] Service stopping");
                break;
            }
        }

        _logger.LogInformation("[SNAPSHOTS] Service stopped");
    }

    private async Task RecordTradeSnapshotsAsync(CancellationToken cancellationToken)
    {
        using var scope = _scopeFactory.CreateScope();
        var configuration = scope.ServiceProvider.GetRequiredService<IConfiguration>();
        var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

        var connectionString = configuration.GetConnectionString("TradingDatabase");
        if (string.IsNullOrEmpty(connectionString))
        {
            _logger.LogError("Database connection string not found");
            return;
        }

        try
        {
            // Get all open trades from database (using same query as PositionMonitorService)
            List<Trade> openTrades;
            using (var connection = new SqlConnection(connectionString))
            {
                openTrades = (await connection.QueryAsync<Trade>(
                    @"SELECT
                        trade_id AS TradeId,
                        capital_deal_id AS CapitalDealId,
                        direction AS Direction,
                        instrument AS Instrument,
                        entry_price AS EntryPrice,
                        size AS Size,
                        entry_time AS EntryTime
                      FROM trades
                      WHERE status = 'OPEN'
                      AND capital_deal_id IS NOT NULL
                      ORDER BY entry_time DESC")).ToList();
            }

            if (openTrades.Count == 0)
            {
                _logger.LogDebug("[SNAPSHOTS] No open trades to snapshot");
                return;
            }

            // Authenticate with Capital.com
            var apiKey = configuration["CapitalCom:ApiKey"];
            var identifier = configuration["CapitalCom:Identifier"];
            var password = configuration["CapitalCom:Password"];

            var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
            if (!authenticated)
            {
                _logger.LogError("Failed to authenticate with Capital.com, skipping snapshot");
                return;
            }

            // Build snapshots batch (only losing positions)
            var snapshotBatch = new List<SnapshotRecord>();
            var now = DateTime.UtcNow;
            var snapshotWindow = now.AddSeconds(-25); // 25-sec window to prevent duplicates within 30-sec cycle
            var skippedPositive = 0;
            var skippedNotFound = 0;

            foreach (var trade in openTrades)
            {
                try
                {
                    // Get position by dealId directly using single-position endpoint
                    var position = await capitalComService.GetPositionByDealIdAsync(trade.CapitalDealId);

                    if (position == null)
                    {
                        skippedNotFound++;
                        continue;
                    }

                    decimal currentPL = position.Upl ?? 0m;

                    // OPTIMIZATION: Only store LOSING snapshots (PL < 0)
                    if (currentPL >= 0)
                    {
                        skippedPositive++;
                        continue;
                    }

                    // Use MID-PRICE for snapshot (matches candle-close training data)
                    decimal midPrice = (position.Market.Bid + position.Market.Offer) / 2m;

                    snapshotBatch.Add(new SnapshotRecord
                    {
                        TradeId = trade.TradeId,
                        SnapshotTime = now,
                        SnapshotProfitLoss = currentPL,
                        SnapshotPrice = midPrice
                    });
                }
                catch (Exception ex)
                {
                    _logger.LogError(ex, "[SNAPSHOTS] Error preparing snapshot for trade {TradeId}", trade.TradeId);
                }
            }

            if (snapshotBatch.Count == 0)
            {
                _logger.LogDebug("[SNAPSHOTS] {Time:HH:mm} | No losing positions (all profitable/neutral)", now);
                return;
            }

            // OPTIMIZATION #2: Bulk insert with snapshot age safeguard
            // Only insert if no recent snapshot exists (prevents duplicates within 30-sec window)
            using (var connection = new SqlConnection(connectionString))
            {
                await connection.OpenAsync(cancellationToken);

                var inserted = await connection.ExecuteAsync(
                    @"INSERT INTO trade_snapshots (trade_id, snapshot_time, snapshot_profit_loss, snapshot_price)
                      SELECT @TradeId, @SnapshotTime, @SnapshotProfitLoss, @SnapshotPrice
                      WHERE NOT EXISTS (
                          SELECT 1 FROM trade_snapshots
                          WHERE trade_id = @TradeId
                          AND snapshot_time >= @SnapshotWindow
                      )",
                    snapshotBatch.Select(s => new
                    {
                        s.TradeId,
                        s.SnapshotTime,
                        s.SnapshotProfitLoss,
                        s.SnapshotPrice,
                        SnapshotWindow = snapshotWindow
                    }));

                // Build trade summary
                var tradeSummary = string.Join(", ", snapshotBatch.Select(s => $"#{s.TradeId}:${s.SnapshotProfitLoss:F2}"));

                _logger.LogInformation("[SNAPSHOTS] {Time:HH:mm:ss} | Recorded {Inserted}/{Total} snapshots | {Trades} | Next: {Next:HH:mm:ss}",
                    now, inserted, snapshotBatch.Count, tradeSummary, now.AddSeconds(30));
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in RecordTradeSnapshotsAsync");
        }
    }

    /// <summary>
    /// OPTIMIZATION #3: Purge snapshots older than retention period (20 days)
    /// Old snapshots have no ML value and waste storage/performance
    /// </summary>
    private async Task PurgeOldSnapshotsAsync(CancellationToken cancellationToken)
    {
        try
        {
            using var scope = _scopeFactory.CreateScope();
            var configuration = scope.ServiceProvider.GetRequiredService<IConfiguration>();
            var connectionString = configuration.GetConnectionString("TradingDatabase");

            if (string.IsNullOrEmpty(connectionString))
                return;

            var cutoffDate = DateTime.UtcNow.Subtract(_snapshotRetention);

            using var connection = new SqlConnection(connectionString);
            await connection.OpenAsync(cancellationToken);

            var deleted = await connection.ExecuteAsync(
                @"DELETE FROM trade_snapshots
                  WHERE snapshot_time < @CutoffDate",
                new { CutoffDate = cutoffDate });

            if (deleted > 0)
            {
                _logger.LogInformation("Purged {Count} old snapshots (older than {Days} days)",
                    deleted, _snapshotRetention.TotalDays);
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error purging old snapshots");
        }
    }

    // Helper classes
    private class Trade
    {
        public long TradeId { get; set; }
        public string CapitalDealId { get; set; } = string.Empty;
        public string Direction { get; set; } = string.Empty;
        public string Instrument { get; set; } = string.Empty;
        public decimal EntryPrice { get; set; }
        public decimal Size { get; set; }
        public DateTime EntryTime { get; set; }
    }

    private class SnapshotRecord
    {
        public long TradeId { get; set; }
        public DateTime SnapshotTime { get; set; }
        public decimal SnapshotProfitLoss { get; set; }
        public decimal SnapshotPrice { get; set; }
    }
}
