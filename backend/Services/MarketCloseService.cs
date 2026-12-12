using Dapper;
using Microsoft.Data.SqlClient;

namespace TradeLab.Services;

/// <summary>
/// Background service that sends trading summary email at market close (1 PM Mexico = 19:00 UTC on Fridays)
/// </summary>
public class MarketCloseService : BackgroundService
{
    private readonly ILogger<MarketCloseService> _logger;
    private readonly IConfiguration _configuration;
    private readonly EmailNotificationService _emailService;
    private readonly MarketHoursService _marketHoursService;
    private Timer? _dailyTimer;

    // Friendly model name mapping
    private static readonly Dictionary<string, string> ModelDisplayNames = new(StringComparer.OrdinalIgnoreCase)
    {
        { "GASBERT_DualEvent_Hybrid_v0", "GASBERT" },
        { "USOII_GlobalEvent_Classifier_v0", "USOII" },
        { "LOI_GlobalEvent_Classifier_v0", "LOI" },
        { "GOI_GlobalEvent_Classifier_v0", "GOI" },
        { "SILVIO_GlobalEvent_Classifier_v0", "SILVIO" },
        { "RUS_GlobalEvent_Classifier_v0", "RUS" },
    };

    public MarketCloseService(
        ILogger<MarketCloseService> logger,
        IConfiguration configuration,
        EmailNotificationService emailService,
        MarketHoursService marketHoursService)
    {
        _logger = logger;
        _configuration = configuration;
        _emailService = emailService;
        _marketHoursService = marketHoursService;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("MarketCloseService starting...");

        // Wait a bit on startup
        await Task.Delay(TimeSpan.FromSeconds(10), stoppingToken);

        // Calculate time until next 1 PM Mexico (19:00 UTC)
        var now = DateTime.UtcNow;
        var nextCloseUtc = now.Date.AddHours(19); // 1 PM Mexico = 19:00 UTC

        // If it's already past 19:00 today, schedule for tomorrow
        if (now >= nextCloseUtc)
        {
            nextCloseUtc = nextCloseUtc.AddDays(1);
        }

        var timeUntilNextClose = nextCloseUtc - now;

        _logger.LogInformation("Next market close summary email scheduled for: {Time} UTC (1 PM Mexico)", nextCloseUtc);

        // Start daily timer (runs at 1 PM Mexico = 19:00 UTC)
        _dailyTimer = new Timer(
            async _ => await SendMarketCloseSummaryEmailAsync(),
            null,
            timeUntilNextClose,    // First run
            TimeSpan.FromHours(24)  // Then every 24 hours
        );

        _logger.LogInformation("Market close summary email timer started");

        // Keep the service running
        await Task.Delay(Timeout.Infinite, stoppingToken);
    }

    private static string GetModelDisplayName(string? modelVersion, string? timeframe)
    {
        // H1 MFE ML trades have timeframe=HOUR_MFE_ML, no ml_model_version
        if (timeframe == "HOUR_MFE_ML")
            return "H1 MFE ML";

        if (!string.IsNullOrEmpty(modelVersion) && ModelDisplayNames.TryGetValue(modelVersion, out var displayName))
            return displayName;

        // Fallback: use the model version or timeframe as-is
        return modelVersion ?? timeframe ?? "Unknown";
    }

