using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Services;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class EmailController : ControllerBase
{
    private readonly EmailNotificationService _emailService;
    private readonly MarketCloseService _marketCloseService;
    private readonly ILogger<EmailController> _logger;

    public EmailController(
        EmailNotificationService emailService,
        MarketCloseService marketCloseService,
        ILogger<EmailController> logger)
    {
        _emailService = emailService;
        _marketCloseService = marketCloseService;
        _logger = logger;
    }

    /// <summary>
    /// Test endpoint to verify email notification service is working
    /// </summary>
    [HttpPost("test")]
    public async Task<IActionResult> SendTestEmail([FromBody] TestEmailRequest? request)
    {
        try
        {
            var message = request?.Message ?? "This is a test email from TradeLab. If you're receiving this, your email notification system is working correctly!";

            await _emailService.SendTestEmailAsync(message);

            return Ok(new
            {
                success = true,
                message = "Test email sent successfully. Check your inbox!"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test email");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Test endpoint to send a sample trade entry notification
    /// </summary>
    [HttpPost("test-entry")]
    public async Task<IActionResult> SendTestEntryNotification()
    {
        try
        {
            await _emailService.SendTradeEntryNotificationAsync(
                epic: "NATURALGAS",
                direction: "BUY",
                entryPrice: 3.2450m,
                size: 1000m,
                entryReason: "confirmed_bounce_long",
                dealId: "TEST-DEAL-123456",
                stopLoss: 3.1950m,
                takeProfit: 3.4450m,
                entryEma9: 3.2380m,
                entryEma21: 3.2200m,
                entryEma50: 3.1950m,
                entryRsi: 48.5m
            );

            return Ok(new
            {
                success = true,
                message = "Test trade entry notification sent successfully!"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test entry notification");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Test endpoint to send a sample trade exit notification (profit)
    /// </summary>
    [HttpPost("test-exit-profit")]
    public async Task<IActionResult> SendTestExitProfitNotification()
    {
        try
        {
            var entryTime = DateTime.UtcNow.AddHours(-2.5);
            var exitTime = DateTime.UtcNow;

            await _emailService.SendTradeExitNotificationAsync(
                epic: "NATURALGAS",
                direction: "BUY",
                entryPrice: 3.2450m,
                exitPrice: 3.4650m,
                size: 1000m,
                exitReason: "quick_profit",
                profitLoss: 220.00m,
                profitLossPercentage: 6.78m,
                exitEma9: 3.4580m,
                exitEma21: 3.4200m,
                exitEma50: 3.3850m,
                exitRsi: 68.2m,
                entryTime: entryTime,
                exitTime: exitTime
            );

            return Ok(new
            {
                success = true,
                message = "Test trade exit (profit) notification sent successfully!"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test exit notification");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Test endpoint to send a sample trade exit notification (loss)
    /// </summary>
    [HttpPost("test-exit-loss")]
    public async Task<IActionResult> SendTestExitLossNotification()
    {
        try
        {
            var entryTime = DateTime.UtcNow.AddMinutes(-45);
            var exitTime = DateTime.UtcNow;

            await _emailService.SendTradeExitNotificationAsync(
                epic: "US100",
                direction: "SELL",
                entryPrice: 15250.50m,
                exitPrice: 15280.75m,
                size: 0.01m,
                exitReason: "max_loss_hit",
                profitLoss: -30.25m,
                profitLossPercentage: -1.98m,
                exitEma9: 15275.30m,
                exitEma21: 15265.80m,
                exitEma50: 15255.20m,
                exitRsi: 35.8m,
                entryTime: entryTime,
                exitTime: exitTime
            );

            return Ok(new
            {
                success = true,
                message = "Test trade exit (loss) notification sent successfully!"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test exit notification");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }
    /// <summary>
    /// Trigger a test weekly summary email to a specific recipient.
    /// Anonymous so we can preview from the EC2 host via curl without a JWT;
    /// safe because it only sends to a caller-specified email address (no
    /// state changes, no broadcasting to the investor list).
    /// </summary>
    [AllowAnonymous]
    [HttpPost("test-weekly-email")]
    public async Task<IActionResult> SendTestWeeklyEmail([FromQuery] string? to)
    {
        try
        {
            var toEmail = to ?? "admin@codetrend.com";
            await _marketCloseService.SendTestWeeklyEmailAsync(toEmail);

            return Ok(new
            {
                success = true,
                message = $"Test weekly email sent to {toEmail}"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test weekly email");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }
}

public class TestEmailRequest
{
    public string? Message { get; set; }
}
