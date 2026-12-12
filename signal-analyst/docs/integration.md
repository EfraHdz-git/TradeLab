# TradeLab-Backend ↔ claude-sdk-agent integration plan

This document describes the exact .NET changes to connect TradeLab-Backend to the
analyst service. Keep it as a single source of truth — when the code changes,
update this doc.

## Summary

1. Add two filter toggles per strategy to `tradingsettings.json`.
2. In each strategy's entry-check method: compute both filter verdicts always,
   gate the trade only when the toggle is `true`.
3. Between "ML says yes" and `capitalComService.CreatePositionAsync(...)`, call
   the analyst service at `http://localhost:5030/analyze-signal`. Act on
   `ALLOW` / `BLOCK` / (later) `ADJUST`.
4. Add `AnalystReviewerService` + `IAnalystReviewer` DI binding.
5. Fail open: if the analyst is unreachable, crashes, or times out → proceed
   under the ML/rules verdict.

---

## 1. tradingsettings.json — per-strategy toggles

Add two fields to every strategy section under `TradingDecision`. Default to
`true` to preserve today's behavior on first rollout.

```jsonc
"TradingDecision": {
  "H1MfeMlEntry":  { "Enabled": true, "CounterTrendFilter": true,  "Ema9DistanceFilter": true  },
  "GasbertEntry":  { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },  // event-trained, flip off
  "UsoiiEntry":    { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "LoiEntry":      { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "GoiEntry":      { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "SilvioEntry":   { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "RusEntry":      { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "QuiniEntry":    { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "LibraEntry":    { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "CoopEntry":     { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "YeniEntry":     { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  "DusEntry":      { "Enabled": true, "CounterTrendFilter": false, "Ema9DistanceFilter": false },
  // M15 and HourlyEntry can stay strict for now
  "M15Entry":      { "Enabled": false, "CounterTrendFilter": true,  "Ema9DistanceFilter": true },
  "HourlyEntry":   { "Enabled": false, "CounterTrendFilter": true,  "Ema9DistanceFilter": true }
}
```

Bind into a new section class so it's consumable via `IConfiguration`:

```csharp
public class TradingDecisionStrategyConfig
{
    public bool Enabled { get; set; } = false;
    public bool CounterTrendFilter { get; set; } = true;   // default preserves current behavior
    public bool Ema9DistanceFilter { get; set; } = true;
}
```

## 2. Filter edits — pattern

Apply the same surgery everywhere a filter is today an early-return. Two places
each, four total.

### H1MfeMlStrategy.cs — lines ~296-315 (counter-trend)

Before:
```csharp
bool emaAligned = isLongEntry
    ? ema9Val > ema21Val && ema21Val > ema50Val && currentPrice > ema9Val
    : ema50Val > ema21Val && ema21Val > ema9Val && currentPrice < ema9Val;

if (!emaAligned)
{
    _logger.LogWarning("   🚫 COUNTER-TREND REJECTED: {Direction} blocked — EMAs not aligned",
        mfePrediction.Direction);
    _lastAnalyzedHourCandle = latestCandle.Timestamp;
    return 0;
}
```

After:
```csharp
bool emaAligned = isLongEntry
    ? ema9Val > ema21Val && ema21Val > ema50Val && currentPrice > ema9Val
    : ema50Val > ema21Val && ema21Val > ema9Val && currentPrice < ema9Val;

// Capture filter result for analyst payload — even when disabled as gate
var counterTrendVerdict = new FilterVerdict
{
    EnabledAsGate = _strategyConfig.CounterTrendFilter,
    WouldHave = emaAligned ? "PASS" : "FAIL",
    Detail = emaAligned ? null : "EMA stack not aligned with direction"
};

if (_strategyConfig.CounterTrendFilter && !emaAligned)
{
    _logger.LogWarning("   🚫 COUNTER-TREND REJECTED (filter enabled as gate): {Direction}",
        mfePrediction.Direction);
    _lastAnalyzedHourCandle = latestCandle.Timestamp;
    return 0;
}
else if (!emaAligned)
{
    _logger.LogInformation("   ⚠️  Counter-trend filter would have failed but is DISABLED — passing through to analyst");
}
```

Same pattern for the EMA9 distance filter (H1MfeMlStrategy.cs ~317-333) and the
two in `EventEntryStrategy.cs` (lines ~139 and ~635).

## 3. Analyst service call

### 3a. Add the client interface + impl

