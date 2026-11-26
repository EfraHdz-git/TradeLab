using System.Net.Http.Json;
using TradeLab.Core.DTOs;
using TradeLab.Core.Interfaces;

namespace TradeLab.Services;

/// <summary>
/// HTTP client for the claude-sdk-agent analyst service. Reviews each pre-placement
/// trade signal. Fails CLOSED on any transport/parse error — returns BLOCK with
/// FailOpen=true so the trade is skipped when the analyst is unreachable. The
/// analyst is TradeLab's only qualitative guardrail; without a successful review
/// we don't trade.
/// </summary>
public class AnalystReviewer : IAnalystReviewer
{
    private readonly HttpClient _http;
    private readonly ILogger<AnalystReviewer> _log;
    private readonly bool _enabled;

    public AnalystReviewer(HttpClient http, ILogger<AnalystReviewer> log, IConfiguration configuration)
    {
        _http = http;
        _log = log;
        var baseUrl = configuration["AnalystService:BaseUrl"] ?? "http://localhost:5030";
        var timeoutSec = configuration.GetValue<int?>("AnalystService:TimeoutSeconds") ?? 150;
        _enabled = configuration.GetValue<bool?>("AnalystService:Enabled") ?? true;
        _http.BaseAddress = new Uri(baseUrl);
        _http.Timeout = TimeSpan.FromSeconds(timeoutSec);
    }

    public async Task<AnalystVerdict> ReviewAsync(AnalystRequest req, CancellationToken ct = default)
    {
        if (!_enabled)
        {
            // Bypass: return a synthetic APPROVE so downstream strategies proceed to placement.
            // Used when the analyst-service Claude subprocess is broken/expired and the operator
            // wants ML signals to route straight through without the qualitative guardrail.
            return SyntheticApprove();
        }

        try
        {
            var resp = await _http.PostAsJsonAsync("/analyze-signal", req, ct);
            if (!resp.IsSuccessStatusCode)
            {
                var body = await resp.Content.ReadAsStringAsync(ct);
                _log.LogWarning("Analyst returned HTTP {Code}: {Body}", (int)resp.StatusCode, body);
                return FailClosed($"HTTP {(int)resp.StatusCode}");
            }
            var verdict = await resp.Content.ReadFromJsonAsync<AnalystVerdict>(cancellationToken: ct);
            if (verdict == null)
            {
                return FailClosed("null response");
            }
            return verdict;
        }
        catch (TaskCanceledException)
        {
            _log.LogWarning("Analyst call timed out — failing closed");
            return FailClosed("timeout");
        }
        catch (Exception e)
        {
            _log.LogWarning(e, "Analyst call failed — failing closed");
            return FailClosed($"{e.GetType().Name}: {e.Message}");
        }
    }

    // Analyst is the only qualitative guardrail. When we can't reach it, default
    // to BLOCK so the trade is skipped. FailOpen=true still flags the verdict as
    // a synthetic fallback (not an opinion the agent actually formed).
    private static AnalystVerdict FailClosed(string reason) => new()
    {
        Verdict = "BLOCK",
        Confidence = 0m,
        Reasoning = $"Analyst unavailable — {reason}. Blocking trade: no review = no entry.",
        RedFlags = new[] { $"analyst unreachable: {reason}" },
        GreenFlags = Array.Empty<string>(),
        ReviewId = $"local_failclosed_{Guid.NewGuid():N}"[..24],
        LatencyMs = 0,
        FailOpen = true,  // "was a synthetic/fallback response" — name kept for DB compat
    };

    // Bypass mode (`AnalystService:Enabled=false`): the strategy proceeds as if the
    // analyst had cleanly approved. The verdict is stamped as synthetic (FailOpen=true)
    // so DB audit rows still show it was not a real opinion, and downstream strategies
    // that inspect Verdict==\"BLOCK\" continue past the check.
    private static AnalystVerdict SyntheticApprove() => new()
    {
        Verdict = "APPROVE",
        Confidence = 0m,
        Reasoning = "Analyst gating disabled (AnalystService:Enabled=false). Auto-approved.",
        RedFlags = Array.Empty<string>(),
        GreenFlags = Array.Empty<string>(),
        ReviewId = $"local_bypass_{Guid.NewGuid():N}"[..24],
        LatencyMs = 0,
        FailOpen = true,
    };
}
