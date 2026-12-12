using Dapper;
using Microsoft.Data.SqlClient;

namespace TradeLab.Services;

public class FundService
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<FundService> _logger;

    public FundService(IConfiguration configuration, ILogger<FundService> logger)
    {
        _configuration = configuration;
        _logger = logger;
    }

    /// <summary>
    /// Core NAV calculation - returns all fund-level metrics
    /// </summary>
    public async Task<(decimal TotalInvested, decimal CumulativePL, decimal TotalFundValue,
                        decimal TotalUnits, decimal NavPerUnit)> GetNavDataAsync()
    {
        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);
        await connection.OpenAsync();

        // Total invested capital from fund_transactions
        var totalInvested = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN amount
                         WHEN transaction_type = 'WITHDRAWAL' THEN -amount
                         ELSE 0 END), 0)
            FROM fund_transactions") ?? 0m;

        // Cumulative P/L = ML trades historical + ALL experimental trades.
        // Matches MarketCloseService's all-time calc so the API and the weekly
        // investor email agree on fund value / NAV / per-investor balance.
        var manualAccountId = _configuration["CapitalCom:ManualAccountId"] ?? "299087495130306062";
        var mlCumulativePL = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(SUM(profit_loss), 0)
            FROM trades
            WHERE status = 'CLOSED'
              AND profit_loss IS NOT NULL
              AND account_id != @ManualAccountId
              AND timeframe IN ('HOUR_MFE_ML', 'HOUR_EVENT_ENTRY')",
            new { ManualAccountId = manualAccountId }) ?? 0m;
        var expCumulativePL = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(SUM(profit_loss), 0)
            FROM experimental_trades
            WHERE status = 'CLOSED' AND profit_loss IS NOT NULL") ?? 0m;
        var cumulativePL = mlCumulativePL + expCumulativePL;

        // Total outstanding units
        var totalUnits = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted
                         WHEN transaction_type = 'WITHDRAWAL' THEN -units_transacted
                         ELSE 0 END), 0)
            FROM fund_transactions") ?? 0m;

        var totalFundValue = totalInvested + cumulativePL;
        var navPerUnit = totalUnits > 0 ? totalFundValue / totalUnits : 1m;

        return (totalInvested, cumulativePL, totalFundValue, totalUnits, navPerUnit);
    }

    /// <summary>
    /// Get full fund summary with per-investor breakdown
    /// </summary>
    public async Task<FundSummaryDto> GetFundSummaryAsync()
    {
        var (totalInvested, cumulativePL, totalFundValue, totalUnits, navPerUnit) = await GetNavDataAsync();

        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);
        await connection.OpenAsync();

        var investorData = await connection.QueryAsync<dynamic>(@"
            SELECT
                investor_name,
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN amount ELSE 0 END) AS total_deposited,
                SUM(CASE WHEN transaction_type = 'WITHDRAWAL' THEN amount ELSE 0 END) AS total_withdrawn,
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted ELSE 0 END) -
                SUM(CASE WHEN transaction_type = 'WITHDRAWAL' THEN units_transacted ELSE 0 END) AS units_owned
            FROM fund_transactions
            GROUP BY investor_name");

        var investors = investorData.Select(row =>
        {
            decimal deposited = row.total_deposited;
            decimal withdrawn = row.total_withdrawn;
            decimal netInvested = deposited - withdrawn;
            decimal unitsOwned = row.units_owned;
            decimal currentValue = unitsOwned * navPerUnit;
            decimal profitLoss = currentValue - netInvested;
            decimal returnPct = netInvested > 0 ? (profitLoss / netInvested) * 100m : 0m;
            decimal ownershipPct = totalUnits > 0 ? (unitsOwned / totalUnits) * 100m : 0m;

            return new InvestorSummaryDto
            {
                Name = (string)row.investor_name,
                TotalDeposited = deposited,
                TotalWithdrawn = withdrawn,
                NetInvested = netInvested,
                UnitsOwned = unitsOwned,
                CurrentValue = currentValue,
                ProfitLoss = profitLoss,
                ReturnPct = returnPct,
                OwnershipPct = ownershipPct,
            };
        }).ToList();

        return new FundSummaryDto
        {
            TotalInvestedCapital = totalInvested,
            CumulativePL = cumulativePL,
            TotalFundValue = totalFundValue,
            TotalOutstandingUnits = totalUnits,
            NavPerUnit = navPerUnit,
            Investors = investors,
        };
    }

    /// <summary>
    /// Record a deposit — investor buys units at current NAV
    /// </summary>
    public async Task<FundTransactionDto> RecordDepositAsync(string investorName, decimal amount, string? notes)
    {
        if (amount <= 0) throw new ArgumentException("Deposit amount must be positive");
        if (string.IsNullOrWhiteSpace(investorName)) throw new ArgumentException("Investor name is required");

        var (_, _, _, _, navPerUnit) = await GetNavDataAsync();
        var units = amount / navPerUnit;

        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);
        await connection.OpenAsync();

        var id = await connection.ExecuteScalarAsync<int>(@"
            INSERT INTO fund_transactions (investor_name, transaction_type, amount, units_transacted, nav_at_transaction, notes)
            OUTPUT INSERTED.id
            VALUES (@InvestorName, 'DEPOSIT', @Amount, @Units, @Nav, @Notes)",
            new { InvestorName = investorName, Amount = amount, Units = units, Nav = navPerUnit, Notes = notes });

        _logger.LogInformation("Deposit recorded: {Investor} deposited ${Amount} -> {Units:F4} units at NAV ${Nav:F6}",
            investorName, amount, units, navPerUnit);

        return new FundTransactionDto
        {
            Id = id,
            InvestorName = investorName,
            TransactionType = "DEPOSIT",
            Amount = amount,
            UnitsTransacted = units,
            NavAtTransaction = navPerUnit,
            TransactionDate = DateTime.UtcNow,
            Notes = notes,
        };
    }

    /// <summary>
    /// Record a withdrawal — investor redeems units at current NAV
    /// </summary>
    public async Task<FundTransactionDto> RecordWithdrawalAsync(string investorName, decimal amount, string? notes)
    {
        if (amount <= 0) throw new ArgumentException("Withdrawal amount must be positive");
        if (string.IsNullOrWhiteSpace(investorName)) throw new ArgumentException("Investor name is required");

        var (_, _, _, _, navPerUnit) = await GetNavDataAsync();
        var unitsToRedeem = amount / navPerUnit;

        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);
        await connection.OpenAsync();

        var currentUnits = await connection.ExecuteScalarAsync<decimal?>(@"
            SELECT ISNULL(
                SUM(CASE WHEN transaction_type = 'DEPOSIT' THEN units_transacted
                         WHEN transaction_type = 'WITHDRAWAL' THEN -units_transacted
                         ELSE 0 END), 0)
            FROM fund_transactions
            WHERE investor_name = @InvestorName",
            new { InvestorName = investorName }) ?? 0m;

        if (currentUnits < unitsToRedeem)
            throw new InvalidOperationException(
                $"Insufficient units. {investorName} has {currentUnits:F2} units, withdrawal requires {unitsToRedeem:F2} units.");

        var id = await connection.ExecuteScalarAsync<int>(@"
            INSERT INTO fund_transactions (investor_name, transaction_type, amount, units_transacted, nav_at_transaction, notes)
            OUTPUT INSERTED.id
            VALUES (@InvestorName, 'WITHDRAWAL', @Amount, @Units, @Nav, @Notes)",
            new { InvestorName = investorName, Amount = amount, Units = unitsToRedeem, Nav = navPerUnit, Notes = notes });

        _logger.LogInformation("Withdrawal recorded: {Investor} withdrew ${Amount} -> {Units:F4} units redeemed at NAV ${Nav:F6}",
            investorName, amount, unitsToRedeem, navPerUnit);

        return new FundTransactionDto
        {
            Id = id,
            InvestorName = investorName,
            TransactionType = "WITHDRAWAL",
            Amount = amount,
            UnitsTransacted = unitsToRedeem,
            NavAtTransaction = navPerUnit,
            TransactionDate = DateTime.UtcNow,
            Notes = notes,
        };
    }

    /// <summary>
    /// Get all transactions ordered by date
    /// </summary>
    public async Task<List<FundTransactionDto>> GetTransactionsAsync()
    {
        var connectionString = _configuration.GetConnectionString("TradingDatabase");
        using var connection = new SqlConnection(connectionString);
        await connection.OpenAsync();

        var rows = await connection.QueryAsync<FundTransactionDto>(@"
            SELECT id AS Id, investor_name AS InvestorName, transaction_type AS TransactionType,
                   amount AS Amount, units_transacted AS UnitsTransacted,
                   nav_at_transaction AS NavAtTransaction, transaction_date AS TransactionDate, notes AS Notes
            FROM fund_transactions
            ORDER BY transaction_date ASC");

        return rows.ToList();
    }
}