```csharp
public interface IAnalystReviewer
{
    Task<AnalystVerdict> ReviewAsync(AnalystRequest req, CancellationToken ct = default);
}

public record AnalystVerdict(
    string Verdict,           // "ALLOW" or "BLOCK"
    double Confidence,
    string Reasoning,
    string[] RedFlags,
    string[] GreenFlags,
    string ReviewId,
    int LatencyMs,
    bool FailOpen);

public class AnalystReviewer : IAnalystReviewer
{
    private readonly HttpClient _http;
    private readonly ILogger<AnalystReviewer> _log;
    public AnalystReviewer(HttpClient http, ILogger<AnalystReviewer> log)
    {
        _http = http;
        _log = log;
        _http.BaseAddress = new Uri("http://localhost:5030");
        _http.Timeout = TimeSpan.FromSeconds(60);
    }

    public async Task<AnalystVerdict> ReviewAsync(AnalystRequest req, CancellationToken ct = default)
    {
        try
        {
            var resp = await _http.PostAsJsonAsync("/analyze-signal", req, ct);
            if (!resp.IsSuccessStatusCode)
                return FailOpen($"HTTP {(int)resp.StatusCode}");
            return (await resp.Content.ReadFromJsonAsync<AnalystVerdict>(cancellationToken: ct))!;
        }
        catch (Exception e)
        {
            _log.LogWarning(e, "Analyst call failed — failing open");
            return FailOpen($"{e.GetType().Name}: {e.Message}");
        }
    }

    private static AnalystVerdict FailOpen(string reason) =>
        new("ALLOW", 0.0, $"Analyst unavailable — {reason}", Array.Empty<string>(), Array.Empty<string>(),
            $"local_failopen_{Guid.NewGuid():N}"[..24], 0, true);
}
```

`Program.cs`:
```csharp
builder.Services.AddHttpClient<IAnalystReviewer, AnalystReviewer>();
```

### 3b. Call it at the injection point

Inside each strategy's `Place*TradeOnAccountAsync` (or equivalent), right before
`CreatePositionAsync`:

```csharp
var analystReq = new AnalystRequest
{
    Signal = new SignalPayload { /* direction, indicators, ml output, etc. */ },
    FilterResults = new FilterResults
    {
        CounterTrend = counterTrendVerdict,
        Ema9Distance = ema9DistanceVerdict
    },
    Context = new SignalContext
    {
        OpenPositionsCount = await _tradeRepository.CountOpenAsync(),
        TodaysPnlUsd = await _pnlService.TodayAsync(),
        LossesTodaySameDirection = dailyLosses,
        DcaGroupState = dcaGroupState
    }
};

var verdict = await _analyst.ReviewAsync(analystReq);

if (verdict.Verdict == "BLOCK")
{
    _logger.LogWarning("   🧠 ANALYST BLOCKED: {Reason}", verdict.Reasoning);
    // Optional: persist the BLOCK reason + red flags to a local log or trades_blocked table
    return 0;
}

_logger.LogInformation("   🧠 ANALYST ALLOWED (conf={Conf:P0}): {Reason}",
    verdict.Confidence, verdict.Reasoning);

// proceed as before
var response = await capitalComService.CreatePositionAsync(epic, direction, positionSize, null, null);
```

## 4. The 4 injection sites

Apply the same 3 changes (capture filter verdict → optionally gate → call analyst
before `CreatePositionAsync`) in:

| File | Line | Method |
|---|---|---|
| `Services/LiveStrategies/H1MfeMlStrategy.cs` | ~296, 317, 449 | `PlaceH1MfeMlTradeOnAccountAsync` |
| `Services/LiveStrategies/EventEntryStrategy.cs` | ~139, 635, and the `CreatePositionAsync` call within | entry method + `Place*` helpers |

## 5. Rollout plan

| Phase | Who | Action |
|---|---|---|
| 0 | — | Deploy claude-sdk-agent to EC2, service running, /health returns ok |
| 1 | .NET | Add TradingDecisionStrategyConfig binding + the 4 filter surgeries. Analyst call NOT wired yet — just capture and log filter verdicts. Verify logs match expectations. |
| 2 | .NET | Wire `IAnalystReviewer` and call it between ML and CreatePositionAsync, but log verdict only — do NOT act on it. Run for 1-2 days; compare analyst verdict history vs actual trade outcomes. |
| 3 | .NET | Flip to actually honor the BLOCK verdict. Monitor closely. |
| 4 | Python | Replace tool stubs with real DB/news implementations one at a time (fetch_historical_candles first, then forex_factory, GDELT, EIA). |
| 5 | Python | Wire natgas_central digest (Playwright credentialed scrape). |
| 6 | Python | Add outcome-backfill job: nightly SQL that joins closed trades → analyst_reviews → writes `trade_outcome` + `pnl_usd`. Makes `recall_similar_past_reviews` useful. |

## 6. Environment

The analyst service listens on `:5030`. TradeLab-Backend calls it via
`http://localhost:5030/analyze-signal` when on the same EC2 host. If the services
are separated later, switch to private IP or service discovery.

## 7. Credentials handling

`tradingsettings.json` currently contains the Capital.com password in plain text
([line 218](../../../TradeLab-Backend/tradingsettings.json#L218)). Outside the
scope of this integration but recommended: move `CapitalCom.Password`,
`CapitalCom.ApiKey`, `MLService` URLs, and any other secrets to `.NET User
Secrets` for dev and AWS Secrets Manager / SSM Parameter Store for prod. The
analyst service follows the same principle — secrets are in its `.env`, never
committed.