    private async Task SendMarketCloseSummaryEmailAsync()
    {
        try
        {
            var now = DateTime.UtcNow;
            var dayOfWeek = now.DayOfWeek;

            // Skip weekends entirely
            if (dayOfWeek == DayOfWeek.Saturday || (dayOfWeek == DayOfWeek.Sunday && now.Hour < 23))
            {
                _logger.LogInformation("Market was CLOSED today (weekend) - Skipping weekly summary email");
                return;
            }

            // Only send on Fridays - weekly summary (Mon-Fri)
            if (dayOfWeek != DayOfWeek.Friday)
            {
                _logger.LogInformation("Weekly summary only sends on Fridays - today is {Day}, skipping", dayOfWeek);
                return;
            }

            _logger.LogInformation("=== Generating WEEKLY summary email (Friday) ===");

            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            var todayMexicoTime = DateTime.UtcNow.AddHours(-6);

            // Calculate Monday of this week (start of trading week)
            var daysFromMonday = ((int)todayMexicoTime.DayOfWeek - (int)DayOfWeek.Monday + 7) % 7;
            var mondayDate = todayMexicoTime.Date.AddDays(-daysFromMonday);
            var fridayDate = todayMexicoTime.Date;

            // 1. Get invested capital and units from fund_transactions
            var totalInvested = await connection.ExecuteScalarAsync<decimal?>(@"
                SELECT ISNULL(
                    SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN amount
                             WHEN transaction_type = 'WITHDRAWAL' THEN -amount
                             ELSE 0 END), 0)
                FROM fund_transactions") ?? 0m;

            var totalUnits = await connection.ExecuteScalarAsync<decimal?>(@"
                SELECT ISNULL(
                    SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted
                             WHEN transaction_type = 'WITHDRAWAL' THEN -units_transacted
                             ELSE 0 END), 0)
                FROM fund_transactions") ?? 0m;

            // 2. Get ALL trades for the week (Monday through Friday) — include ml_model_version
            var weekTrades = await connection.QueryAsync<dynamic>(@"
                SELECT
                    trade_id, instrument, direction, entry_price, exit_price, size,
                    profit_loss, entry_reason, exit_reason, status,
                    entry_time, exit_time, account_id, timeframe, ml_model_version
                FROM trades
                WHERE CAST(entry_time AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) >= @MondayDate
                  AND CAST(entry_time AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) <= @FridayDate
                ORDER BY entry_time ASC",
                new { MondayDate = mondayDate, FridayDate = fridayDate });

            var allWeekTrades = weekTrades.ToList();

            // Filter to system trades only (exclude manual account)
            var manualAccountId = _configuration["CapitalCom:ManualAccountId"] ?? "299087495130306062";
            var systemTrades = allWeekTrades
                .Where(t => !string.IsNullOrEmpty((string)(t.account_id ?? "")) && (string)(t.account_id ?? "") != manualAccountId)
                .ToList();

            // 2b. Pull experimental scout trades up-front so daily breakdown can merge them.
            // (Used by both the per-day loop below AND the Structural Agents section later.)
            var experimentalTrades = (await connection.QueryAsync<dynamic>(@"
                SELECT trade_id, instrument, direction, size, profit_loss, status,
                       created_at, closed_at
                FROM experimental_trades
                WHERE CAST(created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) >= @MondayDate
                  AND CAST(created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) <= @FridayDate
                  AND status != 'REJECTED'",
                new { MondayDate = mondayDate, FridayDate = fridayDate })).ToList();

            // 3. Build daily breakdown (Mon-Fri), skipping days with no trades.
            // Combines ML model trades + experimental scout trades — both represent real
            // activity on the same Capital.com account.
            var dailySummaries = new List<DailySummary>();
            for (int d = 0; d < 5; d++) // Mon=0 to Fri=4
            {
                var dayDate = mondayDate.AddDays(d);
                var dayMlTrades = systemTrades
                    .Where(t =>
                    {
                        DateTime entryTime = t.entry_time;
                        var entryMexico = entryTime.AddHours(-6);
                        return entryMexico.Date == dayDate;
                    }).ToList();
                var dayExpTrades = experimentalTrades
                    .Where(t =>
                    {
                        DateTime createdAt = t.created_at;
                        var createdMexico = createdAt.AddHours(-6);
                        return createdMexico.Date == dayDate;
                    }).ToList();

                var totalCount = dayMlTrades.Count + dayExpTrades.Count;
                if (totalCount == 0) continue;

                var mlClosedDay = dayMlTrades.Where(t => t.status == "CLOSED").ToList();
                var expClosedDay = dayExpTrades.Where(t => t.status == "CLOSED" && t.profit_loss != null).ToList();

                var wins = mlClosedDay.Where(t => t.profit_loss > 0).Count()
                         + expClosedDay.Where(t => (decimal)t.profit_loss > 0).Count();
                var losses = mlClosedDay.Where(t => t.profit_loss <= 0).Count()
                           + expClosedDay.Where(t => (decimal)t.profit_loss <= 0).Count();
                var dayPL = (mlClosedDay.Any() ? mlClosedDay.Sum(t => (decimal)t.profit_loss) : 0m)
                          + (expClosedDay.Any() ? expClosedDay.Sum(t => (decimal)t.profit_loss) : 0m);

                dailySummaries.Add(new DailySummary
                {
                    Date = dayDate,
                    TotalTrades = totalCount,
                    Wins = wins,
                    Losses = losses,
                    TotalPL = dayPL
                });
            }

            // 3b. Build per-instrument Structural Agents weekly summary from the
            // experimentalTrades list fetched in step 2b above.
            var agentSummaries = experimentalTrades
                .GroupBy(t => (string)(t.instrument ?? "UNKNOWN"))
                .Select(g =>
                {
                    var trades = g.ToList();
                    var closed = trades.Where(t => t.status == "CLOSED").ToList();
                    var open = trades.Where(t => t.status == "OPEN").ToList();
                    var wins = closed.Where(t => t.profit_loss != null && (decimal)t.profit_loss > 0).ToList();
                    var lossTrades = closed.Where(t => t.profit_loss != null && (decimal)t.profit_loss <= 0).ToList();
                    return new AgentSummary
                    {
                        Instrument = g.Key,
                        DisplayName = GetAgentDisplayName(g.Key),
                        Size = (decimal)(trades.First().size ?? 0m),
                        TotalTrades = trades.Count,
                        ClosedTrades = closed.Count,
                        OpenTrades = open.Count,
                        Wins = wins.Count,
                        Losses = lossTrades.Count,
                        WinRate = closed.Count > 0 ? ((double)wins.Count / closed.Count) * 100 : 0,
                        TotalPL = closed.Where(t => t.profit_loss != null).Sum(t => (decimal)t.profit_loss),
                    };
                })
                .OrderByDescending(a => a.TotalPL)
                .ToList();

            var agentWeekPL = agentSummaries.Sum(a => a.TotalPL);

            // 4. Build per-model weekly summaries
            var modelSummaries = new List<ModelSummary>();

            // Group trades by model: use ml_model_version for event entry, timeframe for H1 MFE ML
            var tradesByModel = systemTrades
                .GroupBy(t =>
                {
                    string timeframe = t.timeframe ?? "";
                    string modelVersion = t.ml_model_version ?? "";

                    if (timeframe == "HOUR_MFE_ML")
                        return "HOUR_MFE_ML";

                    return !string.IsNullOrEmpty(modelVersion) ? modelVersion : timeframe;
                });

            foreach (var group in tradesByModel)
            {
                var trades = group.ToList();
                var closed = trades.Where(t => t.status == "CLOSED").ToList();
                var open = trades.Where(t => t.status == "OPEN").ToList();
                var wins = closed.Where(t => t.profit_loss > 0).ToList();
                var lossTrades = closed.Where(t => t.profit_loss <= 0).ToList();

                // Get display name
                string timeframe = trades.First().timeframe ?? "";
                string modelVersion = trades.First().ml_model_version ?? "";
                var displayName = GetModelDisplayName(modelVersion, timeframe);

                modelSummaries.Add(new ModelSummary
                {
                    ModelKey = group.Key,
                    DisplayName = displayName,
                    Size = (decimal)(trades.First().size ?? 0m),
                    TotalTrades = trades.Count,
                    ClosedTrades = closed.Count,
                    OpenTrades = open.Count,
                    Wins = wins.Count,
                    Losses = lossTrades.Count,
                    WinRate = closed.Count > 0 ? ((double)wins.Count / closed.Count) * 100 : 0,
                    TotalPL = closed.Any() ? closed.Sum(t => (decimal)t.profit_loss) : 0,
                });
            }

            // Sort by P/L descending
            modelSummaries = modelSummaries.OrderByDescending(m => m.TotalPL).ToList();

            // 5. Grand totals for the week — combines ML model trades + experimental scout
            var mlClosed = systemTrades.Where(t => t.status == "CLOSED").ToList();
            var mlClosedPL = mlClosed.Any() ? mlClosed.Sum(t => (decimal)t.profit_loss) : 0m;
            var mlClosedWins = mlClosed.Where(t => t.profit_loss > 0).Count();
            var mlClosedLosses = mlClosed.Where(t => t.profit_loss <= 0).Count();

            var expClosed = experimentalTrades.Where(t => t.status == "CLOSED" && t.profit_loss != null).ToList();
            var expClosedPL = expClosed.Any() ? expClosed.Sum(t => (decimal)t.profit_loss) : 0m;
            var expClosedWins = expClosed.Where(t => (decimal)t.profit_loss > 0).Count();
            var expClosedLosses = expClosed.Where(t => (decimal)t.profit_loss <= 0).Count();

            var grandTotalPL = mlClosedPL + expClosedPL;
            var grandTotalTrades = systemTrades.Count + experimentalTrades.Count;
            var grandTotalOpen = systemTrades.Count(t => t.status == "OPEN")
                                 + experimentalTrades.Count(t => t.status == "OPEN");
            var grandTotalWins = mlClosedWins + expClosedWins;
            var grandTotalLosses = mlClosedLosses + expClosedLosses;
            var grandClosedCount = mlClosed.Count + expClosed.Count;
            var grandWinRate = grandClosedCount > 0 ? ((double)grandTotalWins / grandClosedCount) * 100 : 0;

            // 5b. Query all-time cumulative P/L for actual account balance.
            // Includes ML model trades (historical) + ALL experimental trades, so the balance
            // stays accurate as we transition from ML-only to ML-off / experimental-only operation.
            var mlAllTimePL = await connection.ExecuteScalarAsync<decimal?>(@"
                SELECT ISNULL(SUM(profit_loss), 0)
                FROM trades
                WHERE status = 'CLOSED'
                  AND profit_loss IS NOT NULL
                  AND account_id != @ManualAccountId
                  AND timeframe IN ('HOUR_MFE_ML', 'HOUR_EVENT_ENTRY')",
                new { ManualAccountId = manualAccountId }) ?? 0m;
            var expAllTimePL = await connection.ExecuteScalarAsync<decimal?>(@"
                SELECT ISNULL(SUM(profit_loss), 0)
                FROM experimental_trades
                WHERE status = 'CLOSED' AND profit_loss IS NOT NULL") ?? 0m;
            var allTimeCumulativePL = mlAllTimePL + expAllTimePL;

            // 6. Load investor data from fund_transactions
            var totalFundValue = totalInvested + allTimeCumulativePL;
            var navPerUnit = totalUnits > 0 ? totalFundValue / totalUnits : 1m;

            var investorData = await connection.QueryAsync<dynamic>(@"
                SELECT
                    investor_name,
                    SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN amount ELSE 0 END) -
                    SUM(CASE WHEN transaction_type = 'WITHDRAWAL' THEN amount ELSE 0 END) AS net_invested,
                    SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted ELSE 0 END) -
                    SUM(CASE WHEN transaction_type = 'WITHDRAWAL' THEN units_transacted ELSE 0 END) AS units_owned
                FROM fund_transactions
                GROUP BY investor_name");

            var partners = investorData.Select(row => new PartnerConfig
            {
                Name = (string)row.investor_name,
                NetInvested = (decimal)row.net_invested,
                UnitsOwned = (decimal)row.units_owned,
                Pct = totalUnits > 0 ? ((decimal)row.units_owned / totalUnits) * 100m : 0m,
            }).ToList();

            // 7. Query week fund transactions (deposits/withdrawals this week)
            var weekFundTx = (await connection.QueryAsync<WeekFundTransaction>(@"
                SELECT investor_name AS InvestorName, transaction_type AS TransactionType,
                       amount AS Amount, units_transacted AS UnitsTransacted,
                       nav_at_transaction AS NavAtTransaction, transaction_date AS TransactionDate, notes AS Notes
                FROM fund_transactions
                WHERE CAST(transaction_date AS DATE) >= @MondayDate
                  AND CAST(transaction_date AS DATE) <= @FridayDate
                ORDER BY transaction_date ASC",
                new { MondayDate = mondayDate, FridayDate = fridayDate })).ToList();

            // 8. Send ONE personalized email per investor.
            //    Fund-wide numbers stay identical (account overview, agents, daily),
            //    only the "Investors Capital Share" section is filtered to just
            //    that recipient's row so investors don't see each other's balances.
            await SendPerInvestorWeeklyAsync(
                mondayDate, fridayDate,
                totalInvested, allTimeCumulativePL, grandTotalPL, grandTotalTrades, grandTotalOpen,
                grandTotalWins, grandTotalLosses, grandWinRate,
                modelSummaries, agentSummaries, dailySummaries, navPerUnit, partners, weekFundTx);

            _logger.LogInformation("Weekly summary email sent successfully for {Monday:MMM dd} - {Friday:MMM dd}", mondayDate, fridayDate);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error generating weekly summary email");
        }
    }

