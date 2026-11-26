using System.Net;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Core.DTOs;
using TradeLab.Services;

namespace TradeLab.Controllers;

/// <summary>
/// Internal-only trade placement endpoint for the NatGasAgent discovery agent
/// (claude-sdk-agent service running on the same host at :5030).
///
/// Accepts trades without a JWT but REJECTS any request whose remote IP isn't
/// loopback (127.0.0.1 or ::1). This prevents the endpoint from being called
/// from the public internet even if exposed via a misconfigured Nginx route.
///
/// Delegates to the same <see cref="ManualTradingService.ProcessSignalAsync"/>
/// that the human-facing ManualTradingController uses — same side-effects, same
/// position monitor integration, just a different authentication path.
/// </summary>
[AllowAnonymous]
[ApiController]
[Route("api/[controller]")]
public class NatGasAgentTradingController : ControllerBase
{
    private readonly ManualTradingService _manualTradingService;
    private readonly ILogger<NatGasAgentTradingController> _logger;

    public NatGasAgentTradingController(
        ManualTradingService manualTradingService,
        ILogger<NatGasAgentTradingController> logger)
    {
        _manualTradingService = manualTradingService;
        _logger = logger;
    }

    [HttpPost("signal")]
    public async Task<IActionResult> Signal([FromBody] TradeSignalRequest? request)
    {
        // Localhost-only guard. Anything that isn't loopback is rejected up front.
        var remote = HttpContext.Connection.RemoteIpAddress;
        if (remote == null || !IsLoopback(remote))
        {
            _logger.LogWarning("NatGasAgentTrading.Signal rejected non-loopback request from {Ip}", remote);
            return StatusCode((int)HttpStatusCode.Forbidden, new
            {
                status = "error",
                message = "this endpoint is restricted to loopback (127.0.0.1 / ::1) callers"
            });
        }

        if (request == null)
        {
            return BadRequest(new { status = "error", message = "Invalid signal data" });
        }

        // Basic validation — mirrors ManualTradingController
        if (string.IsNullOrWhiteSpace(request.Instrument))
        {
            return BadRequest(new { status = "error", message = "instrument is required" });
        }
        if (string.IsNullOrWhiteSpace(request.SignalType))
        {
            return BadRequest(new { status = "error", message = "signal_type is required (LONG, SHORT, or EXIT)" });
        }
        if (string.IsNullOrWhiteSpace(request.TradeId))
        {
            return BadRequest(new { status = "error", message = "trade_id is required" });
        }

        var signalTypeUpper = request.SignalType.ToUpperInvariant();
        if ((signalTypeUpper == "LONG" || signalTypeUpper == "SHORT") && request.Size <= 0)
        {
            return BadRequest(new { status = "error", message = "size is required for LONG/SHORT signals" });
        }

        _logger.LogInformation(
            "NatGasAgentTrading.Signal from loopback: {SignalType} {Instrument} size={Size} tradeId={TradeId}",
            request.SignalType, request.Instrument, request.Size, request.TradeId);

        try
        {
            var response = await _manualTradingService.ProcessSignalAsync(request);
            return Ok(response);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "NatGasAgentTrading.Signal failed for tradeId {TradeId}", request.TradeId);
            return StatusCode(500, new { status = "error", message = ex.Message });
        }
    }

    private static bool IsLoopback(IPAddress ip)
    {
        if (IPAddress.IsLoopback(ip)) return true;
        // Some kernels present loopback as ::ffff:127.0.0.1 (IPv4-mapped IPv6)
        if (ip.IsIPv4MappedToIPv6)
        {
            var mapped = ip.MapToIPv4();
            return IPAddress.IsLoopback(mapped);
        }
        return false;
    }
}
