using Amazon;
using Amazon.SimpleNotificationService;
using Amazon.SimpleNotificationService.Model;

namespace TradeLab.Services;

/// <summary>
/// SMS Notification Service using AWS SNS
/// Sends SMS alerts for trade entries and exits
/// </summary>
public class SmsNotificationService
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<SmsNotificationService> _logger;
    private readonly AmazonSimpleNotificationServiceClient _snsClient;
    private readonly string _phoneNumber;
    private readonly bool _enabled;

    public SmsNotificationService(
        IConfiguration configuration,
        ILogger<SmsNotificationService> logger)
    {
        _configuration = configuration;
        _logger = logger;

        // Get SNS-specific credentials (can be different from SES)
        var accessKey = _configuration["AWS:SNS:AccessKeyId"] ?? _configuration["AWS:AccessKeyId"];
        var secretKey = _configuration["AWS:SNS:SecretAccessKey"] ?? _configuration["AWS:SecretAccessKey"];
        var region = _configuration["AWS:SNS:Region"] ?? _configuration["AWS:Region"] ?? "us-east-1";
        _phoneNumber = _configuration["AWS:SNS:PhoneNumber"] ?? "";
        _enabled = _configuration.GetValue<bool>("AWS:SNS:Enabled", false);

        if (!_enabled)
        {
            _logger.LogInformation("SMS Notification Service is DISABLED");
            _snsClient = null!;
            return;
        }

        if (string.IsNullOrEmpty(accessKey) || string.IsNullOrEmpty(secretKey))
        {
            _logger.LogWarning("AWS SNS credentials not configured - SMS notifications will be disabled");
            _enabled = false;
            _snsClient = null!;
            return;
        }

        if (string.IsNullOrEmpty(_phoneNumber))
        {
            _logger.LogWarning("Phone number not configured for SMS notifications");
            _enabled = false;
            _snsClient = null!;
            return;
        }

        var regionEndpoint = RegionEndpoint.GetBySystemName(region);
        _snsClient = new AmazonSimpleNotificationServiceClient(accessKey, secretKey, regionEndpoint);

        _logger.LogInformation("SMS Notification Service initialized - Phone: {Phone}, Region: {Region}",
            MaskPhoneNumber(_phoneNumber), region);
    }

    /// <summary>
    /// Send SMS notification for a new trade entry
    /// </summary>
    public async Task SendTradeEntryNotificationAsync(
        string strategy,
        string epic,
        string direction,
        decimal entryPrice,
        decimal size,
        string entryReason)
    {
        if (!_enabled)
        {
            _logger.LogDebug("SMS disabled - skipping trade entry notification");
            return;
        }

        try
        {
            var emoji = direction == "BUY" ? "🟢" : "🔴";
            var message = $"{emoji} {strategy} ENTRY\n" +
                         $"{direction} {epic}\n" +
                         $"Price: ${entryPrice:F4}\n" +
                         $"Size: {size}\n" +
                         $"Reason: {FormatReason(entryReason)}\n" +
                         $"Time: {DateTime.UtcNow:HH:mm} UTC";

            await SendSmsAsync(message);
            _logger.LogInformation("SMS sent for {Strategy} {Direction} entry on {Epic}", strategy, direction, epic);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send SMS for trade entry");
        }
    }

    /// <summary>
    /// Send SMS notification for a trade exit
    /// </summary>
    public async Task SendTradeExitNotificationAsync(
        string strategy,
        string epic,
        string direction,
        decimal entryPrice,
        decimal exitPrice,
        decimal profitLoss,
        string exitReason)
    {
        if (!_enabled)
        {
            _logger.LogDebug("SMS disabled - skipping trade exit notification");
            return;
        }

        try
        {
            var emoji = profitLoss >= 0 ? "✅" : "❌";
            var plSign = profitLoss >= 0 ? "+" : "";
            var message = $"{emoji} {strategy} EXIT\n" +
                         $"{direction} {epic}\n" +
                         $"Entry: ${entryPrice:F4}\n" +
                         $"Exit: ${exitPrice:F4}\n" +
                         $"P/L: {plSign}${profitLoss:F2}\n" +
                         $"Reason: {FormatReason(exitReason)}\n" +
                         $"Time: {DateTime.UtcNow:HH:mm} UTC";

            await SendSmsAsync(message);
            _logger.LogInformation("SMS sent for {Strategy} exit on {Epic} - P/L: ${PL:F2}", strategy, epic, profitLoss);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send SMS for trade exit");
        }
    }

    /// <summary>
    /// Send a test SMS to verify configuration
    /// </summary>
    public async Task SendTestSmsAsync(string testMessage)
    {
        if (!_enabled)
        {
            throw new InvalidOperationException("SMS notifications are disabled. Check AWS:SNS:Enabled configuration.");
        }

        var message = $"🔔 TradeLab Test\n{testMessage}\nTime: {DateTime.UtcNow:HH:mm:ss} UTC";
        await SendSmsAsync(message);
        _logger.LogInformation("Test SMS sent successfully");
    }

    /// <summary>
    /// Send SMS for critical errors
    /// </summary>
    public async Task SendCriticalErrorSmsAsync(string serviceName, string errorMessage)
    {
        if (!_enabled)
        {
            _logger.LogDebug("SMS disabled - skipping critical error notification");
            return;
        }

        try
        {
            var message = $"🚨 CRITICAL ERROR\n" +
                         $"Service: {serviceName}\n" +
                         $"Error: {TruncateMessage(errorMessage, 100)}\n" +
                         $"Time: {DateTime.UtcNow:HH:mm} UTC";

            await SendSmsAsync(message);
            _logger.LogInformation("Critical error SMS sent for {Service}", serviceName);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send critical error SMS");
        }
    }

    private async Task SendSmsAsync(string message)
    {
        if (_snsClient == null)
        {
            throw new InvalidOperationException("SNS client is not initialized");
        }

        var request = new PublishRequest
        {
            PhoneNumber = _phoneNumber,
            Message = message,
            MessageAttributes = new Dictionary<string, MessageAttributeValue>
            {
                {
                    "AWS.SNS.SMS.SMSType",
                    new MessageAttributeValue
                    {
                        StringValue = "Transactional",
                        DataType = "String"
                    }
                },
                {
                    "AWS.SNS.SMS.SenderID",
                    new MessageAttributeValue
                    {
                        StringValue = "TradeLab",
                        DataType = "String"
                    }
                }
            }
        };

        var response = await _snsClient.PublishAsync(request);
        _logger.LogDebug("SMS sent - MessageId: {MessageId}", response.MessageId);
    }

    private static string FormatReason(string reason)
    {
        return reason.Replace("_", " ").ToUpper();
    }

    private static string TruncateMessage(string message, int maxLength)
    {
        if (string.IsNullOrEmpty(message) || message.Length <= maxLength)
            return message;
        return message[..(maxLength - 3)] + "...";
    }

    private static string MaskPhoneNumber(string phone)
    {
        if (string.IsNullOrEmpty(phone) || phone.Length < 4)
            return "****";
        return phone[..^4] + "****";
    }
}
