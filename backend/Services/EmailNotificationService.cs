using Amazon;
using Amazon.SimpleEmail;
using Amazon.SimpleEmail.Model;

namespace TradeLab.Services;

public class EmailNotificationService
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<EmailNotificationService> _logger;
    private readonly AmazonSimpleEmailServiceClient _sesClient;
    private readonly string _fromEmail;
    private readonly List<string> _toAddresses;

    public EmailNotificationService(
        IConfiguration configuration,
        ILogger<EmailNotificationService> logger)
    {
        _configuration = configuration;
        _logger = logger;

        var accessKey = _configuration["AWS:AccessKeyId"];
        var secretKey = _configuration["AWS:SecretAccessKey"];
        var region = _configuration["AWS:Region"];
        _fromEmail = _configuration["AWS:SES:FromEmail"] ?? "noreply@codetrend.mx";
        var toEmail = _configuration["AWS:SES:ToEmail"] ?? "admin@codetrend.com";
        var ccEmails = _configuration["AWS:SES:CcEmails"] ?? "";
        _toAddresses = new List<string> { toEmail };
        if (!string.IsNullOrWhiteSpace(ccEmails))
        {
            _toAddresses.AddRange(ccEmails.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries));
        }

        var regionEndpoint = RegionEndpoint.GetBySystemName(region);
        _sesClient = new AmazonSimpleEmailServiceClient(accessKey, secretKey, regionEndpoint);
    }

    public async Task SendTradeEntryNotificationAsync(
        string epic,
        string direction,
        decimal entryPrice,
        decimal size,
        string entryReason,
        string dealId,
        decimal? stopLoss,
        decimal? takeProfit,
        decimal entryEma9,
        decimal entryEma21,
        decimal entryEma50,
        decimal entryRsi)
    {
        // Disabled: only weekly summary emails are active
        return;

        try
        {
            var subject = $"Trade Entry: {direction} {epic} @ ${entryPrice:F4}";
            var htmlBody = GenerateTradeEntryHtml(epic, direction, entryPrice, size, entryReason, dealId,
                stopLoss, takeProfit, entryEma9, entryEma21, entryEma50, entryRsi);

            await SendEmailAsync(subject, htmlBody);
            _logger.LogInformation("Trade entry notification sent for {Epic} - {Direction}", epic, direction);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send trade entry notification");
        }
    }

    public async Task SendTradeExitNotificationAsync(
        string epic,
        string direction,
        decimal entryPrice,
        decimal exitPrice,
        decimal size,
        string exitReason,
        decimal profitLoss,
        decimal profitLossPercentage,
        decimal exitEma9,
        decimal exitEma21,
        decimal exitEma50,
        decimal exitRsi,
        DateTime entryTime,
        DateTime exitTime)
    {
        // Disabled: only weekly summary emails are active
        return;

        try
        {
            var isProfit = profitLoss > 0;
            var subject = $"Trade Exit: {direction} {epic} - {(isProfit ? "Profit" : "Loss")}: ${Math.Abs(profitLoss):F2} ({profitLossPercentage:F2}%)";

            var htmlBody = GenerateTradeExitHtml(epic, direction, entryPrice, exitPrice, size, exitReason,
                profitLoss, profitLossPercentage, exitEma9, exitEma21, exitEma50, exitRsi, entryTime, exitTime, isProfit);

            await SendEmailAsync(subject, htmlBody);
            _logger.LogInformation("Trade exit notification sent for {Epic} - P/L: {ProfitLoss}", epic, profitLoss);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send trade exit notification");
        }
    }

    public async Task SendTestEmailAsync(string testMessage)
    {
        try
        {
            var subject = "TradeLab - Test Email Notification";
            var htmlBody = GenerateTestEmailHtml(testMessage);

            await SendEmailAsync(subject, htmlBody);
            _logger.LogInformation("Test email sent successfully");
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send test email");
            throw;
        }
    }

    public async Task SendCriticalErrorNotificationAsync(
        string errorTitle,
        string errorMessage,
        string serviceName,
        string? stackTrace = null,
        string? additionalContext = null)
    {
        // Disabled: error emails were too noisy
        _logger.LogDebug("Critical error email suppressed for {ServiceName}: {ErrorTitle}", serviceName, errorTitle);
        return;

        try
        {
            var subject = $"🚨 CRITICAL: TradeLab {serviceName} Error";
            var htmlBody = GenerateCriticalErrorHtml(errorTitle, errorMessage, serviceName, stackTrace, additionalContext);

            await SendEmailAsync(subject, htmlBody);
            _logger.LogInformation("Critical error notification sent for {ServiceName}: {ErrorTitle}", serviceName, errorTitle);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Failed to send critical error notification");
            // Don't throw - we don't want email failures to crash the service
        }
    }

    private async Task SendEmailAsync(string subject, string htmlBody)
    {
        var request = new SendEmailRequest
        {
            Source = _fromEmail,
            Destination = new Destination
            {
                ToAddresses = _toAddresses
            },
            Message = new Message
            {
                Subject = new Content(subject),
                Body = new Body
                {
                    Html = new Content(htmlBody)
                }
            }
        };

        await _sesClient.SendEmailAsync(request);
    }

    private string GenerateTradeEntryHtml(
        string epic,
        string direction,
        decimal entryPrice,
        decimal size,
        string entryReason,
        string dealId,
        decimal? stopLoss,
        decimal? takeProfit,
        decimal entryEma9,
        decimal entryEma21,
        decimal entryEma50,
        decimal entryRsi)
    {
        var directionColor = direction == "BUY" ? "#059669" : "#dc2626";
        var timestamp = DateTime.UtcNow.ToString("MMM dd, yyyy • HH:mm:ss UTC");
        var formattedReason = entryReason.Replace("_", " ").ToUpper();

        return $@"
<!DOCTYPE html>
<html lang=""en"">
<head>
    <meta charset=""UTF-8"">
    <meta name=""viewport"" content=""width=device-width, initial-scale=1.0"">
    <meta http-equiv=""X-UA-Compatible"" content=""IE=edge"">
    <!--[if mso]>
    <style type=""text/css"">
        body, table, td {{font-family: Arial, sans-serif !important;}}
    </style>
    <![endif]-->
</head>
<body style=""margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; background-color: #f8f9fa;"">

    <!-- Outer container -->
    <table role=""presentation"" width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa;"">
        <tr>
            <td align=""center"" style=""padding: 40px 20px;"">

                <!-- Main email container -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #ffffff; max-width: 600px;"">

                    <!-- Clean header -->
                    <tr>
                        <td style=""padding: 48px 48px 32px 48px; text-align: center; background-color: #ffffff; border-bottom: 4px solid {directionColor};"">
                            <h1 style=""margin: 0 0 8px 0; padding: 0; color: {directionColor}; font-size: 42px; font-weight: 800; letter-spacing: -1.5px; line-height: 1;"">
                                TradeLab
                            </h1>
                            <p style=""margin: 0; padding: 0; color: #6b7280; font-size: 16px; font-weight: 500;"">
                                Trade Entry Confirmation
                            </p>
                        </td>
                    </tr>

                    <!-- Timestamp -->
                    <tr>
                        <td style=""padding: 24px 48px; text-align: center; background-color: #f8f9fa; border-bottom: 1px solid #e5e7eb;"">
                            <p style=""margin: 0; padding: 0; color: {directionColor}; font-size: 14px; font-weight: 600; letter-spacing: 0.5px;"">
                                📅 {timestamp}
                            </p>
                        </td>
                    </tr>

                    <!-- Trade Direction Badge -->
                    <tr>
                        <td style=""padding: 32px 48px 24px 48px; text-align: center; background-color: #ffffff;"">
                            <div style=""display: inline-block; padding: 12px 32px; background-color: {directionColor}; border-radius: 6px;"">
                                <p style=""margin: 0; color: #ffffff; font-size: 24px; font-weight: 700; letter-spacing: 1px;"">
                                    {direction} {epic}
                                </p>
                            </div>
                        </td>
                    </tr>

                    <!-- Main content area -->
                    <tr>
                        <td style=""padding: 0 48px 32px 48px; color: #1f2937; font-size: 15px; line-height: 1.7; background-color: #ffffff;"">

                            <!-- Entry Details -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #f8f9fa; border-radius: 8px;"">
                                <tr>
                                    <td colspan=""2"" style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Entry Details
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Entry Price</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 16px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">${entryPrice:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Position Size</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 16px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">{size:F2}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Entry Reason</td>
                                    <td style=""padding: 14px 20px; color: {directionColor}; font-size: 13px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">{formattedReason}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px;"">Deal ID</td>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 12px; font-family: monospace; text-align: right;"">{dealId}</td>
                                </tr>
                            </table>

                            {(stopLoss.HasValue || takeProfit.HasValue ? $@"
                            <!-- Risk Management -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #f8f9fa; border-radius: 8px;"">
                                <tr>
                                    <td colspan=""2"" style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Risk Management
                                        </p>
                                    </td>
                                </tr>
                                {(stopLoss.HasValue ? $@"
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; {(takeProfit.HasValue ? "border-bottom: 1px solid #e5e7eb;" : "")}"">Stop Loss</td>
                                    <td style=""padding: 14px 20px; color: #dc2626; font-size: 15px; font-weight: 600; text-align: right; {(takeProfit.HasValue ? "border-bottom: 1px solid #e5e7eb;" : "")}"">${stopLoss.Value:F4}</td>
                                </tr>" : "")}
                                {(takeProfit.HasValue ? $@"
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px;"">Take Profit</td>
                                    <td style=""padding: 14px 20px; color: #059669; font-size: 15px; font-weight: 600; text-align: right;"">${takeProfit.Value:F4}</td>
                                </tr>" : "")}
                            </table>" : "")}

                            <!-- Technical Indicators -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa; border-radius: 8px;"">
                                <tr>
                                    <td colspan=""2"" style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Entry Indicators
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px; border-bottom: 1px solid #e5e7eb;"">EMA 9</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{entryEma9:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px; border-bottom: 1px solid #e5e7eb;"">EMA 21</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{entryEma21:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px; border-bottom: 1px solid #e5e7eb;"">EMA 50</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{entryEma50:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px;"">RSI (14)</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right;"">{entryRsi:F2}</td>
                                </tr>
                            </table>

                        </td>
                    </tr>

                    <!-- Footer section -->
                    <tr>
                        <td style=""background-color: #f8f9fa; padding: 32px 48px; text-align: center; border-top: 1px solid #e5e7eb;"">
                            <p style=""margin: 0 0 16px 0; padding: 0; color: #6b7280; font-size: 14px; line-height: 1.6; font-style: italic;"">
                                📈 Automated trading with precision
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 12px;"">
                                Powered by <span style=""color: {directionColor}; font-weight: 600;"">TradeLab</span>
                            </p>
                        </td>
                    </tr>

                </table>

                <!-- Bottom disclaimer -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""max-width: 600px; margin-top: 20px;"">
                    <tr>
                        <td style=""text-align: center; padding: 0 20px;"">
                            <p style=""margin: 0 0 8px 0; padding: 0; color: #9ca3af; font-size: 12px; line-height: 1.5;"">
                                This email was automatically generated by your TradeLab trading system
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 11px; line-height: 1.5;"">
                                To adjust notification settings, update your configuration in appsettings.json
                            </p>
                        </td>
                    </tr>
                </table>

            </td>
        </tr>
    </table>

</body>
</html>";
    }

    private string GenerateTradeExitHtml(
        string epic,
        string direction,
        decimal entryPrice,
        decimal exitPrice,
        decimal size,
        string exitReason,
        decimal profitLoss,
        decimal profitLossPercentage,
        decimal exitEma9,
        decimal exitEma21,
        decimal exitEma50,
        decimal exitRsi,
        DateTime entryTime,
        DateTime exitTime,
        bool isProfit)
    {
        var resultColor = isProfit ? "#059669" : "#dc2626";
        var resultStatus = isProfit ? "PROFIT" : "LOSS";
        var timestamp = DateTime.UtcNow.ToString("MMM dd, yyyy • HH:mm:ss UTC");
        var formattedReason = exitReason.Replace("_", " ").ToUpper();
        var duration = exitTime - entryTime;
        var durationStr = duration.TotalHours < 1
            ? $"{(int)duration.TotalMinutes} minutes"
            : $"{duration.TotalHours:F1} hours";

        return $@"
<!DOCTYPE html>
<html lang=""en"">
<head>
    <meta charset=""UTF-8"">
    <meta name=""viewport"" content=""width=device-width, initial-scale=1.0"">
    <meta http-equiv=""X-UA-Compatible"" content=""IE=edge"">
    <!--[if mso]>
    <style type=""text/css"">
        body, table, td {{font-family: Arial, sans-serif !important;}}
    </style>
    <![endif]-->
</head>
<body style=""margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; background-color: #f8f9fa;"">

    <!-- Outer container -->
    <table role=""presentation"" width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa;"">
        <tr>
            <td align=""center"" style=""padding: 40px 20px;"">

                <!-- Main email container -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #ffffff; max-width: 600px;"">

                    <!-- Clean header -->
                    <tr>
                        <td style=""padding: 48px 48px 32px 48px; text-align: center; background-color: #ffffff; border-bottom: 4px solid {resultColor};"">
                            <h1 style=""margin: 0 0 8px 0; padding: 0; color: {resultColor}; font-size: 42px; font-weight: 800; letter-spacing: -1.5px; line-height: 1;"">
                                TradeLab
                            </h1>
                            <p style=""margin: 0; padding: 0; color: #6b7280; font-size: 16px; font-weight: 500;"">
                                Trade Exit Confirmation
                            </p>
                        </td>
                    </tr>

                    <!-- Timestamp -->
                    <tr>
                        <td style=""padding: 24px 48px; text-align: center; background-color: #f8f9fa; border-bottom: 1px solid #e5e7eb;"">
                            <p style=""margin: 0; padding: 0; color: {resultColor}; font-size: 14px; font-weight: 600; letter-spacing: 0.5px;"">
                                📅 {timestamp}
                            </p>
                        </td>
                    </tr>

                    <!-- P/L Result -->
                    <tr>
                        <td style=""padding: 40px 48px; text-align: center; background-color: #ffffff;"">
                            <p style=""margin: 0 0 12px 0; color: #6b7280; font-size: 14px; font-weight: 600; text-transform: uppercase; letter-spacing: 1px;"">
                                {direction} {epic}
                            </p>
                            <div style=""padding: 24px; background-color: {(isProfit ? "#d1fae5" : "#fee2e2")}; border-radius: 8px; border: 2px solid {resultColor};"">
                                <p style=""margin: 0 0 8px 0; color: {resultColor}; font-size: 16px; font-weight: 700; letter-spacing: 1px;"">
                                    {resultStatus}
                                </p>
                                <p style=""margin: 0; color: {resultColor}; font-size: 36px; font-weight: 800; line-height: 1;"">
                                    ${Math.Abs(profitLoss):F2}
                                </p>
                                <p style=""margin: 8px 0 0 0; color: {resultColor}; font-size: 20px; font-weight: 700;"">
                                    {(profitLoss >= 0 ? "+" : "")}{profitLossPercentage:F2}%
                                </p>
                            </div>
                        </td>
                    </tr>

                    <!-- Main content area -->
                    <tr>
                        <td style=""padding: 0 48px 32px 48px; color: #1f2937; font-size: 15px; line-height: 1.7; background-color: #ffffff;"">

                            <!-- Trade Summary -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #f8f9fa; border-radius: 8px;"">
                                <tr>
                                    <td colspan=""2"" style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Trade Summary
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Entry Price</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 15px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">${entryPrice:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Exit Price</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 15px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">${exitPrice:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Position Size</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 15px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">{size:F2}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Trade Duration</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 15px; font-weight: 600; text-align: right; border-bottom: 1px solid #e5e7eb;"">{durationStr}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px;"">Exit Reason</td>
                                    <td style=""padding: 14px 20px; color: {resultColor}; font-size: 13px; font-weight: 600; text-align: right;"">{formattedReason}</td>
                                </tr>
                            </table>

                            <!-- Trade Timeline -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #f8f9fa; border-radius: 8px;"">
                                <tr>
                                    <td colspan=""2"" style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Timeline
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px; border-bottom: 1px solid #e5e7eb;"">Entry Time</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 13px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{entryTime:MMM dd, HH:mm:ss UTC}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 14px 20px; color: #6b7280; font-size: 14px;"">Exit Time</td>
                                    <td style=""padding: 14px 20px; color: #111827; font-size: 13px; font-weight: 500; text-align: right;"">{exitTime:MMM dd, HH:mm:ss UTC}</td>
                                </tr>
                            </table>

                            <!-- Exit Indicators -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa; border-radius: 8px;"">
                                <tr>
                                    <td colspan=""2"" style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Exit Indicators
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px; border-bottom: 1px solid #e5e7eb;"">EMA 9</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{exitEma9:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px; border-bottom: 1px solid #e5e7eb;"">EMA 21</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{exitEma21:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px; border-bottom: 1px solid #e5e7eb;"">EMA 50</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right; border-bottom: 1px solid #e5e7eb;"">{exitEma50:F4}</td>
                                </tr>
                                <tr>
                                    <td style=""padding: 12px 20px; color: #6b7280; font-size: 13px;"">RSI (14)</td>
                                    <td style=""padding: 12px 20px; color: #111827; font-size: 14px; font-weight: 500; text-align: right;"">{exitRsi:F2}</td>
                                </tr>
                            </table>

                        </td>
                    </tr>

                    <!-- Footer section -->
                    <tr>
                        <td style=""background-color: #f8f9fa; padding: 32px 48px; text-align: center; border-top: 1px solid #e5e7eb;"">
                            <p style=""margin: 0 0 16px 0; padding: 0; color: #6b7280; font-size: 14px; line-height: 1.6; font-style: italic;"">
                                📈 Automated trading with precision
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 12px;"">
                                Powered by <span style=""color: {resultColor}; font-weight: 600;"">TradeLab</span>
                            </p>
                        </td>
                    </tr>

                </table>

                <!-- Bottom disclaimer -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""max-width: 600px; margin-top: 20px;"">
                    <tr>
                        <td style=""text-align: center; padding: 0 20px;"">
                            <p style=""margin: 0 0 8px 0; padding: 0; color: #9ca3af; font-size: 12px; line-height: 1.5;"">
                                This email was automatically generated by your TradeLab trading system
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 11px; line-height: 1.5;"">
                                To adjust notification settings, update your configuration in appsettings.json
                            </p>
                        </td>
                    </tr>
                </table>

            </td>
        </tr>
    </table>

</body>
</html>";
    }

    private string GenerateTestEmailHtml(string testMessage)
    {
        var timestamp = DateTime.UtcNow.ToString("MMM dd, yyyy • HH:mm:ss UTC");

        return $@"
<!DOCTYPE html>
<html lang=""en"">
<head>
    <meta charset=""UTF-8"">
    <meta name=""viewport"" content=""width=device-width, initial-scale=1.0"">
    <meta http-equiv=""X-UA-Compatible"" content=""IE=edge"">
    <!--[if mso]>
    <style type=""text/css"">
        body, table, td {{font-family: Arial, sans-serif !important;}}
    </style>
    <![endif]-->
</head>
<body style=""margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; background-color: #f8f9fa;"">

    <!-- Outer container -->
    <table role=""presentation"" width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa;"">
        <tr>
            <td align=""center"" style=""padding: 40px 20px;"">

                <!-- Main email container -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #ffffff; max-width: 600px;"">

                    <!-- Clean header -->
                    <tr>
                        <td style=""padding: 48px 48px 32px 48px; text-align: center; background-color: #ffffff; border-bottom: 4px solid #3b82f6;"">
                            <h1 style=""margin: 0 0 8px 0; padding: 0; color: #3b82f6; font-size: 42px; font-weight: 800; letter-spacing: -1.5px; line-height: 1;"">
                                TradeLab
                            </h1>
                            <p style=""margin: 0; padding: 0; color: #6b7280; font-size: 16px; font-weight: 500;"">
                                Email Service Test
                            </p>
                        </td>
                    </tr>

                    <!-- Date section -->
                    <tr>
                        <td style=""padding: 24px 48px; text-align: center; background-color: #f8f9fa; border-bottom: 1px solid #e5e7eb;"">
                            <p style=""margin: 0; padding: 0; color: #3b82f6; font-size: 14px; font-weight: 600; letter-spacing: 0.5px;"">
                                📅 {timestamp}
                            </p>
                        </td>
                    </tr>

                    <!-- Main content area -->
                    <tr>
                        <td style=""padding: 48px 48px 48px 48px; color: #1f2937; font-size: 15px; line-height: 1.7; background-color: #ffffff;"">

                            <div style=""padding: 24px; background-color: #dbeafe; border-left: 4px solid #3b82f6; border-radius: 4px; margin-bottom: 24px;"">
                                <p style=""margin: 0 0 12px 0; color: #1e40af; font-size: 16px; font-weight: 700;"">
                                    ✓ Email Service Test Successful
                                </p>
                                <p style=""margin: 0; color: #1e3a8a; font-size: 14px; line-height: 1.6;"">
                                    {testMessage}
                                </p>
                            </div>

                            <div style=""padding: 20px; background-color: #f0fdf4; border: 1px solid #86efac; border-radius: 4px;"">
                                <p style=""margin: 0 0 8px 0; color: #166534; font-size: 14px; font-weight: 600;"">
                                    AWS SES Configuration
                                </p>
                                <p style=""margin: 0; color: #15803d; font-size: 13px; line-height: 1.6;"">
                                    Your email notification service is configured correctly and ready to send trade alerts.
                                </p>
                            </div>

                        </td>
                    </tr>

                    <!-- Footer section -->
                    <tr>
                        <td style=""background-color: #f8f9fa; padding: 32px 48px; text-align: center; border-top: 1px solid #e5e7eb;"">
                            <p style=""margin: 0 0 16px 0; padding: 0; color: #6b7280; font-size: 14px; line-height: 1.6; font-style: italic;"">
                                📈 Automated trading with precision
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 12px;"">
                                Powered by <span style=""color: #3b82f6; font-weight: 600;"">TradeLab</span>
                            </p>
                        </td>
                    </tr>

                </table>

                <!-- Bottom disclaimer -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""max-width: 600px; margin-top: 20px;"">
                    <tr>
                        <td style=""text-align: center; padding: 0 20px;"">
                            <p style=""margin: 0 0 8px 0; padding: 0; color: #9ca3af; font-size: 12px; line-height: 1.5;"">
                                This email was automatically generated by your TradeLab trading system
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 11px; line-height: 1.5;"">
                                To adjust notification settings, update your configuration in appsettings.json
                            </p>
                        </td>
                    </tr>
                </table>

            </td>
        </tr>
    </table>

</body>
</html>";
    }

    private string GenerateCriticalErrorHtml(
        string errorTitle,
        string errorMessage,
        string serviceName,
        string? stackTrace,
        string? additionalContext)
    {
        var timestamp = DateTime.UtcNow.ToString("MMM dd, yyyy • HH:mm:ss UTC");
        var errorColor = "#dc2626"; // Red

        return $@"
<!DOCTYPE html>
<html lang=""en"">
<head>
    <meta charset=""UTF-8"">
    <meta name=""viewport"" content=""width=device-width, initial-scale=1.0"">
    <meta http-equiv=""X-UA-Compatible"" content=""IE=edge"">
</head>
<body style=""margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; background-color: #f8f9fa;"">

    <table role=""presentation"" width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa;"">
        <tr>
            <td align=""center"" style=""padding: 40px 20px;"">

                <!-- Main email container -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #ffffff; max-width: 600px; border: 3px solid {errorColor};"">

                    <!-- Header -->
                    <tr>
                        <td style=""padding: 48px 48px 32px 48px; text-align: center; background-color: {errorColor};"">
                            <h1 style=""margin: 0 0 8px 0; padding: 0; color: #ffffff; font-size: 48px; font-weight: 800; letter-spacing: -1.5px; line-height: 1;"">
                                🚨 CRITICAL ERROR
                            </h1>
                            <p style=""margin: 0; padding: 0; color: #ffffff; font-size: 18px; font-weight: 600; opacity: 0.95;"">
                                TradeLab System Alert
                            </p>
                        </td>
                    </tr>

                    <!-- Timestamp -->
                    <tr>
                        <td style=""padding: 20px 48px; text-align: center; background-color: #fee2e2; border-bottom: 2px solid {errorColor};"">
                            <p style=""margin: 0; padding: 0; color: {errorColor}; font-size: 14px; font-weight: 700; letter-spacing: 0.5px;"">
                                📅 {timestamp}
                            </p>
                        </td>
                    </tr>

                    <!-- Service Name -->
                    <tr>
                        <td style=""padding: 32px 48px 24px 48px; text-align: center; background-color: #ffffff;"">
                            <div style=""display: inline-block; padding: 12px 32px; background-color: {errorColor}; border-radius: 6px;"">
                                <p style=""margin: 0; color: #ffffff; font-size: 20px; font-weight: 700; letter-spacing: 0.5px;"">
                                    {serviceName}
                                </p>
                            </div>
                        </td>
                    </tr>

                    <!-- Error Details -->
                    <tr>
                        <td style=""padding: 0 48px 32px 48px; color: #1f2937; font-size: 15px; line-height: 1.7; background-color: #ffffff;"">

                            <!-- Error Title -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #fee2e2; border-radius: 8px; border: 2px solid {errorColor};"">
                                <tr>
                                    <td style=""padding: 20px; text-align: center;"">
                                        <p style=""margin: 0; color: {errorColor}; font-size: 18px; font-weight: 700; line-height: 1.4;"">
                                            {errorTitle}
                                        </p>
                                    </td>
                                </tr>
                            </table>

                            <!-- Error Message -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #f8f9fa; border-radius: 8px; border: 1px solid #e5e7eb;"">
                                <tr>
                                    <td style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Error Message
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 16px 20px; color: #111827; font-size: 14px; font-family: 'Courier New', monospace; line-height: 1.6; background-color: #fefce8; word-break: break-word;"">
                                        {errorMessage}
                                    </td>
                                </tr>
                            </table>

                            {(!string.IsNullOrEmpty(additionalContext) ? $@"
                            <!-- Additional Context -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""margin-bottom: 24px; background-color: #f8f9fa; border-radius: 8px; border: 1px solid #e5e7eb;"">
                                <tr>
                                    <td style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Additional Context
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 16px 20px; color: #374151; font-size: 14px; line-height: 1.6; word-break: break-word;"">
                                        {additionalContext}
                                    </td>
                                </tr>
                            </table>" : "")}

                            {(!string.IsNullOrEmpty(stackTrace) ? $@"
                            <!-- Stack Trace -->
                            <table width=""100%"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""background-color: #f8f9fa; border-radius: 8px; border: 1px solid #e5e7eb;"">
                                <tr>
                                    <td style=""padding: 16px 20px 12px 20px; border-bottom: 2px solid #e5e7eb;"">
                                        <p style=""margin: 0; color: #374151; font-size: 13px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;"">
                                            Stack Trace
                                        </p>
                                    </td>
                                </tr>
                                <tr>
                                    <td style=""padding: 16px 20px; color: #6b7280; font-size: 11px; font-family: 'Courier New', monospace; line-height: 1.5; background-color: #1f2937; color: #d1d5db; overflow-x: auto; white-space: pre-wrap; word-break: break-all;"">
{stackTrace}
                                    </td>
                                </tr>
                            </table>" : "")}

                            <!-- Action Required Alert -->
                            <div style=""margin-top: 32px; padding: 20px; background-color: #fef3c7; border-left: 4px solid #f59e0b; border-radius: 4px;"">
                                <p style=""margin: 0 0 8px 0; color: #92400e; font-size: 15px; font-weight: 700;"">
                                    ⚠️ Action Required
                                </p>
                                <p style=""margin: 0; color: #78350f; font-size: 13px; line-height: 1.6;"">
                                    This is a critical error that requires immediate attention. Please review the logs and check the system status.
                                </p>
                            </div>

                        </td>
                    </tr>

                    <!-- Footer -->
                    <tr>
                        <td style=""background-color: #f8f9fa; padding: 32px 48px; text-align: center; border-top: 2px solid {errorColor};"">
                            <p style=""margin: 0 0 12px 0; padding: 0; color: {errorColor}; font-size: 14px; font-weight: 600;"">
                                🚨 Critical System Alert
                            </p>
                            <p style=""margin: 0; padding: 0; color: #9ca3af; font-size: 12px;"">
                                Powered by <span style=""color: {errorColor}; font-weight: 600;"">TradeLab</span>
                            </p>
                        </td>
                    </tr>

                </table>

                <!-- Bottom disclaimer -->
                <table role=""presentation"" width=""600"" cellpadding=""0"" cellspacing=""0"" border=""0"" style=""max-width: 600px; margin-top: 20px;"">
                    <tr>
                        <td style=""text-align: center; padding: 0 20px;"">
                            <p style=""margin: 0 0 8px 0; padding: 0; color: #9ca3af; font-size: 12px; line-height: 1.5;"">
                                This is an automated critical error alert from your TradeLab trading system
                            </p>
                        </td>
                    </tr>
                </table>

            </td>
        </tr>
    </table>

</body>
</html>";
    }
}
