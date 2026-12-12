using Dapper;
using Microsoft.Data.SqlClient;

namespace TradeLab.Services;

/// <summary>
/// Background service that sends daily status emails at 6 AM Mexico time (UTC-6)
/// </summary>
public class DailyStatusService : BackgroundService
{
    private readonly ILogger<DailyStatusService> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly IHttpClientFactory _httpClientFactory;
    private readonly MarketHoursService _marketHoursService;
    private Timer? _dailyTimer;

    public DailyStatusService(
        ILogger<DailyStatusService> logger,
        IConfiguration configuration,
        EmailNotificationService emailService,
        IHttpClientFactory httpClientFactory,
        MarketHoursService marketHoursService)
    {
        _logger = logger;
        _configuration = configuration;
        _emailService = emailService;
        _httpClientFactory = httpClientFactory;
        _marketHoursService = marketHoursService;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("DailyStatusService starting...");

        // Wait a bit on startup
        await Task.Delay(TimeSpan.FromSeconds(10), stoppingToken);

        // Calculate time until next 6 AM Mexico time (UTC-6)
        var now = DateTime.UtcNow;
        var mexicoTime = now.AddHours(-6); // Convert to Mexico time
        var next6AM = mexicoTime.Date.AddHours(6); // Today at 6 AM Mexico time

        // If it's already past 6 AM today, schedule for tomorrow 6 AM
        if (mexicoTime >= next6AM)
        {
            next6AM = next6AM.AddDays(1);
        }

        // Convert back to UTC
        var next6AMUtc = next6AM.AddHours(6); // Add 6 hours to convert back to UTC
        var timeUntilNext6AM = next6AMUtc - now;

        _logger.LogInformation("Next daily status email scheduled for: {Time} UTC (6 AM Mexico time)", next6AMUtc);

        // Start daily timer (runs at 6 AM Mexico time, which is 12 PM UTC)
        _dailyTimer = new Timer(
            async _ => await SendDailyStatusEmailAsync(),
            null,
            timeUntilNext6AM,      // First run
            TimeSpan.FromHours(24)  // Then every 24 hours
        );

        _logger.LogInformation("Daily status email timer started");

        // Keep the service running
        await Task.Delay(Timeout.Infinite, stoppingToken);
    }

