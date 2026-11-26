using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Services;

/// <summary>
/// Background service that clears trade_snapshots table when market closes
/// Purpose: Start each trading day with a clean slate for fresh max drawdown tracking
///
/// BEHAVIOR:
/// - Monitors market open/close transitions every 1 minute
/// - Detects market close → market open transition (new trading day)
/// - Clears ALL trade_snapshots when new day begins
/// - Only stores intraday snapshots (no need to persist across days)
///
/// MARKET CLOSE TIMES (UTC):
/// - Friday 19:00 → Weekend close (1 PM Mexico)
/// - Monday-Thursday 21:00-22:00 → Daily broker maintenance
/// </summary>
public class SnapshotCleanupService : BackgroundService
{
    private readonly IServiceScopeFactory _scopeFactory;
    private readonly ILogger<SnapshotCleanupService> _logger;
    private readonly MarketHoursService _marketHoursService;
    private readonly TimeSpan _checkInterval = TimeSpan.FromMinutes(1);
    private bool _wasMarketOpen = false;

    public SnapshotCleanupService(
        IServiceScopeFactory scopeFactory,
        ILogger<SnapshotCleanupService> logger,
        MarketHoursService marketHoursService)
    {
        _scopeFactory = scopeFactory;
        _logger = logger;
        _marketHoursService = marketHoursService;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("═══════════════════════════════════════════════════════════");
        _logger.LogInformation("    SNAPSHOT CLEANUP SERVICE - Starting");
        _logger.LogInformation("    Purpose: Clear trade_snapshots on market open (new day)");
        _logger.LogInformation("    Check Interval: Every {Minutes} minute", _checkInterval.TotalMinutes);
        _logger.LogInformation("═══════════════════════════════════════════════════════════");

        // Initialize market state
        _wasMarketOpen = _marketHoursService.IsMarketOpen();
        _logger.LogInformation("Initial market state: {State}", _wasMarketOpen ? "OPEN" : "CLOSED");

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await CheckForMarketTransitionAsync(stoppingToken);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error in SnapshotCleanupService execution cycle");
            }

            try
            {
                await Task.Delay(_checkInterval, stoppingToken);
            }
            catch (OperationCanceledException)
            {
                _logger.LogInformation("[SNAPSHOT CLEANUP] Service stopping");
                break;
            }
        }

        _logger.LogInformation("[SNAPSHOT CLEANUP] Service stopped");
    }

    /// <summary>
    /// Detects market open/close transitions and clears snapshots on market open
    /// </summary>
    private async Task CheckForMarketTransitionAsync(CancellationToken cancellationToken)
    {
        bool isMarketOpen = _marketHoursService.IsMarketOpen();
        var utcNow = DateTime.UtcNow;

        // DETECT TRANSITION: Market just opened (CLOSED → OPEN)
        if (!_wasMarketOpen && isMarketOpen)
        {
            _logger.LogInformation("🌅 MARKET OPENED: New trading day detected at {Time:HH:mm:ss} UTC", utcNow);
            await ClearAllSnapshotsAsync(cancellationToken);
        }
        // DETECT TRANSITION: Market just closed (OPEN → CLOSED)
        else if (_wasMarketOpen && !isMarketOpen)
        {
            _logger.LogInformation("🌙 MARKET CLOSED: Trading day ended at {Time:HH:mm:ss} UTC ({Day})",
                utcNow, utcNow.DayOfWeek);
        }

        // Update state for next iteration
        _wasMarketOpen = isMarketOpen;
    }

    /// <summary>
    /// Clears ALL snapshots from trade_snapshots table (fresh start for new trading day)
    /// </summary>
    private async Task ClearAllSnapshotsAsync(CancellationToken cancellationToken)
    {
        try
        {
            using var scope = _scopeFactory.CreateScope();
            var configuration = scope.ServiceProvider.GetRequiredService<IConfiguration>();
            var connectionString = configuration.GetConnectionString("TradingDatabase");

            if (string.IsNullOrEmpty(connectionString))
            {
                _logger.LogError("Database connection string not found");
                return;
            }

            using var connection = new SqlConnection(connectionString);
            await connection.OpenAsync(cancellationToken);

            // Get count before deletion (for logging)
            var countBefore = await connection.ExecuteScalarAsync<int>(
                "SELECT COUNT(*) FROM trade_snapshots");

            // Clear all snapshots
            var deleted = await connection.ExecuteAsync(
                "DELETE FROM trade_snapshots");

            _logger.LogInformation("🗑️ SNAPSHOTS CLEARED: Deleted {Count} snapshots for new trading day", deleted);

            if (deleted != countBefore)
            {
                _logger.LogWarning("Snapshot count mismatch: Expected {Expected}, Deleted {Actual}",
                    countBefore, deleted);
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error clearing trade_snapshots table");
        }
    }
}
