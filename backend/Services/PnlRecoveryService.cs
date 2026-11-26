using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Services;

/// <summary>
/// Background service that retries P/L recovery for trades that were closed with unknown P/L
/// Runs every 5 minutes and retries up to 10 times before giving up
/// </summary>
public class PnlRecoveryService : BackgroundService
{
    private readonly IServiceProvider _serviceProvider;
    private readonly ILogger<PnlRecoveryService> _logger;
    private readonly IConfiguration _configuration;
    private readonly CurrencyConversionService _currencyService;
    private readonly string _connectionString;

    private const int RETRY_INTERVAL_MINUTES = 5;
    private const int MAX_RETRIES = 10;

    public PnlRecoveryService(
        IServiceProvider serviceProvider,
        ILogger<PnlRecoveryService> logger,
        IConfiguration configuration,
        CurrencyConversionService currencyService)
    {
        _serviceProvider = serviceProvider;
        _logger = logger;
        _configuration = configuration;
        _currencyService = currencyService;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var enabled = _configuration.GetValue<bool>("PnlRecovery:Enabled", true);

        if (!enabled)
        {
            _logger.LogInformation("=== PnlRecoveryService is DISABLED ===");
            return;
        }

        _logger.LogInformation("=== P/L Recovery Service Starting ===");
        _logger.LogInformation("  Interval: {Minutes} minutes | Max Retries: {MaxRetries}", RETRY_INTERVAL_MINUTES, MAX_RETRIES);

        // Wait 30 seconds for other services to initialize
        await Task.Delay(TimeSpan.FromSeconds(30), stoppingToken);

        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await ProcessPendingRecoveriesAsync();
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error in PnlRecoveryService");
            }