    private class PartnerConfig
    {
        public string Name { get; set; } = "";
        public decimal Pct { get; set; }
        public decimal NetInvested { get; set; }
        public decimal UnitsOwned { get; set; }
    }

    private class ModelSummary
    {
        public string ModelKey { get; set; } = "";
        public string DisplayName { get; set; } = "";
        public decimal Size { get; set; }
        public int TotalTrades { get; set; }
        public int ClosedTrades { get; set; }
        public int OpenTrades { get; set; }
        public int Wins { get; set; }
        public int Losses { get; set; }
        public double WinRate { get; set; }
        public decimal TotalPL { get; set; }
    }

    /// <summary>
    /// Per-instrument performance for the Structural Agents (experimental scout pipeline).
    /// Sourced from `experimental_trades`, which is independent of the ML `trades` table
    /// because the scout bypasses PositionMonitor + DCA to keep the experiment isolated.
    /// </summary>
    private class AgentSummary
    {
        public string Instrument { get; set; } = "";
        public string DisplayName { get; set; } = "";
        public decimal Size { get; set; }
        public int TotalTrades { get; set; }
        public int ClosedTrades { get; set; }
        public int OpenTrades { get; set; }
        public int Wins { get; set; }
        public int Losses { get; set; }
        public double WinRate { get; set; }
        public decimal TotalPL { get; set; }
    }

    private static readonly Dictionary<string, string> AgentInstrumentDisplay = new(StringComparer.OrdinalIgnoreCase)
    {
        { "NATURALGAS", "NG" },
        { "OIL_CRUDE", "OIL" },
        { "US500", "US500" },
    };

    private static string GetAgentDisplayName(string instrument)
    {
        return AgentInstrumentDisplay.TryGetValue(instrument, out var d) ? d : instrument;
    }

    private class DailySummary
    {
        public DateTime Date { get; set; }
        public int TotalTrades { get; set; }
        public int Wins { get; set; }
        public int Losses { get; set; }
        public decimal TotalPL { get; set; }
    }

    private class WeekFundTransaction
    {
        public string InvestorName { get; set; } = "";
        public string TransactionType { get; set; } = "";
        public decimal Amount { get; set; }
        public decimal UnitsTransacted { get; set; }
        public decimal NavAtTransaction { get; set; }
        public DateTime TransactionDate { get; set; }
        public string? Notes { get; set; }
    }

    private static string FormatSize(decimal size)
    {
        if (size % 1 == 0) return $"{size:F0}";
        // Trim trailing zeros: 0.1000000 -> "0.1", 0.08 -> "0.08"
        return size.ToString("G29");
    }

