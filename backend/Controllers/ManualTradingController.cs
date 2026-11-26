using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Core.DTOs;
using TradeLab.Services;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class ManualTradingController : ControllerBase
{
    private readonly ManualTradingService _manualTradingService;
    private readonly TradeEventHub _tradeEventHub;
    private readonly TradingAnalysisHub _analysisHub;
    private readonly ConsoleLogHub _consoleLogHub;
    private readonly IConfiguration _configuration;
    private readonly ILogger<ManualTradingController> _logger;

    public ManualTradingController(
        ManualTradingService manualTradingService,
        TradeEventHub tradeEventHub,
        TradingAnalysisHub analysisHub,
        ConsoleLogHub consoleLogHub,
        IConfiguration configuration,
        ILogger<ManualTradingController> logger)
    {
        _manualTradingService = manualTradingService;
        _tradeEventHub = tradeEventHub;
        _analysisHub = analysisHub;
        _consoleLogHub = consoleLogHub;
        _configuration = configuration;
        _logger = logger;
    }

    [HttpPost("signal")]
    public async Task<IActionResult> Signal([FromBody] TradeSignalRequest? request)
    {
        try
        {
            if (request == null)
            {
                _logger.LogWarning("Received null signal");
                return BadRequest(new { status = "error", message = "Invalid signal data" });
            }

            if (string.IsNullOrWhiteSpace(request.Instrument))
            {
                _logger.LogWarning("Received signal without instrument");
                return BadRequest(new { status = "error", message = "instrument is required" });
            }

            if (string.IsNullOrWhiteSpace(request.SignalType))
            {
                _logger.LogWarning("Received signal without signal_type");
                return BadRequest(new { status = "error", message = "signal_type is required (LONG, SHORT, or EXIT)" });
            }

            if (string.IsNullOrWhiteSpace(request.TradeId))
            {
                _logger.LogWarning("Received signal without trade_id");
                return BadRequest(new { status = "error", message = "trade_id is required" });
            }

            // For LONG/SHORT, size and entry_reason are required
            if ((request.SignalType.ToUpper() == "LONG" || request.SignalType.ToUpper() == "SHORT") && request.Size <= 0)
            {
                _logger.LogWarning("Received LONG/SHORT signal without size");
                return BadRequest(new { status = "error", message = "size is required for LONG/SHORT signals" });
            }

            if ((request.SignalType.ToUpper() == "LONG" || request.SignalType.ToUpper() == "SHORT") && string.IsNullOrWhiteSpace(request.EntryReason))
            {
                _logger.LogWarning("Received LONG/SHORT signal without entry_reason");
                return BadRequest(new { status = "error", message = "entry_reason is required for LONG/SHORT signals" });
            }

            // For EXIT, exit_reason is required
            if (request.SignalType.ToUpper() == "EXIT" && string.IsNullOrWhiteSpace(request.ExitReason))
            {
                _logger.LogWarning("Received EXIT signal without exit_reason");
                return BadRequest(new { status = "error", message = "exit_reason is required for EXIT signals" });
            }

            _logger.LogInformation(
                "Received signal: Type={SignalType}, Instrument={Instrument}, TradeId={TradeId}",
                request.SignalType,
                request.Instrument,
                request.TradeId);

            // Process the signal
            var response = await _manualTradingService.ProcessSignalAsync(request);

            if (response.Status == "error")
            {
                return BadRequest(response);
            }

            return Ok(response);
        }
        catch (InvalidOperationException ex)
        {
            _logger.LogError(ex, "Business logic error processing signal");
            return BadRequest(new
            {
                status = "error",
                message = ex.Message
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error processing signal");
            return StatusCode(500, new
            {
                status = "error",
                message = "Failed to process signal",
                error = ex.Message
            });
        }
    }

    [HttpGet("trades")]
    public async Task<IActionResult> GetTrades([FromQuery] string? epic, [FromQuery] string? resolution)
    {
        try
        {
            var trades = await _manualTradingService.GetTradesAsync(epic, resolution);
            return Ok(new
            {
                status = "success",
                data = trades
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching trades");
            return StatusCode(500, new
            {
                status = "error",
                message = "Failed to fetch trades",
                error = ex.Message
            });
        }
    }

    [AllowAnonymous]
    [HttpGet("events")]
    public async Task Events([FromQuery] string? token = null)
    {
        if (!ValidateSseToken(token)) { Response.StatusCode = 401; return; }

        Response.Headers["Content-Type"] = "text/event-stream";
        Response.Headers["Cache-Control"] = "no-cache";
        Response.Headers["Connection"] = "keep-alive";
        Response.Headers["Access-Control-Allow-Origin"] = "*";
        Response.Headers["Access-Control-Allow-Methods"] = "GET, OPTIONS";
        Response.Headers["Access-Control-Allow-Headers"] = "*";

        var connectionId = Guid.NewGuid().ToString();
        var writer = new StreamWriter(Response.Body);

        _tradeEventHub.AddConnection(connectionId, writer);

        try
        {
            // Send initial connection message
            await writer.WriteAsync($"data: {{\"message\": \"Connected to trade events\", \"connectionId\": \"{connectionId}\"}}\n\n");
            await writer.FlushAsync();

            // Keep the connection alive
            while (!HttpContext.RequestAborted.IsCancellationRequested)
            {
                await Task.Delay(15000); // Send heartbeat every 15 seconds
                await writer.WriteAsync($": heartbeat\n\n");
                await writer.FlushAsync();
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, $"Error in SSE connection {connectionId}");
        }
        finally
        {
            _tradeEventHub.RemoveConnection(connectionId);
        }
    }

    [AllowAnonymous]
    [HttpGet("analysis-stream")]
    public async Task AnalysisStream([FromQuery] string? token = null)
    {
        if (!ValidateSseToken(token)) { Response.StatusCode = 401; return; }

        Response.Headers["Content-Type"] = "text/event-stream";
        Response.Headers["Cache-Control"] = "no-cache";
        Response.Headers["Connection"] = "keep-alive";
        Response.Headers["X-Accel-Buffering"] = "no"; // Disable proxy buffering
        Response.Headers["Access-Control-Allow-Origin"] = "*";
        Response.Headers["Access-Control-Allow-Methods"] = "GET, OPTIONS";
        Response.Headers["Access-Control-Allow-Headers"] = "*";

        var connectionId = Guid.NewGuid().ToString();
        var writer = new StreamWriter(Response.Body);

        _analysisHub.AddConnection(connectionId, writer);

        try
        {
            // Send initial connection message
            await writer.WriteAsync($"data: {{\"message\": \"Connected to analysis stream\", \"connectionId\": \"{connectionId}\"}}\n\n");
            await writer.FlushAsync();

            _logger.LogInformation("Analysis stream client connected: {ConnectionId}", connectionId);

            // Keep the connection alive
            while (!HttpContext.RequestAborted.IsCancellationRequested)
            {
                await Task.Delay(15000); // Send heartbeat every 15 seconds
                await writer.WriteAsync($": heartbeat\n\n");
                await writer.FlushAsync();
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in analysis SSE connection {ConnectionId}", connectionId);
        }
        finally
        {
            _analysisHub.RemoveConnection(connectionId);
            _logger.LogInformation("Analysis stream client disconnected: {ConnectionId}", connectionId);
        }
    }

    [AllowAnonymous]
    [HttpGet("console-stream")]
    public async Task ConsoleStream([FromQuery] string? token = null)
    {
        if (!ValidateSseToken(token)) { Response.StatusCode = 401; return; }

        Response.Headers["Content-Type"] = "text/event-stream";
        Response.Headers["Cache-Control"] = "no-cache";
        Response.Headers["Connection"] = "keep-alive";
        Response.Headers["X-Accel-Buffering"] = "no";
        Response.Headers["Access-Control-Allow-Origin"] = "*";
        Response.Headers["Access-Control-Allow-Methods"] = "GET, OPTIONS";
        Response.Headers["Access-Control-Allow-Headers"] = "*";

        var connectionId = Guid.NewGuid().ToString();
        var writer = new StreamWriter(Response.Body);

        _consoleLogHub.AddConnection(connectionId, writer);

        try
        {
            // Send initial connection message
            await writer.WriteAsync($"data: {{\"message\": \"Connected to console stream\", \"connectionId\": \"{connectionId}\"}}\n\n");
            await writer.FlushAsync();

            // Send recent logs
            var recentLogs = _consoleLogHub.GetRecentLogs(50);
            foreach (var log in recentLogs)
            {
                var jsonData = System.Text.Json.JsonSerializer.Serialize(log, new System.Text.Json.JsonSerializerOptions
                {
                    PropertyNamingPolicy = System.Text.Json.JsonNamingPolicy.CamelCase
                });
                await writer.WriteAsync($"event: log\ndata: {jsonData}\n\n");
                await writer.FlushAsync();
            }

            _logger.LogInformation("Console stream client connected: {ConnectionId}", connectionId);

            // Keep the connection alive
            while (!HttpContext.RequestAborted.IsCancellationRequested)
            {
                await Task.Delay(15000); // Send heartbeat every 15 seconds
                await writer.WriteAsync($": heartbeat\n\n");
                await writer.FlushAsync();
            }
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error in console SSE connection {ConnectionId}", connectionId);
        }
        finally
        {
            _consoleLogHub.RemoveConnection(connectionId);
            _logger.LogInformation("Console stream client disconnected: {ConnectionId}", connectionId);
        }
    }

    [HttpGet("health")]
    public IActionResult Health()
    {
        return Ok(new
        {
            status = "healthy",
            timestamp = DateTime.UtcNow,
            service = "TradeLab Manual Trading API"
        });
    }

    private bool ValidateSseToken(string? token)
    {
        if (string.IsNullOrEmpty(token)) return false;
        try
        {
            var secret = _configuration["Jwt:Secret"]!;
            var key = new Microsoft.IdentityModel.Tokens.SymmetricSecurityKey(System.Text.Encoding.UTF8.GetBytes(secret));
            var handler = new System.IdentityModel.Tokens.Jwt.JwtSecurityTokenHandler();
            handler.ValidateToken(token, new Microsoft.IdentityModel.Tokens.TokenValidationParameters
            {
                ValidateIssuer = true,
                ValidateAudience = true,
                ValidateLifetime = true,
                ValidateIssuerSigningKey = true,
                ValidIssuer = _configuration["Jwt:Issuer"] ?? "TradeLab",
                ValidAudience = _configuration["Jwt:Audience"] ?? "TradeLab",
                IssuerSigningKey = key
            }, out _);
            return true;
        }
        catch { return false; }
    }
}