// DTOs
public class FundSummaryDto
{
    public decimal TotalInvestedCapital { get; set; }
    public decimal CumulativePL { get; set; }
    public decimal TotalFundValue { get; set; }
    public decimal TotalOutstandingUnits { get; set; }
    public decimal NavPerUnit { get; set; }
    public List<InvestorSummaryDto> Investors { get; set; } = new();
}

public class InvestorSummaryDto
{
    public string Name { get; set; } = "";
    public decimal TotalDeposited { get; set; }
    public decimal TotalWithdrawn { get; set; }
    public decimal NetInvested { get; set; }
    public decimal UnitsOwned { get; set; }
    public decimal CurrentValue { get; set; }
    public decimal ProfitLoss { get; set; }
    public decimal ReturnPct { get; set; }
    public decimal OwnershipPct { get; set; }
}

public class FundTransactionDto
{
    public int Id { get; set; }
    public string InvestorName { get; set; } = "";
    public string TransactionType { get; set; } = "";
    public decimal Amount { get; set; }
    public decimal UnitsTransacted { get; set; }
    public decimal NavAtTransaction { get; set; }
    public DateTime TransactionDate { get; set; }
    public string? Notes { get; set; }
}

public class DepositRequest
{
    public string InvestorName { get; set; } = "";
    public decimal Amount { get; set; }
    public string? Notes { get; set; }
}

public class WithdrawRequest
{
    public string InvestorName { get; set; } = "";
    public decimal Amount { get; set; }
    public string? Notes { get; set; }
}