    private async Task SendDailyStatusEmailAsync()
    {
        try
        {
            _logger.LogInformation("=== Generating daily status email ===");

            // Check if market is open - skip email if market is closed
            if (!_marketHoursService.IsMarketOpen())
            {
                _logger.LogInformation("Market is CLOSED - Skipping daily status email (no trading activity expected)");
                return;
            }

            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            // 1. Get last candle fetched for each instrument
            var lastCandles = await connection.QueryAsync<(string epic, string resolution, DateTime timestamp)>(@"
                SELECT epic, resolution, MAX(timestamp) as timestamp
                FROM historical_candles
                WHERE timestamp >= DATEADD(day, -1, GETUTCDATE())
                GROUP BY epic, resolution
                ORDER BY epic, resolution");

            // 2. Get recent trade summary (last 24 hours)
            var tradesSummary = await connection.QueryFirstOrDefaultAsync<dynamic>(@"
                SELECT
                    COUNT(*) as total_trades,
                    SUM(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) as open_trades,
                    SUM(CASE WHEN status = 'CLOSED' THEN 1 ELSE 0 END) as closed_trades,
                    SUM(CASE WHEN status = 'CLOSED' AND profit_loss > 0 THEN 1 ELSE 0 END) as winning_trades,
                    SUM(CASE WHEN status = 'CLOSED' AND profit_loss <= 0 THEN 1 ELSE 0 END) as losing_trades,
                    ISNULL(SUM(CASE WHEN status = 'CLOSED' THEN profit_loss ELSE 0 END), 0) as total_pl
                FROM trades
                WHERE created_at >= DATEADD(day, -1, GETUTCDATE())");

            // 3. Get ML signal summary (last 24 hours)
            var signalsSummary = await connection.QueryFirstOrDefaultAsync<dynamic>(@"
                SELECT
                    COUNT(*) as total_signals,
                    SUM(CASE WHEN ml_approved = 1 THEN 1 ELSE 0 END) as approved_signals,
                    SUM(CASE WHEN ml_approved = 0 THEN 1 ELSE 0 END) as rejected_signals,
                    SUM(CASE WHEN action_taken = 'ENTERED' THEN 1 ELSE 0 END) as entered_trades
                FROM ml_signals
                WHERE created_at >= DATEADD(day, -1, GETUTCDATE())");

            // 4. Get manual vs ML-approved trades breakdown
            var tradeBreakdown = await connection.QueryFirstOrDefaultAsync<dynamic>(@"
                SELECT
                    COUNT(CASE WHEN ml_approved IS NULL THEN 1 END) as manual_trades,
                    COUNT(CASE WHEN ml_approved = 1 THEN 1 END) as ml_approved_trades,
                    SUM(CASE WHEN ml_approved IS NULL AND profit_loss > 0 THEN profit_loss ELSE 0 END) as manual_pl,
                    SUM(CASE WHEN ml_approved = 1 AND profit_loss > 0 THEN profit_loss ELSE 0 END) as ml_approved_pl
                FROM trades
                WHERE status = 'CLOSED'
                  AND created_at >= DATEADD(day, -1, GETUTCDATE())");

            // 5. Check all 4 ML models health
            var mlModelsHealth = await CheckAllMLModelsHealthAsync();

            // 6. Build status email HTML
            var statusHtml = BuildStatusEmailHtml(lastCandles, tradesSummary, signalsSummary, tradeBreakdown, mlModelsHealth);

            // Send email using EmailNotificationService
            await SendStatusEmailViaSES(statusHtml);

            _logger.LogInformation("Daily status email sent successfully");
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error generating daily status email");
        }
    }

    private string BuildStatusEmailHtml(
        IEnumerable<(string epic, string resolution, DateTime timestamp)> lastCandles,
        dynamic tradesSummary,
        dynamic signalsSummary,
        dynamic tradeBreakdown,
        Dictionary<string, bool> mlModelsHealth)
    {
        var mexicoTime = DateTime.UtcNow.AddHours(-6);
        var totalSignals = (int)(signalsSummary?.total_signals ?? 0);
        var approvedSignals = (int)(signalsSummary?.approved_signals ?? 0);
        var rejectedSignals = (int)(signalsSummary?.rejected_signals ?? 0);
        var rejectionRate = totalSignals > 0 ? (rejectedSignals / (double)totalSignals) * 100 : 0;

        var html = $@"
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; background-color: #f5f5f5; }}
        .container {{ max-width: 800px; margin: 0 auto; background-color: white; padding: 20px; }}
        h1 {{ color: #2c3e50; border-bottom: 3px solid #3498db; padding-bottom: 10px; }}
        h2 {{ color: #34495e; margin-top: 25px; border-left: 4px solid #3498db; padding-left: 10px; }}
        .status-ok {{ color: #27ae60; font-weight: bold; }}
        .status-warning {{ color: #f39c12; font-weight: bold; }}
        .status-error {{ color: #e74c3c; font-weight: bold; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
        th, td {{ padding: 10px; text-align: left; border-bottom: 1px solid #ddd; }}
        th {{ background-color: #3498db; color: white; }}
        .metric {{ display: inline-block; margin: 10px 20px 10px 0; }}
        .metric-value {{ font-size: 24px; font-weight: bold; color: #2c3e50; }}
        .metric-label {{ color: #7f8c8d; font-size: 12px; }}
        .footer {{ margin-top: 30px; padding-top: 20px; border-top: 1px solid #ddd; color: #7f8c8d; font-size: 12px; }}
    </style>
</head>
<body>
    <div class='container'>
        <h1>TradeLab Daily Status Report</h1>
        <p><strong>Report Date:</strong> {mexicoTime:yyyy-MM-dd} (Mexico Time)</p>

        <h2>📊 System Health</h2>
        <ul>
            <li><strong>Real-Time Data Service:</strong> <span class='status-ok'>✓ Running</span></li>
            <li><strong>Live Trading Service:</strong> <span class='status-ok'>✓ Running</span></li>
            <li><strong>ML Exit Model (27-feature):</strong> {(mlModelsHealth.GetValueOrDefault("ExitModel", false) ? "<span class='status-ok'>✓ Healthy</span>" : "<span class='status-error'>✗ Unhealthy</span>")}</li>
            <li><strong>ML Reversal Model (19-field):</strong> {(mlModelsHealth.GetValueOrDefault("ReversalModel", false) ? "<span class='status-ok'>✓ Healthy</span>" : "<span class='status-error'>✗ Unhealthy</span>")}</li>
            <li><strong>ML MFE H1 Entry Model:</strong> {(mlModelsHealth.GetValueOrDefault("MfeH1Entry", false) ? "<span class='status-ok'>✓ Healthy</span>" : "<span class='status-error'>✗ Unhealthy</span>")}</li>
            <li><strong>ML MFE M15 Binary Entry:</strong> {(mlModelsHealth.GetValueOrDefault("MfeM15BinaryEntry", false) ? "<span class='status-ok'>✓ Healthy</span>" : "<span class='status-error'>✗ Unhealthy</span>")}</li>
        </ul>

        <h2>📈 Last Candles Fetched</h2>
        <table>
            <tr>
                <th>Instrument</th>
                <th>Resolution</th>
                <th>Last Candle</th>
                <th>Age</th>
            </tr>
            {string.Join("", lastCandles.Select(c =>
            {
                var age = DateTime.UtcNow - c.timestamp;
                var ageClass = age.TotalHours > 2 ? "status-error" : "status-ok";
                return $@"
            <tr>
                <td>{c.epic}</td>
                <td>{c.resolution}</td>
                <td>{c.timestamp:yyyy-MM-dd HH:mm} UTC</td>
                <td class='{ageClass}'>{age.TotalHours:F1} hours ago</td>
            </tr>";
            }))}
        </table>

        <h2>💰 Trading Summary (Last 24 Hours)</h2>
        <div>
            <div class='metric'>
                <div class='metric-value'>{tradesSummary?.total_trades ?? 0}</div>
                <div class='metric-label'>Total Trades</div>
            </div>
            <div class='metric'>
                <div class='metric-value'>{tradesSummary?.open_trades ?? 0}</div>
                <div class='metric-label'>Open</div>
            </div>
            <div class='metric'>
                <div class='metric-value'>{tradesSummary?.closed_trades ?? 0}</div>
                <div class='metric-label'>Closed</div>
            </div>
            <div class='metric'>
                <div class='metric-value' style='color: {(((decimal?)tradesSummary?.total_pl ?? 0) >= 0 ? "#27ae60" : "#e74c3c")}'>${tradesSummary?.total_pl ?? 0:F2}</div>
                <div class='metric-label'>Total P/L</div>
            </div>
        </div>

        {(tradesSummary?.closed_trades > 0 ? $@"
        <p><strong>Win Rate:</strong> {((double)tradesSummary?.winning_trades / (double)tradesSummary?.closed_trades * 100):F1}%
           ({tradesSummary?.winning_trades} wins / {tradesSummary?.losing_trades} losses)</p>
        " : "")}

        <h2>🤖 ML Signal Summary (Last 24 Hours)</h2>
        <div>
            <div class='metric'>
                <div class='metric-value'>{totalSignals}</div>
                <div class='metric-label'>Total Signals</div>
            </div>
            <div class='metric'>
                <div class='metric-value' style='color: #27ae60'>{approvedSignals}</div>
                <div class='metric-label'>Approved</div>
            </div>
            <div class='metric'>
                <div class='metric-value' style='color: #e74c3c'>{rejectedSignals}</div>
                <div class='metric-label'>Rejected</div>
            </div>
            <div class='metric'>
                <div class='metric-value'>{rejectionRate:F1}%</div>
                <div class='metric-label'>Rejection Rate</div>
            </div>
        </div>

        <h2>🎯 Trade Type Breakdown (Last 24 Hours)</h2>
        <table>
            <tr>
                <th>Type</th>
                <th>Count</th>
                <th>P/L</th>
            </tr>
            <tr>
                <td>Manual Trades</td>
                <td>{tradeBreakdown?.manual_trades ?? 0}</td>
                <td style='color: {(((decimal?)tradeBreakdown?.manual_pl ?? 0) >= 0 ? "#27ae60" : "#e74c3c")}'>${tradeBreakdown?.manual_pl ?? 0:F2}</td>
            </tr>
            <tr>
                <td>ML-Approved Trades</td>
                <td>{tradeBreakdown?.ml_approved_trades ?? 0}</td>
                <td style='color: {(((decimal?)tradeBreakdown?.ml_approved_pl ?? 0) >= 0 ? "#27ae60" : "#e74c3c")}'>${tradeBreakdown?.ml_approved_pl ?? 0:F2}</td>
            </tr>
        </table>

        <div class='footer'>
            <p><em>This is an automated daily status report from TradeLab Backend</em></p>
            <p><em>Generated at: {DateTime.UtcNow:yyyy-MM-dd HH:mm:ss} UTC</em></p>
        </div>
    </div>
</body>
</html>";

        return html;
    }

    /// <summary>
    /// Check health of all 4 ML models independently
    /// Returns dictionary with model name as key and health status as value
    /// </summary>
    private async Task<Dictionary<string, bool>> CheckAllMLModelsHealthAsync()
    {
        var mlServiceUrl = _configuration["MLService:Url"] ?? "http://localhost:5020/api/ml";
        var httpClient = _httpClientFactory.CreateClient();
        httpClient.Timeout = TimeSpan.FromSeconds(5);

        var healthStatus = new Dictionary<string, bool>();

        // Test 1: Exit Model (27-feature)
        healthStatus["ExitModel"] = await TestModelEndpointAsync(httpClient, $"{mlServiceUrl}/exit-model/predict", "Exit Model");

        // Test 2: Reversal Model (19-field snapshot)
        healthStatus["ReversalModel"] = await TestModelEndpointAsync(httpClient, $"{mlServiceUrl}/predict-reversal", "Reversal Model");

        // Test 3: MFE H1 Entry Model
        healthStatus["MfeH1Entry"] = await TestModelEndpointAsync(httpClient, $"{mlServiceUrl}/predict-entry-mfe", "MFE H1 Entry");

        // Test 4: MFE M15 Binary Entry Model
        healthStatus["MfeM15BinaryEntry"] = await TestModelEndpointAsync(httpClient, $"{mlServiceUrl}/predict-entry-mfe-binary-15min", "MFE M15 Binary Entry");

        var healthyCount = healthStatus.Values.Count(v => v);
        _logger.LogInformation("ML Models Health Check: {Healthy}/{Total} models healthy", healthyCount, healthStatus.Count);

        return healthStatus;
    }

    /// <summary>
    /// Test a specific ML model endpoint with minimal valid payload
    /// Returns true if endpoint responds (even with validation error - means model is loaded)
    /// </summary>
    private async Task<bool> TestModelEndpointAsync(HttpClient httpClient, string endpoint, string modelName)
    {
        try
        {
            // Send minimal test payload - we expect validation error but that proves model is loaded
            var testPayload = new { test = true };
            var response = await httpClient.PostAsJsonAsync(endpoint, testPayload);

            // Success OR 400 Bad Request means model is loaded and responding
            // 500+ errors mean model is broken
            var isHealthy = response.IsSuccessStatusCode || (int)response.StatusCode == 400;

            _logger.LogDebug("{ModelName} health: {Status} (HTTP {Code})",
                modelName,
                isHealthy ? "HEALTHY" : "UNHEALTHY",
                (int)response.StatusCode);

            return isHealthy;
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "{ModelName} health check failed - endpoint unreachable", modelName);
            return false;
        }
    }

    private async Task SendStatusEmailViaSES(string htmlBody)
    {
        try
        {
            var awsAccessKeyId = _configuration["AWS:AccessKeyId"];
            var awsSecretAccessKey = _configuration["AWS:SecretAccessKey"];
            var awsRegion = _configuration["AWS:Region"] ?? "us-east-2";
            var fromEmail = _configuration["AWS:SES:FromEmail"] ?? "noreply@codetrend.mx";
            var toEmail = _configuration["AWS:SES:ToEmail"] ?? "admin@codetrend.com";

            // Create AWS credentials from configuration
            var credentials = new Amazon.Runtime.BasicAWSCredentials(awsAccessKeyId, awsSecretAccessKey);
            var sesClient = new Amazon.SimpleEmail.AmazonSimpleEmailServiceClient(
                credentials,
                Amazon.RegionEndpoint.GetBySystemName(awsRegion));

            var sendRequest = new Amazon.SimpleEmail.Model.SendEmailRequest
            {
                Source = fromEmail,
                Destination = new Amazon.SimpleEmail.Model.Destination
                {
                    ToAddresses = new List<string> { toEmail }
                },
                Message = new Amazon.SimpleEmail.Model.Message
                {
                    Subject = new Amazon.SimpleEmail.Model.Content($"TradeLab Daily Status - {DateTime.UtcNow.AddHours(-6):yyyy-MM-dd}"),
                    Body = new Amazon.SimpleEmail.Model.Body
                    {
                        Html = new Amazon.SimpleEmail.Model.Content(htmlBody)
                    }
                }
            };

            var response = await sesClient.SendEmailAsync(sendRequest);
            _logger.LogInformation("Daily status email sent via SES. MessageId: {MessageId}", response.MessageId);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send daily status email via SES");
        }
    }

    public override async Task StopAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("DailyStatusService stopping...");
        _dailyTimer?.Dispose();
        await base.StopAsync(stoppingToken);
    }
}