            await Task.Delay(TimeSpan.FromMinutes(RETRY_INTERVAL_MINUTES), stoppingToken);
        }

        _logger.LogInformation("=== PnlRecoveryService Stopped ===");
    }

    private async Task ProcessPendingRecoveriesAsync()
    {
        using var connection = new SqlConnection(_connectionString);
        await connection.OpenAsync();

        // Get pending recoveries
        var pendingRecoveries = await connection.QueryAsync<PendingPnlRecovery>(
            @"SELECT id AS Id, trade_id AS TradeId, capital_deal_id AS CapitalDealId,
                     account_id AS AccountId, instrument AS Instrument, direction AS Direction,
                     entry_price AS EntryPrice, entry_time AS EntryTime, size AS Size,
                     exit_time AS ExitTime, retry_count AS RetryCount, max_retries AS MaxRetries
              FROM pending_pnl_recovery
              WHERE status = 'PENDING'
              ORDER BY created_at ASC");

        var recoveryList = pendingRecoveries.ToList();

        if (recoveryList.Count == 0)
        {
            _logger.LogDebug("No pending P/L recoveries");
            return;
        }

        _logger.LogInformation("🔄 Processing {Count} pending P/L recoveries", recoveryList.Count);

        using var scope = _serviceProvider.CreateScope();
        var capitalComService = scope.ServiceProvider.GetRequiredService<CapitalComService>();

        var apiKey = _configuration["CapitalCom:ApiKey"];
        var identifier = _configuration["CapitalCom:Identifier"];
        var password = _configuration["CapitalCom:Password"];

        if (string.IsNullOrEmpty(apiKey))
        {
            _logger.LogWarning("Capital.com credentials not configured, skipping P/L recovery");
            return;
        }

        var authenticated = await capitalComService.AuthenticateAsync(apiKey!, identifier!, password!);
        if (!authenticated)
        {
            _logger.LogWarning("Failed to authenticate with Capital.com, skipping P/L recovery");
            return;
        }

        foreach (var recovery in recoveryList)
        {
            await ProcessSingleRecoveryAsync(recovery, capitalComService, connection);
        }
    }

    private async Task ProcessSingleRecoveryAsync(
        PendingPnlRecovery recovery,
        CapitalComService capitalComService,
        SqlConnection connection)
    {
        try
        {
            _logger.LogDebug("Attempting P/L recovery for Trade {TradeId} (Attempt {Attempt}/{Max})",
                recovery.TradeId, recovery.RetryCount + 1, recovery.MaxRetries);

            // Switch to the correct account
            if (!string.IsNullOrEmpty(recovery.AccountId))
            {
                await capitalComService.SwitchAccountAsync(recovery.AccountId);
            }

            // STEP 1: Check if position is STILL OPEN in Capital.com
            var positions = await capitalComService.GetAllPositionsAsync();
            var stillOpenPosition = positions.Positions.FirstOrDefault(p => p.DealId == recovery.CapitalDealId);

            if (stillOpenPosition != null)
            {
                // Position is still open! Re-open it in DB and remove from recovery queue
                _logger.LogWarning("🔄 Trade {TradeId} is STILL OPEN in Capital.com! Re-opening in DB...", recovery.TradeId);

                await connection.ExecuteAsync(
                    @"UPDATE trades
                      SET status = 'OPEN',
                          exit_time = NULL,
                          exit_price = NULL,
                          profit_loss = NULL,
                          exit_reason = NULL
                      WHERE trade_id = @TradeId",
                    new { TradeId = recovery.TradeId });

                // Remove from recovery queue - not closed yet
                await connection.ExecuteAsync(
                    "DELETE FROM pending_pnl_recovery WHERE id = @Id",
                    new { Id = recovery.Id });

                _logger.LogInformation("✅ Trade {TradeId} re-opened in DB (DealId: {DealId})",
                    recovery.TradeId, recovery.CapitalDealId);
                return;
            }

            // STEP 2: Position is not in open positions - try to get activity/history
            var activity = await capitalComService.GetAccountActivityByDealIdAsync(recovery.CapitalDealId);

            if (activity == null || activity.Activities.Count == 0)
            {
                await HandleRetryOrFailAsync(recovery, connection, "No activity found");
                return;
            }

            // Find the CLOSE activity (look for activities after the entry time)
            var closeActivity = activity.Activities
                .Where(a => a.Type == "POSITION" && a.Status == "ACCEPTED" && a.DealId == recovery.CapitalDealId)
                .Where(a => a.DateUTC > recovery.EntryTime) // Must be AFTER entry
                .OrderByDescending(a => a.DateUTC)
                .FirstOrDefault();

            if (closeActivity == null)
            {
                // No close activity found after entry - position might still be open or just closed
                await HandleRetryOrFailAsync(recovery, connection, "No close activity found after entry time");
                return;
            }

            var exitPrice = closeActivity.Level ?? recovery.EntryPrice;
            var exitTime = closeActivity.DateUTC;

            // Try to get P/L from deal confirmation
            decimal profitLoss = 0m;
            bool gotPnlFromApi = false;

            try
            {
                var closeDealReference = $"p_{recovery.CapitalDealId}";
                var confirmation = await capitalComService.GetDealConfirmationAsync(closeDealReference);

                if (confirmation?.Profit.HasValue == true)
                {
                    profitLoss = await _currencyService.ConvertProfitToMxnAsync(
                        confirmation.Profit.Value, confirmation.ProfitCurrency, recovery.TradeId, _logger);
                    gotPnlFromApi = true;
                }
            }
            catch (Exception ex)
            {
                _logger.LogDebug(ex, "Failed to get confirmation for Trade {TradeId}", recovery.TradeId);
            }

            if (!gotPnlFromApi)
            {
                // Still couldn't get P/L - retry or fail
                await HandleRetryOrFailAsync(recovery, connection, "Could not get P/L from API");
                return;
            }

            // Update the trade with recovered P/L
            decimal profitLossPercentage = 0;
            if (recovery.EntryPrice != 0)
            {
                var priceMove = recovery.Direction == "BUY" ? (exitPrice - recovery.EntryPrice) : (recovery.EntryPrice - exitPrice);
                profitLossPercentage = (priceMove / recovery.EntryPrice) * 100m;
            }

            await connection.ExecuteAsync(
                @"UPDATE trades
                  SET exit_price = @ExitPrice,
                      exit_time = @ExitTime,
                      profit_loss = @ProfitLoss,
                      profit_loss_percentage = @ProfitLossPercentage,
                      exit_reason = REPLACE(exit_reason, '_unknown', '_recovered'),
                      updated_at = GETUTCDATE()
                  WHERE trade_id = @TradeId",
                new
                {
                    TradeId = recovery.TradeId,
                    ExitPrice = exitPrice,
                    ExitTime = exitTime,
                    ProfitLoss = profitLoss,
                    ProfitLossPercentage = profitLossPercentage
                });

            // Mark recovery as completed
            await connection.ExecuteAsync(
                @"UPDATE pending_pnl_recovery
                  SET status = 'RECOVERED',
                      last_retry_time = GETUTCDATE()
                  WHERE id = @Id",
                new { Id = recovery.Id });

            _logger.LogInformation("✅ P/L RECOVERED for Trade {TradeId}: ${PL} MXN ({Percent:F2}%)",
                recovery.TradeId, profitLoss, profitLossPercentage);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error processing P/L recovery for Trade {TradeId}", recovery.TradeId);
            await HandleRetryOrFailAsync(recovery, connection, ex.Message);
        }
    }

    private async Task HandleRetryOrFailAsync(PendingPnlRecovery recovery, SqlConnection connection, string errorMessage)
    {
        var newRetryCount = recovery.RetryCount + 1;

        if (newRetryCount >= recovery.MaxRetries)
        {
            // Max retries reached - mark as failed
            await connection.ExecuteAsync(
                @"UPDATE pending_pnl_recovery
                  SET status = 'FAILED',
                      retry_count = @RetryCount,
                      last_retry_time = GETUTCDATE(),
                      error_message = @ErrorMessage
                  WHERE id = @Id",
                new { Id = recovery.Id, RetryCount = newRetryCount, ErrorMessage = errorMessage });

            _logger.LogWarning("❌ P/L recovery FAILED for Trade {TradeId} after {Retries} attempts: {Error}",
                recovery.TradeId, newRetryCount, errorMessage);
        }
        else
        {
            // Increment retry count
            await connection.ExecuteAsync(
                @"UPDATE pending_pnl_recovery
                  SET retry_count = @RetryCount,
                      last_retry_time = GETUTCDATE(),
                      error_message = @ErrorMessage
                  WHERE id = @Id",
                new { Id = recovery.Id, RetryCount = newRetryCount, ErrorMessage = errorMessage });

            _logger.LogDebug("P/L recovery for Trade {TradeId} will retry ({Retry}/{Max}): {Error}",
                recovery.TradeId, newRetryCount, recovery.MaxRetries, errorMessage);
        }
    }

    private class PendingPnlRecovery
    {
        public int Id { get; set; }
        public int TradeId { get; set; }
        public string CapitalDealId { get; set; } = string.Empty;
        public string AccountId { get; set; } = string.Empty;
        public string Instrument { get; set; } = string.Empty;
        public string Direction { get; set; } = string.Empty;
        public decimal EntryPrice { get; set; }
        public DateTime EntryTime { get; set; }
        public decimal Size { get; set; }
        public DateTime? ExitTime { get; set; }
        public int RetryCount { get; set; }
        public int MaxRetries { get; set; } = MAX_RETRIES;
    }
}
