using System.Text.Json;
using Dapper;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Data.SqlClient;
using TradeLab.Services;

namespace TradeLab.Controllers;

public class AnalystReviewDto
{
    public string ReviewId { get; set; } = string.Empty;
    public string Strategy { get; set; } = string.Empty;
    public string Instrument { get; set; } = string.Empty;
    public string Direction { get; set; } = string.Empty;
    public string Verdict { get; set; } = string.Empty;
    public decimal? Confidence { get; set; }
    public string? Reasoning { get; set; }
    public string[] RedFlags { get; set; } = Array.Empty<string>();
    public string[] GreenFlags { get; set; } = Array.Empty<string>();
    public DateTime TriggeredAt { get; set; }
    public DateTime CreatedAt { get; set; }
    public int? LatencyMs { get; set; }
    public int? ToolsUsed { get; set; }
    public bool FailOpen { get; set; }
    public long? MatchedTradeId { get; set; }
    public string? TradeOutcome { get; set; }
    public decimal? PnlUsd { get; set; }
    public DateTime? OutcomeWrittenAt { get; set; }
}

public class AgentSignalDto
{
    public string SignalId { get; set; } = string.Empty;
    public DateTime GeneratedAt { get; set; }
    public string Instrument { get; set; } = string.Empty;
    public string Timeframe { get; set; } = string.Empty;
    public DateTime CandleCloseAt { get; set; }
    public string Action { get; set; } = string.Empty;           // TRADE | PASS
    public string? Direction { get; set; }                        // BUY | SELL | null
    public string? SetupType { get; set; }
    public decimal? EntryPrice { get; set; }
    public decimal? StopPrice { get; set; }
    public decimal? TargetPrice { get; set; }
    public decimal? PositionSize { get; set; }
    public decimal? Confidence { get; set; }
    public string? Reasoning { get; set; }
    public int? ToolsUsed { get; set; }
    public int? LatencyMs { get; set; }
    public bool FailOpen { get; set; }
    public string? ReviewerReviewId { get; set; }
    public string? ReviewerVerdict { get; set; }
    public string? ReviewerReasoning { get; set; }
    public bool Placed { get; set; }
    public long? TradeId { get; set; }
    public string? PlacementError { get; set; }
    public string? TradeOutcome { get; set; }                     // WIN | LOSS | BREAKEVEN | BLOCKED | NO_TRADE
    public decimal? PnlUsd { get; set; }
    public DateTime? OutcomeWrittenAt { get; set; }
}

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class PositionMonitorController : ControllerBase
{
    private readonly PositionMonitorHub _monitorHub;
    private readonly IConfiguration _configuration;
    private readonly ILogger<PositionMonitorController> _logger;

    public PositionMonitorController(
        PositionMonitorHub monitorHub,
        IConfiguration configuration,
        ILogger<PositionMonitorController> logger)
    {
        _monitorHub = monitorHub;
        _configuration = configuration;
        _logger = logger;
    }

    [AllowAnonymous]
    [HttpGet("status-stream")]
    public async Task StatusStream([FromQuery] string? token = null)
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

        _monitorHub.AddConnection(connectionId, writer);

        try
        {
            // Send initial connection message
            await writer.WriteAsync($"data: {{\"message\": \"Connected to monitor stream\", \"connectionId\": \"{connectionId}\"}}\n\n");
            await writer.FlushAsync();

            // Send latest snapshot immediately if available
            var latestSnapshot = _monitorHub.GetLatestSnapshot();
            if (latestSnapshot != null)
            {
                var jsonData = System.Text.Json.JsonSerializer.Serialize(latestSnapshot, new System.Text.Json.JsonSerializerOptions
                {
                    PropertyNamingPolicy = System.Text.Json.JsonNamingPolicy.CamelCase
                });
                await writer.WriteAsync($"event: monitor-update\ndata: {jsonData}\n\n");
                await writer.FlushAsync();
            }

            // Send latest cycle summary if available
            var latestCycle = _monitorHub.GetLatestCycleSummary();
            if (latestCycle != null)
            {
                var cycleJson = System.Text.Json.JsonSerializer.Serialize(latestCycle, new System.Text.Json.JsonSerializerOptions
                {
                    PropertyNamingPolicy = System.Text.Json.JsonNamingPolicy.CamelCase
                });
                await writer.WriteAsync($"event: cycle-summary\ndata: {cycleJson}\n\n");
                await writer.FlushAsync();
            }

            _logger.LogInformation("Monitor stream client connected: {ConnectionId}", connectionId);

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
            _logger.LogError(ex, "Error in monitor SSE connection {ConnectionId}", connectionId);
        }
        finally
        {
            _monitorHub.RemoveConnection(connectionId);
            _logger.LogInformation("Monitor stream client disconnected: {ConnectionId}", connectionId);
        }
    }

    /// <summary>
    /// Return the most recent analyst reviews (verdicts from the claude-sdk-agent service)
    /// with their trade outcomes when the nightly backfill has joined them. Used by the
    /// LiveMonitor "Analyst Reviews" tab.
    /// </summary>
    [HttpGet("analyst-reviews")]
    public async Task<IActionResult> GetAnalystReviews(
        [FromQuery] int limit = 50,
        [FromQuery] string? instrument = null,
        [FromQuery] string? verdict = null)
    {
        limit = Math.Clamp(limit, 1, 200);
        var connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");

        var where = new List<string>();
        var p = new DynamicParameters();
        p.Add("limit", limit);
        if (!string.IsNullOrEmpty(instrument)) { where.Add("instrument = @instrument"); p.Add("instrument", instrument); }
        if (!string.IsNullOrEmpty(verdict))    { where.Add("verdict = @verdict");       p.Add("verdict", verdict.ToUpperInvariant()); }

        var whereClause = where.Count > 0 ? "WHERE " + string.Join(" AND ", where) : "";
        var sql = $@"
            SELECT TOP (@limit)
                review_id           AS ReviewId,
                strategy            AS Strategy,
                instrument          AS Instrument,
                direction           AS Direction,
                verdict             AS Verdict,
                verdict_confidence  AS Confidence,
                reasoning           AS Reasoning,
                red_flags           AS RedFlagsJson,
                green_flags         AS GreenFlagsJson,
                triggered_at        AS TriggeredAt,
                created_at          AS CreatedAt,
                latency_ms          AS LatencyMs,
                tools_used          AS ToolsUsed,
                fail_open           AS FailOpen,
                matched_trade_id    AS MatchedTradeId,
                trade_outcome       AS TradeOutcome,
                pnl_usd             AS PnlUsd,
                outcome_written_at  AS OutcomeWrittenAt
            FROM analyst_reviews
            {whereClause}
            ORDER BY created_at DESC";

        try
        {
            using var conn = new SqlConnection(connectionString);
            await conn.OpenAsync();
            var rows = (await conn.QueryAsync(sql, p)).ToList();

            var result = rows.Select(r => new AnalystReviewDto
            {
                ReviewId         = (string)r.ReviewId,
                Strategy         = (string)r.Strategy,
                Instrument       = (string)r.Instrument,
                Direction        = (string)r.Direction,
                Verdict          = (string)r.Verdict,
                Confidence       = (decimal?)r.Confidence,
                Reasoning        = (string?)r.Reasoning,
                RedFlags         = ParseJsonArray((string?)r.RedFlagsJson),
                GreenFlags       = ParseJsonArray((string?)r.GreenFlagsJson),
                TriggeredAt      = (DateTime)r.TriggeredAt,
                CreatedAt        = (DateTime)r.CreatedAt,
                LatencyMs        = (int?)r.LatencyMs,
                ToolsUsed        = (int?)r.ToolsUsed,
                FailOpen         = Convert.ToBoolean(r.FailOpen),
                MatchedTradeId   = (long?)r.MatchedTradeId,
                TradeOutcome     = (string?)r.TradeOutcome,
                PnlUsd           = (decimal?)r.PnlUsd,
                OutcomeWrittenAt = (DateTime?)r.OutcomeWrittenAt,
            }).ToList();

            return Ok(result);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching analyst reviews");
            return StatusCode(500, new { error = "Failed to fetch analyst reviews", detail = ex.Message });
        }
    }

    private static string[] ParseJsonArray(string? json)
    {
        if (string.IsNullOrWhiteSpace(json)) return Array.Empty<string>();
        try { return JsonSerializer.Deserialize<string[]>(json) ?? Array.Empty<string>(); }
        catch { return Array.Empty<string>(); }
    }

    /// <summary>
    /// Return NatGasAgent discovery signals (TRADE or PASS) with their reviewer verdict,
    /// placement outcome, and final trade result when available. Used by the LiveMonitor
    /// "Agent Signals" tab.
    /// </summary>
    [HttpGet("agent-signals")]
    public async Task<IActionResult> GetAgentSignals([FromQuery] int limit = 50)
    {
        limit = Math.Clamp(limit, 1, 200);
        var connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");

        var sql = @"
            SELECT TOP (@limit)
                signal_id             AS SignalId,
                generated_at          AS GeneratedAt,
                instrument            AS Instrument,
                timeframe             AS Timeframe,
                candle_close_at       AS CandleCloseAt,
                action                AS Action,
                direction             AS Direction,
                setup_type            AS SetupType,
                entry_price           AS EntryPrice,
                stop_price            AS StopPrice,
                target_price          AS TargetPrice,
                position_size         AS PositionSize,
                confidence            AS Confidence,
                reasoning             AS Reasoning,
                tools_used            AS ToolsUsed,
                latency_ms            AS LatencyMs,
                fail_open             AS FailOpen,
                reviewer_review_id    AS ReviewerReviewId,
                reviewer_verdict      AS ReviewerVerdict,
                reviewer_reasoning    AS ReviewerReasoning,
                placed                AS Placed,
                trade_id              AS TradeId,
                placement_error       AS PlacementError,
                trade_outcome         AS TradeOutcome,
                pnl_usd               AS PnlUsd,
                outcome_written_at    AS OutcomeWrittenAt
            FROM agent_signals
            ORDER BY generated_at DESC";

        try
        {
            using var conn = new SqlConnection(connectionString);
            await conn.OpenAsync();
            var rows = (await conn.QueryAsync(sql, new { limit })).ToList();

            var result = rows.Select(r => new AgentSignalDto
            {
                SignalId         = (string)r.SignalId,
                GeneratedAt      = (DateTime)r.GeneratedAt,
                Instrument       = (string)r.Instrument,
                Timeframe        = (string)r.Timeframe,
                CandleCloseAt    = (DateTime)r.CandleCloseAt,
                Action           = (string)r.Action,
                Direction        = (string?)r.Direction,
                SetupType        = (string?)r.SetupType,
                EntryPrice       = (decimal?)r.EntryPrice,
                StopPrice        = (decimal?)r.StopPrice,
                TargetPrice      = (decimal?)r.TargetPrice,
                PositionSize     = (decimal?)r.PositionSize,
                Confidence       = (decimal?)r.Confidence,
                Reasoning        = (string?)r.Reasoning,
                ToolsUsed        = (int?)r.ToolsUsed,
                LatencyMs        = (int?)r.LatencyMs,
                FailOpen         = Convert.ToBoolean(r.FailOpen),
                ReviewerReviewId = (string?)r.ReviewerReviewId,
                ReviewerVerdict  = (string?)r.ReviewerVerdict,
                ReviewerReasoning = (string?)r.ReviewerReasoning,
                Placed           = Convert.ToBoolean(r.Placed),
                TradeId          = (long?)r.TradeId,
                PlacementError   = (string?)r.PlacementError,
                TradeOutcome     = (string?)r.TradeOutcome,
                PnlUsd           = (decimal?)r.PnlUsd,
                OutcomeWrittenAt = (DateTime?)r.OutcomeWrittenAt,
            }).ToList();

            return Ok(result);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching agent signals");
            return StatusCode(500, new { error = "Failed to fetch agent signals", detail = ex.Message });
        }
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
