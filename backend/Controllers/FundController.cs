using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Services;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class FundController : ControllerBase
{
    private readonly FundService _fundService;
    private readonly ILogger<FundController> _logger;

    public FundController(FundService fundService, ILogger<FundController> logger)
    {
        _fundService = fundService;
        _logger = logger;
    }

    /// <summary>
    /// Get fund summary with NAV, total value, and per-investor breakdown
    /// </summary>
    [HttpGet("summary")]
    public async Task<ActionResult<FundSummaryDto>> GetSummary()
    {
        try
        {
            var summary = await _fundService.GetFundSummaryAsync();
            return Ok(summary);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching fund summary");
            return StatusCode(500, new { error = "Failed to fetch fund summary" });
        }
    }

    /// <summary>
    /// Get all fund transactions ordered by date
    /// </summary>
    [HttpGet("transactions")]
    public async Task<ActionResult<List<FundTransactionDto>>> GetTransactions()
    {
        try
        {
            var transactions = await _fundService.GetTransactionsAsync();
            return Ok(transactions);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching fund transactions");
            return StatusCode(500, new { error = "Failed to fetch fund transactions" });
        }
    }

    /// <summary>
    /// Record a deposit — investor buys units at current NAV
    /// </summary>
    [HttpPost("deposit")]
    public async Task<ActionResult<FundTransactionDto>> Deposit([FromBody] DepositRequest request)
    {
        try
        {
            var transaction = await _fundService.RecordDepositAsync(
                request.InvestorName, request.Amount, request.Notes);
            return Ok(transaction);
        }
        catch (ArgumentException ex)
        {
            return BadRequest(new { error = ex.Message });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error recording deposit for {Investor}", request.InvestorName);
            return StatusCode(500, new { error = "Failed to record deposit" });
        }
    }

    /// <summary>
    /// Record a withdrawal — investor redeems units at current NAV
    /// </summary>
    [HttpPost("withdraw")]
    public async Task<ActionResult<FundTransactionDto>> Withdraw([FromBody] WithdrawRequest request)
    {
        try
        {
            var transaction = await _fundService.RecordWithdrawalAsync(
                request.InvestorName, request.Amount, request.Notes);
            return Ok(transaction);
        }
        catch (ArgumentException ex)
        {
            return BadRequest(new { error = ex.Message });
        }
        catch (InvalidOperationException ex)
        {
            return BadRequest(new { error = ex.Message });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error recording withdrawal for {Investor}", request.InvestorName);
            return StatusCode(500, new { error = "Failed to record withdrawal" });
        }
    }
}
