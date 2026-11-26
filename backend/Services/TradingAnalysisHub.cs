using System.Collections.Concurrent;
using System.Text.Json;
using TradeLab.Core.Models;

namespace TradeLab.Services;

/// <summary>
/// Hub for broadcasting live trading analysis events to connected SSE clients
/// </summary>
public class TradingAnalysisHub
{
    private readonly ConcurrentDictionary<string, StreamWriter> _connections = new();

    public void AddConnection(string connectionId, StreamWriter writer)
    {
        _connections.TryAdd(connectionId, writer);
        Console.WriteLine($"[TradingAnalysisHub] SSE connection added: {connectionId}. Total connections: {_connections.Count}");
    }

    public void RemoveConnection(string connectionId)
    {
        _connections.TryRemove(connectionId, out _);
        Console.WriteLine($"[TradingAnalysisHub] SSE connection removed: {connectionId}. Total connections: {_connections.Count}");
    }

    /// <summary>
    /// Broadcasts an analysis event to all connected clients
    /// </summary>
    public async Task BroadcastEventAsync(AnalysisEvent analysisEvent)
    {
        if (_connections.IsEmpty)
        {
            return; // No clients connected, skip broadcasting
        }

        var jsonData = JsonSerializer.Serialize(analysisEvent, new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase
        });

        var message = $"event: analysis\ndata: {jsonData}\n\n";

        Console.WriteLine($"[TradingAnalysisHub] Broadcasting {analysisEvent.EventType} event to {_connections.Count} clients: {analysisEvent.Message}");

        var disconnected = new List<string>();

        foreach (var (connectionId, writer) in _connections)
        {
            try
            {
                await writer.WriteAsync(message);
                await writer.FlushAsync();
            }
            catch (Exception ex)
            {
                Console.WriteLine($"[TradingAnalysisHub] Error sending to connection {connectionId}: {ex.Message}");
                disconnected.Add(connectionId);
            }
        }

        // Remove disconnected clients
        foreach (var connectionId in disconnected)
        {
            RemoveConnection(connectionId);
        }
    }

    /// <summary>
    /// Helper method to create and broadcast an event in one call
    /// </summary>
    public async Task BroadcastAsync(
        string eventType,
        string instrument,
        string resolution,
        string message,
        DateTime? candleTime = null,
        AnalysisEventDetails? details = null)
    {
        var analysisEvent = new AnalysisEvent
        {
            Timestamp = DateTime.UtcNow,
            EventType = eventType,
            Instrument = instrument,
            Resolution = resolution,
            CandleTime = candleTime,
            Message = message,
            Details = details
        };

        await BroadcastEventAsync(analysisEvent);
    }

    /// <summary>
    /// Get count of connected clients
    /// </summary>
    public int GetConnectionCount() => _connections.Count;
}
