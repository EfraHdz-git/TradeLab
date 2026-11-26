using System.Collections.Concurrent;
using System.Text.Json;
using System.Linq;

namespace TradeLab.Services;

/// <summary>
/// Hub for broadcasting position monitor snapshots to connected SSE clients.
/// Stores the latest snapshot so new clients get data immediately on connect.
/// </summary>
public class PositionMonitorHub
{
    private readonly ConcurrentDictionary<string, StreamWriter> _connections = new();
    private MonitorSnapshot? _latestSnapshot;
    private CycleSummaryDto? _latestCycleSummary;
    private readonly object _snapshotLock = new();
    private readonly List<BlockedSignal> _blockedSignals = new();
    private readonly object _blockedLock = new();

    public void AddBlockedSignal(BlockedSignal signal)
    {
        lock (_blockedLock)
        {
            _blockedSignals.Add(signal);
            // Keep last 50 signals only
            if (_blockedSignals.Count > 50)
                _blockedSignals.RemoveAt(0);
        }
    }

    public List<BlockedSignal> GetTodaysBlockedSignals()
    {
        lock (_blockedLock)
        {
            var todayUtc = DateTime.UtcNow.Date;
            return _blockedSignals.Where(s => s.Timestamp >= todayUtc).ToList();
        }
    }

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };

    public void AddConnection(string connectionId, StreamWriter writer)
    {
        _connections.TryAdd(connectionId, writer);
        Console.WriteLine($"[PositionMonitorHub] SSE connection added: {connectionId}. Total connections: {_connections.Count}");
    }

    public void RemoveConnection(string connectionId)
    {
        if (_connections.TryRemove(connectionId, out _))
        {
            Console.WriteLine($"[PositionMonitorHub] SSE connection removed: {connectionId}. Total connections: {_connections.Count}");
        }
    }

    public MonitorSnapshot? GetLatestSnapshot()
    {
        lock (_snapshotLock)
        {
            return _latestSnapshot;
        }
    }

    public CycleSummaryDto? GetLatestCycleSummary()
    {
        lock (_snapshotLock)
        {
            return _latestCycleSummary;
        }
    }

    public async Task BroadcastSnapshotAsync(MonitorSnapshot snapshot)
    {
        lock (_snapshotLock)
        {
            _latestSnapshot = snapshot;
        }

        if (_connections.IsEmpty) return;

        var jsonData = JsonSerializer.Serialize(snapshot, JsonOptions);
        var message = $"event: monitor-update\ndata: {jsonData}\n\n";

        var disconnectedClients = new List<string>();

        foreach (var connection in _connections)
        {
            try
            {
                await connection.Value.WriteAsync(message);
                await connection.Value.FlushAsync();
            }
            catch (Exception ex)
            {
                Console.WriteLine($"[PositionMonitorHub] Error broadcasting to {connection.Key}: {ex.Message}");
                disconnectedClients.Add(connection.Key);
            }
        }

        foreach (var clientId in disconnectedClients)
        {
            RemoveConnection(clientId);
        }
    }

    public async Task BroadcastCycleSummaryAsync(CycleSummaryDto summary)
    {
        lock (_snapshotLock)
        {
            _latestCycleSummary = summary;
        }

        if (_connections.IsEmpty) return;

        var jsonData = JsonSerializer.Serialize(summary, JsonOptions);
        var message = $"event: cycle-summary\ndata: {jsonData}\n\n";

        var disconnectedClients = new List<string>();

        foreach (var connection in _connections)
        {
            try
            {
                await connection.Value.WriteAsync(message);
                await connection.Value.FlushAsync();
            }
            catch (Exception ex)
            {
                Console.WriteLine($"[PositionMonitorHub] Error broadcasting cycle-summary to {connection.Key}: {ex.Message}");
                disconnectedClients.Add(connection.Key);
            }
        }

        foreach (var clientId in disconnectedClients)
        {
            RemoveConnection(clientId);
        }
    }
}

// ── DTOs ──────────────────────────────────────────────────────────────

public class MonitorSnapshot
{
    public DateTime Timestamp { get; set; } = DateTime.UtcNow;
    public int TotalPositions { get; set; }
    public decimal TotalPL { get; set; }
    public List<MonitorPosition> Positions { get; set; } = new();
    public List<BlockedSignal> BlockedSignals { get; set; } = new();
}

public class BlockedSignal
{
    public DateTime Timestamp { get; set; }
    public string Model { get; set; } = string.Empty;
    public string Instrument { get; set; } = string.Empty;
    public string Direction { get; set; } = string.Empty;
    public string EventType { get; set; } = string.Empty;
    public double Score { get; set; }
    public string Reason { get; set; } = string.Empty;
}

public class MonitorPosition
{
    public long TradeId { get; set; }
    public string Instrument { get; set; } = string.Empty;
    public string Direction { get; set; } = string.Empty;
    public string Model { get; set; } = string.Empty;
    public decimal EntryPrice { get; set; }
    public decimal CurrentPrice { get; set; }
    public decimal CurrentPL { get; set; }
    public decimal RValue { get; set; }       // R in MXN (size * RPerUnit)
    public decimal CurrentR { get; set; }     // currentPL / RValue
    public int Tier { get; set; }             // 0, 1, or 2
    public decimal MaxProfit { get; set; }    // max P/L seen
    public decimal ProtectedProfit { get; set; } // locked profit amount
    public decimal StopLevel { get; set; }    // current stop price
    public decimal Size { get; set; }
    public string Duration { get; set; } = string.Empty;
    public DateTime EntryTime { get; set; }
    public decimal Tier1ThresholdR { get; set; }  // Per-instrument Tier1 threshold in R units
    public string ExitMode { get; set; } = "DynamicStop"; // "DynamicStop" or "FixedTP"
    public decimal? TakeProfitR { get; set; }  // TP target in R units (for FixedTP mode)

    // DCA-specific fields (null for non-DCA positions)
    public int? DcaGroupId { get; set; }
    public int? DcaEntriesFilled { get; set; }
    public int? DcaMaxEntries { get; set; }
    public string? DcaStatus { get; set; }
    public decimal? DcaDropR { get; set; }
    public decimal? DcaNextTriggerR { get; set; }
    public decimal? DcaHardStopR { get; set; }
    public decimal? DcaStopProximityR { get; set; }
}

// ── Cycle Summary DTOs ───────────────────────────────────────────────

public class CycleSummaryDto
{
    public DateTime Timestamp { get; set; } = DateTime.UtcNow;
    public string CycleTime { get; set; } = string.Empty;
    public bool IsHourlyCycle { get; set; }
    public bool CandlesFetched { get; set; }
    public bool Success { get; set; }
    public List<CycleModelResult> Models { get; set; } = new();
    public string SummaryText { get; set; } = string.Empty;
}

public class CycleModelResult
{
    public string ModelName { get; set; } = string.Empty;
    public bool Checked { get; set; }
    public int TradesEntered { get; set; }
}
