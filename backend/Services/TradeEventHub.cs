using System.Collections.Concurrent;

namespace TradeLab.Services;

/// <summary>
/// Hub for broadcasting trade events to connected SSE clients
/// </summary>
public class TradeEventHub
{
    private readonly ConcurrentDictionary<string, StreamWriter> _connections = new();

    public void AddConnection(string connectionId, StreamWriter writer)
    {
        _connections.TryAdd(connectionId, writer);
        Console.WriteLine($"SSE connection added: {connectionId}. Total connections: {_connections.Count}");
    }

    public void RemoveConnection(string connectionId)
    {
        _connections.TryRemove(connectionId, out _);
        Console.WriteLine($"SSE connection removed: {connectionId}. Total connections: {_connections.Count}");
    }

    public async Task BroadcastTradeClosedAsync(long tradeId, string instrument, decimal profitLoss)
    {
        var eventData = new
        {
            trade_id = tradeId,
            instrument = instrument,
            profit_loss = profitLoss,
            timestamp = DateTime.UtcNow
        };

        var jsonData = System.Text.Json.JsonSerializer.Serialize(eventData);
        var message = $"event: trade-closed\ndata: {jsonData}\n\n";

        Console.WriteLine($"Broadcasting trade-closed event to {_connections.Count} clients");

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
                Console.WriteLine($"Error sending to connection {connectionId}: {ex.Message}");
                disconnected.Add(connectionId);
            }
        }

        // Remove disconnected clients
        foreach (var connectionId in disconnected)
        {
            RemoveConnection(connectionId);
        }
    }
}