    private string BuildWeeklySummaryHtml(
        DateTime mondayDate,
        DateTime fridayDate,
        decimal totalInvested,
        decimal allTimeCumulativePL,
        decimal grandTotalPL,
        int grandTotalTrades,
        int grandTotalOpen,
        int grandTotalWins,
        int grandTotalLosses,
        double grandWinRate,
        List<ModelSummary> modelSummaries,
        List<AgentSummary> agentSummaries,
        List<DailySummary> dailySummaries,
        decimal navPerUnit,
        List<PartnerConfig> partners,
        List<WeekFundTransaction> weekFundTransactions)
    {
        string FormatMoney(decimal v) => v >= 0 ? $"${v:N2}" : $"-${Math.Abs(v):N2}";
        string FormatMoneySign(decimal v) => v >= 0 ? $"+${v:N2}" : $"-${Math.Abs(v):N2}";
        string FormatPct(double v) => v % 1 == 0 ? $"{v:F0}%" : $"{v:F1}%";

        // Personalize Account Overview + Capital Activity when there's exactly one recipient.
        // Fund-wide calculations (grand totals, models, agents, daily, NAV, record) are unchanged
        // so investors still see how the strategy performed as a whole.
        var recipient = partners.Count == 1 ? partners[0] : null;

        // Fund-wide totals — always needed either as the display value or as inputs
        // to the per-investor share calculation via navPerUnit.
        var fundCurrentBalance = totalInvested + allTimeCumulativePL;
        var fundPreviousBalance = fundCurrentBalance - grandTotalPL;
        var fundTotalUnits = navPerUnit > 0 ? fundCurrentBalance / navPerUnit : 0m;
        var previousNavPerUnit = fundTotalUnits > 0 ? fundPreviousBalance / fundTotalUnits : navPerUnit;

        decimal displayInvested, displayCurrentBalance, displayPreviousBalance, displayWeekPL;
        double displayWeeklyReturn;
        List<WeekFundTransaction> displayWeekFundTx;

        if (recipient != null)
        {
            // Recipient's mid-week capital activity: needed both to filter the visible
            // ledger and to back the previous-units figure out so week P/L excludes cash flows.
            displayWeekFundTx = weekFundTransactions
                .Where(t => string.Equals(t.InvestorName, recipient.Name, StringComparison.OrdinalIgnoreCase))
                .ToList();
            var recipientUnitDelta = displayWeekFundTx
                .Sum(t => t.TransactionType == "DEPOSIT" ? t.UnitsTransacted : -t.UnitsTransacted);
            var recipientCashDelta = displayWeekFundTx
                .Sum(t => t.TransactionType == "DEPOSIT" ? t.Amount : -t.Amount);
            var recipientPreviousUnits = recipient.UnitsOwned - recipientUnitDelta;

            displayInvested = recipient.NetInvested;
            displayCurrentBalance = recipient.UnitsOwned * navPerUnit;
            displayPreviousBalance = recipientPreviousUnits * previousNavPerUnit;
            displayWeekPL = displayCurrentBalance - displayPreviousBalance - recipientCashDelta;
            displayWeeklyReturn = displayPreviousBalance > 0
                ? ((double)displayWeekPL / (double)displayPreviousBalance) * 100
                : 0;
        }
        else
        {
            displayInvested = totalInvested;
            displayCurrentBalance = fundCurrentBalance;
            displayPreviousBalance = fundPreviousBalance;
            displayWeekPL = grandTotalPL;
            displayWeeklyReturn = fundPreviousBalance > 0
                ? ((double)grandTotalPL / (double)fundPreviousBalance) * 100
                : 0;
            displayWeekFundTx = weekFundTransactions;
        }

        var plColor = displayWeekPL >= 0 ? "#16a34a" : "#dc2626";
        var returnColor = displayWeeklyReturn >= 0 ? "#16a34a" : "#dc2626";
        var balanceColor = displayCurrentBalance >= displayInvested ? "#16a34a" : "#dc2626";
        var prevBalanceColor = displayPreviousBalance >= displayInvested ? "#16a34a" : "#dc2626";

        // --- Account Overview (stacked rows, generous padding) ---
        var accountOverviewHtml = $@"
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='margin-bottom: 32px; border-collapse: collapse;'>
            <tr>
                <td style='padding: 16px 20px; border-bottom: 1px solid #e5e7eb;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>Total Invested</td>
                            <td style='text-align: right; font-size: 18px; font-weight: 600; color: #1f2937;'>{FormatMoney(displayInvested)}</td>
                        </tr>
                    </table>
                </td>
            </tr>
            <tr>
                <td style='padding: 16px 20px; border-bottom: 1px solid #e5e7eb;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>Previous Balance</td>
                            <td style='text-align: right; font-size: 18px; font-weight: 600; color: {prevBalanceColor};'>{FormatMoney(displayPreviousBalance)}</td>
                        </tr>
                    </table>
                </td>
            </tr>
            <tr>
                <td style='padding: 16px 20px; border-bottom: 1px solid #e5e7eb;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>Week P/L</td>
                            <td style='text-align: right; font-size: 18px; font-weight: 600; color: {plColor};'>{FormatMoneySign(displayWeekPL)}</td>
                        </tr>
                    </table>
                </td>
            </tr>
            <tr>
                <td style='padding: 16px 20px; border-bottom: 1px solid #e5e7eb;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>Weekly Return</td>
                            <td style='text-align: right; font-size: 18px; font-weight: 600; color: {returnColor};'>{FormatPct(displayWeeklyReturn)}</td>
                        </tr>
                    </table>
                </td>
            </tr>
            <tr>
                <td style='padding: 16px 20px; border-bottom: 1px solid #e5e7eb;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>Current Balance</td>
                            <td style='text-align: right; font-size: 18px; font-weight: 600; color: {balanceColor};'>{FormatMoney(displayCurrentBalance)}</td>
                        </tr>
                    </table>
                </td>
            </tr>
            <tr>
                <td style='padding: 16px 20px; border-bottom: 1px solid #e5e7eb;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>NAV per Unit</td>
                            <td style='text-align: right; font-size: 18px; font-weight: 600; color: {(navPerUnit >= 1m ? "#16a34a" : "#dc2626")};'>${navPerUnit:F6}</td>
                        </tr>
                    </table>
                </td>
            </tr>
            <tr>
                <td style='padding: 16px 20px;'>
                    <table width='100%' cellpadding='0' cellspacing='0' border='0'>
                        <tr>
                            <td style='color: #6b7280; font-size: 13px;'>Record</td>
                            <td style='text-align: right; font-size: 16px; font-weight: 600; color: #1f2937;'>{grandTotalTrades} trades &mdash; {grandTotalWins}W / {grandTotalLosses}L &mdash; {FormatPct(grandWinRate)}</td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>";

        // --- Week Capital Activity (only if this recipient had deposits/withdrawals this week) ---
        var capitalActivityHtml = "";
        if (displayWeekFundTx.Count > 0)
        {
            var netDeposits = displayWeekFundTx.Where(t => t.TransactionType == "DEPOSIT").Sum(t => t.Amount);
            var netWithdrawals = displayWeekFundTx.Where(t => t.TransactionType == "WITHDRAWAL").Sum(t => t.Amount);
            var netCapitalChange = netDeposits - netWithdrawals;
            var capitalChangeColor = netCapitalChange >= 0 ? "#16a34a" : "#dc2626";
            var capitalChangeSign = netCapitalChange >= 0 ? "+" : "";

            var txRowsHtml = "";
            foreach (var tx in displayWeekFundTx)
            {
                var txColor = tx.TransactionType == "DEPOSIT" ? "#16a34a" : "#dc2626";
                var txLabel = tx.TransactionType == "DEPOSIT" ? "Deposit" : "Withdrawal";
                txRowsHtml += $@"
                <tr>
                    <td style='padding: 10px 16px; border-bottom: 1px solid #e5e7eb; color: #1f2937; font-size: 13px;'>{tx.TransactionDate:MMM d}</td>
                    <td style='padding: 10px 12px; border-bottom: 1px solid #e5e7eb; color: #1f2937; font-size: 13px;'>{tx.InvestorName}</td>
                    <td style='padding: 10px 12px; border-bottom: 1px solid #e5e7eb; color: {txColor}; font-weight: 600; font-size: 13px;'>{txLabel}</td>
                    <td style='padding: 10px 12px; border-bottom: 1px solid #e5e7eb; text-align: right; color: #1f2937; font-size: 13px;'>{FormatMoney(tx.Amount)}</td>
                    <td style='padding: 10px 12px; border-bottom: 1px solid #e5e7eb; text-align: right; color: #6b7280; font-size: 13px;'>{tx.UnitsTransacted:N2}</td>
                    <td style='padding: 10px 16px; border-bottom: 1px solid #e5e7eb; text-align: right; color: #6b7280; font-size: 13px;'>${tx.NavAtTransaction:F4}</td>
                </tr>";
            }

            capitalActivityHtml = $@"
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='margin-bottom: 8px; margin-top: 12px;'>
            <tr>
                <td style='font-size: 16px; font-weight: 700; color: #1f2937; padding: 0 0 4px 0;'>Week Capital Activity</td>
                <td style='text-align: right; font-size: 16px; font-weight: 700; color: {capitalChangeColor}; padding: 0 0 4px 0;'>{capitalChangeSign}{FormatMoney(netCapitalChange)}</td>
            </tr>
        </table>
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='border-collapse: collapse; margin-bottom: 32px; border: 1px solid #e5e7eb;'>
            <thead>
                <tr style='background-color: #f9fafb;'>
                    <th style='padding: 10px 16px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Date</th>
                    <th style='padding: 10px 12px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Investor</th>
                    <th style='padding: 10px 12px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Type</th>
                    <th style='padding: 10px 12px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Amount</th>
                    <th style='padding: 10px 12px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Units</th>
                    <th style='padding: 10px 16px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>NAV</th>
                </tr>
            </thead>
            <tbody>
                {txRowsHtml}
            </tbody>
        </table>";
        }

        // --- Model Performance Table (4 columns: Model, Size, Record, P/L) ---
        var modelRowsHtml = "";
        foreach (var model in modelSummaries)
        {
            var mPlColor = model.TotalPL >= 0 ? "#16a34a" : "#dc2626";
            var sizeDisplay = FormatSize(model.Size);
            modelRowsHtml += $@"
                <tr>
                    <td style='padding: 12px 16px; border-bottom: 1px solid #e5e7eb; font-weight: 600; color: #1f2937;'>{model.DisplayName}</td>
                    <td class='hide-mobile' style='padding: 12px 12px; border-bottom: 1px solid #e5e7eb; text-align: center; color: #6b7280;'>{sizeDisplay}</td>
                    <td style='padding: 12px 12px; border-bottom: 1px solid #e5e7eb; text-align: center; color: #1f2937; white-space: nowrap;'>{model.Wins}W/{model.Losses}L</td>
                    <td style='padding: 12px 16px; border-bottom: 1px solid #e5e7eb; text-align: right; color: {mPlColor}; font-weight: 600; white-space: nowrap;'>{FormatMoneySign(model.TotalPL)}</td>
                </tr>";
        }

        // Total row
        var totalPlColor = grandTotalPL >= 0 ? "#16a34a" : "#dc2626";
        modelRowsHtml += $@"
                <tr>
                    <td style='padding: 12px 16px; font-weight: 700; color: #1f2937;'>TOTAL</td>
                    <td class='hide-mobile' style='padding: 12px 12px;'></td>
                    <td style='padding: 12px 12px; text-align: center; font-weight: 700; color: #1f2937; white-space: nowrap;'>{grandTotalWins}W/{grandTotalLosses}L</td>
                    <td style='padding: 12px 16px; text-align: right; font-weight: 700; color: {totalPlColor}; white-space: nowrap;'>{FormatMoneySign(grandTotalPL)}</td>
                </tr>";

        var modelTableHtml = modelSummaries.Count > 0 ? $@"
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='margin-bottom: 8px; margin-top: 12px;'>
            <tr><td style='font-size: 16px; font-weight: 700; color: #1f2937; padding: 0 0 12px 0;'>Model Performance</td></tr>
        </table>
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='border-collapse: collapse; margin-bottom: 32px; border: 1px solid #e5e7eb;'>
            <thead>
                <tr style='background-color: #f9fafb;'>
                    <th style='padding: 10px 16px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Model</th>
                    <th class='hide-mobile' style='padding: 10px 12px; text-align: center; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Size</th>
                    <th style='padding: 10px 12px; text-align: center; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Record</th>
                    <th style='padding: 10px 16px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>P/L</th>
                </tr>
            </thead>
            <tbody>
                {modelRowsHtml}
            </tbody>
        </table>" : "";

        // --- Structural Agents (experimental scout, NG/OIL/US500) ---
        var agentRowsHtml = "";
        foreach (var agent in agentSummaries)
        {
            var aPlColor = agent.TotalPL >= 0 ? "#16a34a" : "#dc2626";
            var sizeDisplay = FormatSize(agent.Size);
            var openTag = agent.OpenTrades > 0
                ? $" <span style='font-size: 11px; color: #2563eb;'>({agent.OpenTrades} open)</span>"
                : "";
            agentRowsHtml += $@"
                <tr>
                    <td style='padding: 12px 16px; border-bottom: 1px solid #e5e7eb; font-weight: 600; color: #1f2937;'>{agent.DisplayName}{openTag}</td>
                    <td class='hide-mobile' style='padding: 12px 12px; border-bottom: 1px solid #e5e7eb; text-align: center; color: #6b7280;'>{sizeDisplay}</td>
                    <td style='padding: 12px 12px; border-bottom: 1px solid #e5e7eb; text-align: center; color: #1f2937; white-space: nowrap;'>{agent.Wins}W/{agent.Losses}L</td>
                    <td style='padding: 12px 16px; border-bottom: 1px solid #e5e7eb; text-align: right; color: {aPlColor}; font-weight: 600; white-space: nowrap;'>{FormatMoneySign(agent.TotalPL)}</td>
                </tr>";
        }
        var agentTotalPL = agentSummaries.Sum(a => a.TotalPL);
        var agentTotalWins = agentSummaries.Sum(a => a.Wins);
        var agentTotalLosses = agentSummaries.Sum(a => a.Losses);
        var agentTotalPlColor = agentTotalPL >= 0 ? "#16a34a" : "#dc2626";
        if (agentSummaries.Count > 1)
        {
            agentRowsHtml += $@"
                <tr>
                    <td style='padding: 12px 16px; font-weight: 700; color: #1f2937;'>TOTAL</td>
                    <td class='hide-mobile' style='padding: 12px 12px;'></td>
                    <td style='padding: 12px 12px; text-align: center; font-weight: 700; color: #1f2937; white-space: nowrap;'>{agentTotalWins}W/{agentTotalLosses}L</td>
                    <td style='padding: 12px 16px; text-align: right; font-weight: 700; color: {agentTotalPlColor}; white-space: nowrap;'>{FormatMoneySign(agentTotalPL)}</td>
                </tr>";
        }

        var agentTableHtml = agentSummaries.Count > 0 ? $@"
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='margin-bottom: 8px; margin-top: 12px;'>
            <tr>
                <td style='font-size: 16px; font-weight: 700; color: #1f2937; padding: 0 0 4px 0;'>Structural Agents</td>
            </tr>
            <tr>
                <td style='font-size: 12px; color: #6b7280; padding: 0 0 12px 0;'>LLM-driven structural scout (NG / OIL / US500) &mdash; bypasses PositionMonitor + DCA, separate execution path from the ML models above</td>
            </tr>
        </table>
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='border-collapse: collapse; margin-bottom: 32px; border: 1px solid #e5e7eb;'>
            <thead>
                <tr style='background-color: #f9fafb;'>
                    <th style='padding: 10px 16px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Instrument</th>
                    <th class='hide-mobile' style='padding: 10px 12px; text-align: center; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Size</th>
                    <th style='padding: 10px 12px; text-align: center; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Record</th>
                    <th style='padding: 10px 16px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>P/L</th>
                </tr>
            </thead>
            <tbody>
                {agentRowsHtml}
            </tbody>
        </table>" : "";

        // --- Daily Breakdown (day names only, date range in title) ---
        var dailyRowsHtml = "";
        foreach (var day in dailySummaries)
        {
            var dayPlColor = day.TotalPL >= 0 ? "#16a34a" : "#dc2626";
            dailyRowsHtml += $@"
                <tr>
                    <td style='padding: 12px 16px; border-bottom: 1px solid #e5e7eb; font-weight: 500; color: #1f2937;'>{day.Date:ddd}</td>
                    <td style='padding: 12px 12px; border-bottom: 1px solid #e5e7eb; text-align: center; color: #1f2937;'>{day.Wins}W / {day.Losses}L</td>
                    <td style='padding: 12px 16px; border-bottom: 1px solid #e5e7eb; text-align: right; color: {dayPlColor}; font-weight: 600;'>{FormatMoneySign(day.TotalPL)}</td>
                </tr>";
        }

        // Daily total row
        var dailyTotalPL = dailySummaries.Sum(d => d.TotalPL);
        var dailyTotalPlColor = dailyTotalPL >= 0 ? "#16a34a" : "#dc2626";
        var dailyTotalWins = dailySummaries.Sum(d => d.Wins);
        var dailyTotalLosses = dailySummaries.Sum(d => d.Losses);

        if (dailySummaries.Count > 1)
        {
            dailyRowsHtml += $@"
                <tr>
                    <td style='padding: 12px 16px; font-weight: 700; color: #1f2937;'>Total</td>
                    <td style='padding: 12px 12px; text-align: center; font-weight: 700; color: #1f2937;'>{dailyTotalWins}W / {dailyTotalLosses}L</td>
                    <td style='padding: 12px 16px; text-align: right; font-weight: 700; color: {dailyTotalPlColor};'>{FormatMoneySign(dailyTotalPL)}</td>
                </tr>";
        }

        var dailyTableHtml = dailySummaries.Count > 0 ? $@"
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='margin-bottom: 8px; margin-top: 12px;'>
            <tr><td style='font-size: 16px; font-weight: 700; color: #1f2937; padding: 0 0 12px 0;'>Daily Breakdown <span style='font-weight: 400; color: #6b7280; font-size: 13px;'>&mdash; {mondayDate:MMM dd} to {fridayDate:MMM dd}</span></td></tr>
        </table>
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='border-collapse: collapse; margin-bottom: 32px; border: 1px solid #e5e7eb;'>
            <thead>
                <tr style='background-color: #f9fafb;'>
                    <th style='padding: 10px 16px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Day</th>
                    <th style='padding: 10px 12px; text-align: center; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Record</th>
                    <th style='padding: 10px 16px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>P/L</th>
                </tr>
            </thead>
            <tbody>
                {dailyRowsHtml}
            </tbody>
        </table>" : "";

        // --- Investors Capital Share (all-time, 3 columns: Investor, Profit, Balance) ---
        var partnerRowsHtml = "";
        foreach (var partner in partners)
        {
            var partnerCurrentValue = partner.UnitsOwned * navPerUnit;
            var partnerProfit = partnerCurrentValue - partner.NetInvested;
            var partnerReturn = partner.NetInvested > 0 ? ((double)partnerProfit / (double)partner.NetInvested) * 100 : 0;
            var profitColor = partnerProfit >= 0 ? "#16a34a" : "#dc2626";

            partnerRowsHtml += $@"
                <tr>
                    <td style='padding: 14px 16px; border-bottom: 1px solid #e5e7eb; color: #1f2937;'>
                        <div style='font-weight: 600;'>{partner.Name}</div>
                        <div style='font-size: 12px; color: #6b7280; margin-top: 2px;'>{partner.Pct:F1}% &bull; Invested: {FormatMoney(partner.NetInvested)}</div>
                    </td>
                    <td style='padding: 14px 12px; border-bottom: 1px solid #e5e7eb; text-align: right; color: {profitColor}; font-weight: 600; font-size: 15px; white-space: nowrap;'>{FormatMoneySign(partnerProfit)}</td>
                    <td style='padding: 14px 16px; border-bottom: 1px solid #e5e7eb; text-align: right; color: #1f2937; font-weight: 600; font-size: 15px; white-space: nowrap;'>{FormatMoney(partnerCurrentValue)}</td>
                </tr>";
        }

        var partnerTableHtml = partners.Count > 0 ? $@"
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='margin-bottom: 8px; margin-top: 12px;'>
            <tr><td style='font-size: 16px; font-weight: 700; color: #1f2937; padding: 0 0 12px 0;'>Investors Capital Share</td></tr>
        </table>
        <table width='100%' cellpadding='0' cellspacing='0' border='0' style='border-collapse: collapse; margin-bottom: 32px; border: 1px solid #e5e7eb;'>
            <thead>
                <tr style='background-color: #f9fafb;'>
                    <th style='padding: 10px 16px; text-align: left; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Investor</th>
                    <th style='padding: 10px 12px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Profit</th>
                    <th style='padding: 10px 16px; text-align: right; font-size: 11px; color: #6b7280; text-transform: uppercase; font-weight: 600; border-bottom: 2px solid #e5e7eb;'>Balance</th>
                </tr>
            </thead>
            <tbody>
                {partnerRowsHtml}
            </tbody>
        </table>" : "";

        var tradingDays = dailySummaries.Count;

        var html = $@"
<!DOCTYPE html>
<html lang=""en"">
<head>
    <meta charset=""UTF-8"">
    <meta name=""viewport"" content=""width=device-width, initial-scale=1.0"">
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; background-color: #ffffff; margin: 0; padding: 0; color: #1f2937; -webkit-text-size-adjust: 100%; }}
        .wrapper {{ max-width: 640px; margin: 0 auto; padding: 0; }}
        .header {{ padding: 32px 24px 0 24px; }}
        .content {{ padding: 0 24px 32px 24px; }}
        .title {{ font-size: 22px; font-weight: 700; color: #1f2937; margin: 0 0 4px 0; }}
        .subtitle {{ font-size: 13px; color: #6b7280; margin: 0 0 28px 0; }}
        .divider {{ border: none; border-top: 2px solid #3b82f6; margin: 0 0 24px 0; }}
        .footer {{ padding: 24px; border-top: 1px solid #e5e7eb; color: #9ca3af; font-size: 12px; text-align: center; }}
        @media only screen and (max-width: 480px) {{
            .wrapper {{ width: 100% !important; }}
            .header, .content {{ padding-left: 16px !important; padding-right: 16px !important; }}
            td {{ font-size: 14px !important; }}
            th {{ font-size: 10px !important; }}
            .hide-mobile {{ display: none !important; }}
        }}
    </style>
</head>
<body>
    <div class='wrapper'>
        <div class='header'>
            <p class='title'>Trading Report</p>
            <p class='subtitle'>{mondayDate:MMM dd} &ndash; {fridayDate:MMM dd, yyyy} &bull; {tradingDays} trading day{(tradingDays != 1 ? "s" : "")} with activity</p>
            <hr class='divider' />
        </div>
        <div class='content'>
            {accountOverviewHtml}
            {capitalActivityHtml}
            {modelTableHtml}
            {agentTableHtml}
            {dailyTableHtml}
            {partnerTableHtml}
        </div>
        <div class='footer'>
            <strong>TradeLab</strong> &bull; Automated Trading System<br/>
            Generated {DateTime.UtcNow:yyyy-MM-dd HH:mm} UTC
        </div>
    </div>
</body>
</html>";

        return html;
    }

    private async Task SendMarketCloseEmailViaSES(string htmlBody, DateTime tradeDate, string? overrideToEmail = null)
    {
        try
        {
            var awsAccessKeyId = _configuration["AWS:AccessKeyId"];
            var awsSecretAccessKey = _configuration["AWS:SecretAccessKey"];
            var awsRegion = _configuration["AWS:Region"] ?? "us-east-2";
            var fromEmail = _configuration["AWS:SES:FromEmail"] ?? "noreply@codetrend.mx";
            var toEmail = _configuration["AWS:SES:ToEmail"] ?? "admin@codetrend.com";
            var ccEmails = _configuration["AWS:SES:CcEmails"] ?? "";

            List<string> toAddresses;
            if (!string.IsNullOrEmpty(overrideToEmail))
            {
                // Test mode: send only to specified email, no CC
                toAddresses = new List<string> { overrideToEmail };
            }
            else
            {
                toAddresses = new List<string> { toEmail };
                if (!string.IsNullOrWhiteSpace(ccEmails))
                {
                    toAddresses.AddRange(ccEmails.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries));
                }
            }

            var credentials = new Amazon.Runtime.BasicAWSCredentials(awsAccessKeyId, awsSecretAccessKey);
            var sesClient = new Amazon.SimpleEmail.AmazonSimpleEmailServiceClient(
                credentials,
                Amazon.RegionEndpoint.GetBySystemName(awsRegion));

            var sendRequest = new Amazon.SimpleEmail.Model.SendEmailRequest
            {
                Source = fromEmail,
                Destination = new Amazon.SimpleEmail.Model.Destination
                {
                    ToAddresses = toAddresses
                },
                Message = new Amazon.SimpleEmail.Model.Message
                {
                    Subject = new Amazon.SimpleEmail.Model.Content($"Trading Report - Week of {tradeDate:MMM dd, yyyy}"),
                    Body = new Amazon.SimpleEmail.Model.Body
                    {
                        Html = new Amazon.SimpleEmail.Model.Content(htmlBody)
                    }
                }
            };

            var response = await sesClient.SendEmailAsync(sendRequest);
            _logger.LogInformation("Market close summary email sent via SES. MessageId: {MessageId}", response.MessageId);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send market close summary email via SES");
        }
    }

    /// <summary>
    /// Build one personalized weekly email per investor and send.
    /// Fund-wide sections (account overview, models, agents, daily) are identical
    /// across every send; the "Investors Capital Share" table is filtered so each
    /// recipient sees only their own row.
    ///
    /// Recipient emails come from `AWS:SES:Investors` in configuration — a list of
    /// { "Name": "...", "Email": "..." } objects that maps investor_name (as stored
    /// in fund_transactions) to their inbox. Investors whose Name isn't in the map
    /// are logged and skipped so we never accidentally leak one investor's row to
    /// the wrong inbox.
    /// </summary>
    private async Task SendPerInvestorWeeklyAsync(
        DateTime mondayDate, DateTime fridayDate,
        decimal totalInvested, decimal allTimeCumulativePL,
        decimal grandTotalPL, int grandTotalTrades, int grandTotalOpen,
        int grandTotalWins, int grandTotalLosses, double grandWinRate,
        List<ModelSummary> modelSummaries, List<AgentSummary> agentSummaries,
        List<DailySummary> dailySummaries, decimal navPerUnit,
        List<PartnerConfig> partners, List<WeekFundTransaction> weekFundTx)
    {
        var emailMap = GetInvestorEmailMap();

        foreach (var investor in partners)
        {
            if (!emailMap.TryGetValue(investor.Name, out var recipientEmail)
                || string.IsNullOrWhiteSpace(recipientEmail))
            {
                _logger.LogWarning(
                    "No email configured for investor '{Name}' in AWS:SES:Investors; skipping weekly send",
                    investor.Name);
                continue;
            }

            var singleRow = new List<PartnerConfig> { investor };
            var summaryHtml = BuildWeeklySummaryHtml(
                mondayDate, fridayDate,
                totalInvested, allTimeCumulativePL, grandTotalPL, grandTotalTrades, grandTotalOpen,
                grandTotalWins, grandTotalLosses, grandWinRate,
                modelSummaries, agentSummaries, dailySummaries, navPerUnit, singleRow, weekFundTx);

            await SendMarketCloseEmailViaSES(summaryHtml, fridayDate, overrideToEmail: recipientEmail);
            _logger.LogInformation(
                "Weekly investor email sent to {Investor} at {Email}",
                investor.Name, recipientEmail);
        }
    }

    /// <summary>
    /// Read the investor->email map from `AWS:SES:Investors`. Case-insensitive on
    /// name lookup so a stray capitalization drift doesn't drop a recipient.
    /// </summary>
    private Dictionary<string, string> GetInvestorEmailMap()
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var section = _configuration.GetSection("AWS:SES:Investors");
        foreach (var child in section.GetChildren())
        {
            var name = child["Name"];
            var email = child["Email"];
            if (!string.IsNullOrWhiteSpace(name) && !string.IsNullOrWhiteSpace(email))
            {
                map[name.Trim()] = email.Trim();
            }
        }
        return map;
    }

    /// <summary>
    /// Public method to trigger a test weekly email to a specific recipient.
    /// Skips day-of-week checks — always generates and sends.
    /// If the recipient's address matches an investor in the map, sends the
    /// same personalized (filtered) email that investor gets in production;
    /// otherwise sends the full unfiltered version for preview/debugging.
    /// </summary>
    public async Task SendTestWeeklyEmailAsync(string toEmail)
    {
        _logger.LogInformation("=== Generating TEST weekly summary email to {Email} ===", toEmail);

        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);

        var todayMexicoTime = DateTime.UtcNow.AddHours(-6);
        var daysFromMonday = ((int)todayMexicoTime.DayOfWeek - (int)DayOfWeek.Monday + 7) % 7;
        var mondayDate = todayMexicoTime.Date.AddDays(-daysFromMonday);
        var fridayDate = todayMexicoTime.Date;

        // Get invested capital and units from fund_transactions
        var totalInvested = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN amount
                         WHEN transaction_type = 'WITHDRAWAL' THEN -amount
                         ELSE 0 END), 0)
            FROM fund_transactions") ?? 0m;

        var totalUnits = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted
                         WHEN transaction_type = 'WITHDRAWAL' THEN -units_transacted
                         ELSE 0 END), 0)
            FROM fund_transactions") ?? 0m;

        var weekTrades = await connection.QueryAsync<dynamic>(@"
            SELECT
                trade_id, instrument, direction, entry_price, exit_price, size,
                profit_loss, entry_reason, exit_reason, status,
                entry_time, exit_time, account_id, timeframe, ml_model_version
            FROM trades
            WHERE CAST(entry_time AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) >= @MondayDate
              AND CAST(entry_time AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) <= @FridayDate
            ORDER BY entry_time ASC",
            new { MondayDate = mondayDate, FridayDate = fridayDate });

        var allWeekTrades = weekTrades.ToList();
        var manualAccountId = _configuration["CapitalCom:ManualAccountId"] ?? "299087495130306062";
        var systemTrades = allWeekTrades
            .Where(t => !string.IsNullOrEmpty((string)(t.account_id ?? "")) && (string)(t.account_id ?? "") != manualAccountId)
            .ToList();

        // Pull experimental scout trades for the same week (merged into daily / totals / agent breakdown).
        var experimentalTrades = (await connection.QueryAsync<dynamic>(@"
            SELECT trade_id, instrument, direction, size, profit_loss, status,
                   created_at, closed_at
            FROM experimental_trades
            WHERE CAST(created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) >= @MondayDate
              AND CAST(created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Central Standard Time' AS DATE) <= @FridayDate
              AND status != 'REJECTED'",
            new { MondayDate = mondayDate, FridayDate = fridayDate })).ToList();

        var dailySummaries = new List<DailySummary>();
        for (int d = 0; d < 5; d++)
        {
            var dayDate = mondayDate.AddDays(d);
            var dayMlTrades = systemTrades
                .Where(t =>
                {
                    DateTime entryTime = t.entry_time;
                    var entryMexico = entryTime.AddHours(-6);
                    return entryMexico.Date == dayDate;
                }).ToList();
            var dayExpTrades = experimentalTrades
                .Where(t =>
                {
                    DateTime createdAt = t.created_at;
                    var createdMexico = createdAt.AddHours(-6);
                    return createdMexico.Date == dayDate;
                }).ToList();

            var totalCount = dayMlTrades.Count + dayExpTrades.Count;
            if (totalCount == 0) continue;

            var mlClosedDay = dayMlTrades.Where(t => t.status == "CLOSED").ToList();
            var expClosedDay = dayExpTrades.Where(t => t.status == "CLOSED" && t.profit_loss != null).ToList();
            var wins = mlClosedDay.Where(t => t.profit_loss > 0).Count()
                     + expClosedDay.Where(t => (decimal)t.profit_loss > 0).Count();
            var losses = mlClosedDay.Where(t => t.profit_loss <= 0).Count()
                       + expClosedDay.Where(t => (decimal)t.profit_loss <= 0).Count();
            var dayPL = (mlClosedDay.Any() ? mlClosedDay.Sum(t => (decimal)t.profit_loss) : 0m)
                      + (expClosedDay.Any() ? expClosedDay.Sum(t => (decimal)t.profit_loss) : 0m);

            dailySummaries.Add(new DailySummary
            {
                Date = dayDate,
                TotalTrades = totalCount,
                Wins = wins,
                Losses = losses,
                TotalPL = dayPL
            });
        }

        // Build per-instrument Structural Agents summary
        var agentSummaries = experimentalTrades
            .GroupBy(t => (string)(t.instrument ?? "UNKNOWN"))
            .Select(g =>
            {
                var trades = g.ToList();
                var closed = trades.Where(t => t.status == "CLOSED").ToList();
                var open = trades.Where(t => t.status == "OPEN").ToList();
                var wins = closed.Where(t => t.profit_loss != null && (decimal)t.profit_loss > 0).ToList();
                var lossTrades = closed.Where(t => t.profit_loss != null && (decimal)t.profit_loss <= 0).ToList();
                return new AgentSummary
                {
                    Instrument = g.Key,
                    DisplayName = GetAgentDisplayName(g.Key),
                    Size = (decimal)(trades.First().size ?? 0m),
                    TotalTrades = trades.Count,
                    ClosedTrades = closed.Count,
                    OpenTrades = open.Count,
                    Wins = wins.Count,
                    Losses = lossTrades.Count,
                    WinRate = closed.Count > 0 ? ((double)wins.Count / closed.Count) * 100 : 0,
                    TotalPL = closed.Where(t => t.profit_loss != null).Sum(t => (decimal)t.profit_loss),
                };
            })
            .OrderByDescending(a => a.TotalPL)
            .ToList();

        var modelSummaries = new List<ModelSummary>();
        var tradesByModel = systemTrades
            .GroupBy(t =>
            {
                string timeframe = t.timeframe ?? "";
                string modelVersion = t.ml_model_version ?? "";
                if (timeframe == "HOUR_MFE_ML") return "HOUR_MFE_ML";
                return !string.IsNullOrEmpty(modelVersion) ? modelVersion : timeframe;
            });

        foreach (var group in tradesByModel)
        {
            var trades = group.ToList();
            var closed = trades.Where(t => t.status == "CLOSED").ToList();
            var open = trades.Where(t => t.status == "OPEN").ToList();
            var wins = closed.Where(t => t.profit_loss > 0).ToList();
            var lossTrades = closed.Where(t => t.profit_loss <= 0).ToList();

            string timeframe = trades.First().timeframe ?? "";
            string modelVersion = trades.First().ml_model_version ?? "";
            var displayName = GetModelDisplayName(modelVersion, timeframe);

            modelSummaries.Add(new ModelSummary
            {
                ModelKey = group.Key,
                DisplayName = displayName,
                Size = (decimal)(trades.First().size ?? 0m),
                TotalTrades = trades.Count,
                ClosedTrades = closed.Count,
                OpenTrades = open.Count,
                Wins = wins.Count,
                Losses = lossTrades.Count,
                WinRate = closed.Count > 0 ? ((double)wins.Count / closed.Count) * 100 : 0,
                TotalPL = closed.Any() ? closed.Sum(t => (decimal)t.profit_loss) : 0,
            });
        }

        modelSummaries = modelSummaries.OrderByDescending(m => m.TotalPL).ToList();

        // Grand totals — combines ML model trades + experimental scout trades
        var mlClosedTest = systemTrades.Where(t => t.status == "CLOSED").ToList();
        var expClosedTest = experimentalTrades.Where(t => t.status == "CLOSED" && t.profit_loss != null).ToList();
        var grandTotalPL = (mlClosedTest.Any() ? mlClosedTest.Sum(t => (decimal)t.profit_loss) : 0m)
                         + (expClosedTest.Any() ? expClosedTest.Sum(t => (decimal)t.profit_loss) : 0m);
        var grandTotalTrades = systemTrades.Count + experimentalTrades.Count;
        var grandTotalOpen = systemTrades.Count(t => t.status == "OPEN")
                             + experimentalTrades.Count(t => t.status == "OPEN");
        var grandTotalWins = mlClosedTest.Where(t => t.profit_loss > 0).Count()
                           + expClosedTest.Where(t => (decimal)t.profit_loss > 0).Count();
        var grandTotalLosses = mlClosedTest.Where(t => t.profit_loss <= 0).Count()
                             + expClosedTest.Where(t => (decimal)t.profit_loss <= 0).Count();
        var grandClosedCount = mlClosedTest.Count + expClosedTest.Count;
        var grandWinRate = grandClosedCount > 0 ? ((double)grandTotalWins / grandClosedCount) * 100 : 0;

        // All-time cumulative P/L for actual account balance (ML historical + ALL experimental)
        var mlAllTimePL = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(SUM(profit_loss), 0)
            FROM trades
            WHERE status = 'CLOSED'
              AND profit_loss IS NOT NULL
              AND account_id != @ManualAccountId
              AND timeframe IN ('HOUR_MFE_ML', 'HOUR_EVENT_ENTRY')",
            new { ManualAccountId = manualAccountId }) ?? 0m;
        var expAllTimePL = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(SUM(profit_loss), 0)
            FROM experimental_trades
            WHERE status = 'CLOSED' AND profit_loss IS NOT NULL") ?? 0m;
        var allTimeCumulativePL = mlAllTimePL + expAllTimePL;

        // Load investor data from fund_transactions
        var totalFundValue = totalInvested + allTimeCumulativePL;
        var navPerUnit = totalUnits > 0 ? totalFundValue / totalUnits : 1m;

        var investorData = await connection.QueryAsync<dynamic>(@"
            SELECT
                investor_name,
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN amount ELSE 0 END) -
                SUM(CASE WHEN transaction_type = 'WITHDRAWAL' THEN amount ELSE 0 END) AS net_invested,
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted ELSE 0 END) -
                SUM(CASE WHEN transaction_type = 'WITHDRAWAL' THEN units_transacted ELSE 0 END) AS units_owned
            FROM fund_transactions
            GROUP BY investor_name");

        var partners = investorData.Select(row => new PartnerConfig
        {
            Name = (string)row.investor_name,
            NetInvested = (decimal)row.net_invested,
            UnitsOwned = (decimal)row.units_owned,
            Pct = totalUnits > 0 ? ((decimal)row.units_owned / totalUnits) * 100m : 0m,
        }).ToList();

        // Query week fund transactions
        var weekFundTx = (await connection.QueryAsync<WeekFundTransaction>(@"
            SELECT investor_name AS InvestorName, transaction_type AS TransactionType,
                   amount AS Amount, units_transacted AS UnitsTransacted,
                   nav_at_transaction AS NavAtTransaction, transaction_date AS TransactionDate, notes AS Notes
            FROM fund_transactions
            WHERE CAST(transaction_date AS DATE) >= @MondayDate
              AND CAST(transaction_date AS DATE) <= @FridayDate
            ORDER BY transaction_date ASC",
            new { MondayDate = mondayDate, FridayDate = fridayDate })).ToList();

        // If the test recipient's address matches a configured investor,
        // preview the same personalized (filtered) email that investor
        // gets in production. Otherwise render the full unfiltered version.
        var emailMap = GetInvestorEmailMap();
        var matchedInvestor = partners.FirstOrDefault(p =>
            emailMap.TryGetValue(p.Name, out var e)
            && string.Equals(e, toEmail, StringComparison.OrdinalIgnoreCase));

        var partnersForPreview = matchedInvestor != null
            ? new List<PartnerConfig> { matchedInvestor }
            : partners;

        var summaryHtml = BuildWeeklySummaryHtml(
            mondayDate, fridayDate,
            totalInvested, allTimeCumulativePL, grandTotalPL, grandTotalTrades, grandTotalOpen,
            grandTotalWins, grandTotalLosses, grandWinRate,
            modelSummaries, agentSummaries, dailySummaries, navPerUnit, partnersForPreview, weekFundTx);

        await SendMarketCloseEmailViaSES(summaryHtml, fridayDate, overrideToEmail: toEmail);

        _logger.LogInformation(
            "Test weekly email sent to {Email} ({Mode})",
            toEmail,
            matchedInvestor != null ? $"personalized as {matchedInvestor.Name}" : "unfiltered preview");
    }

    public override async Task StopAsync(CancellationToken stoppingToken)
    {
        _logger.LogInformation("MarketCloseService stopping...");
        _dailyTimer?.Dispose();
        await base.StopAsync(stoppingToken);
    }
}
