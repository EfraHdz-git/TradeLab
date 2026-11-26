using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Services;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class NotificationsController : ControllerBase
{
    private readonly SmsNotificationService _smsService;
    private readonly IConfiguration _configuration;
    private readonly ILogger<NotificationsController> _logger;

    public NotificationsController(
        SmsNotificationService smsService,
        IConfiguration configuration,
        ILogger<NotificationsController> logger)
    {
        _smsService = smsService;
        _configuration = configuration;
        _logger = logger;
    }

    /// <summary>
    /// Send a test SMS to verify SMS configuration is working
    /// </summary>
    [HttpPost("sms/test")]
    public async Task<IActionResult> SendTestSms([FromBody] TestSmsRequest? request)
    {
        try
        {
            var message = request?.Message ?? "This is a test message from TradeLab";

            _logger.LogInformation("Test SMS requested with message: {Message}", message);

            await _smsService.SendTestSmsAsync(message);

            return Ok(new
            {
                success = true,
                message = "Test SMS sent successfully",
                timestamp = DateTime.UtcNow
            });
        }
        catch (InvalidOperationException ex)
        {
            _logger.LogWarning(ex, "SMS test failed - service disabled");
            return BadRequest(new
            {
                success = false,
                error = ex.Message,
                hint = "Check AWS:SNS:Enabled, AWS:SNS:PhoneNumber, and AWS credentials in configuration"
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test SMS");
            return StatusCode(500, new
            {
                success = false,
                error = ex.Message
            });
        }
    }

    /// <summary>
    /// Get SMS configuration status (without exposing secrets)
    /// </summary>
    [HttpGet("sms/status")]
    public IActionResult GetSmsStatus()
    {
        var enabled = _configuration.GetValue<bool>("AWS:SNS:Enabled", false);
        var phoneNumber = _configuration["AWS:SNS:PhoneNumber"] ?? "";
        var hasAccessKey = !string.IsNullOrEmpty(_configuration["AWS:SNS:AccessKeyId"] ?? _configuration["AWS:AccessKeyId"]);
        var hasSecretKey = !string.IsNullOrEmpty(_configuration["AWS:SNS:SecretAccessKey"] ?? _configuration["AWS:SecretAccessKey"]);
        var region = _configuration["AWS:SNS:Region"] ?? _configuration["AWS:Region"] ?? "us-east-1";

        return Ok(new
        {
            enabled,
            phoneNumberConfigured = !string.IsNullOrEmpty(phoneNumber),
            phoneNumberMasked = MaskPhoneNumber(phoneNumber),
            hasAccessKey,
            hasSecretKey,
            region,
            configurationValid = enabled && !string.IsNullOrEmpty(phoneNumber) && hasAccessKey && hasSecretKey
        });
    }

    private static string MaskPhoneNumber(string phone)
    {
        if (string.IsNullOrEmpty(phone) || phone.Length < 4)
            return "****";
        return phone[..^4] + "****";
    }
}

public class TestSmsRequest
{
    public string? Message { get; set; }
}
