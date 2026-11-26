using System.Collections.Concurrent;
using System.Text.Json;

namespace TradeLab.Services;

/// <summary>
/// Hub for broadcasting console log messages to connected SSE clients
/// </summary>
public class ConsoleLogHub
{
    private readonly ConcurrentDictionary<string, StreamWriter> _connections = new();
    private readonly ConcurrentQueue<ConsoleLogMessage> _logBuffer = new();
    private const int MaxBufferSize = 1000;

    public void AddConnection(string connectionId, StreamWriter writer)
    {
        _connections.TryAdd(connectionId, writer);
        Console.WriteLine($"[ConsoleLogHub] SSE connection added: {connectionId}. Total connections: {_connections.Count}");
    }

    public void RemoveConnection(string connectionId)
    {
        if (_connections.TryRemove(connectionId, out _))
        {
            Console.WriteLine($"[ConsoleLogHub] SSE connection removed: {connectionId}. Total connections: {_connections.Count}");
        }
    }

    public async Task BroadcastLogAsync(ConsoleLogMessage logMessage)
    {
        // Add to buffer
        _logBuffer.Enqueue(logMessage);
        while (_logBuffer.Count > MaxBufferSize)
        {
            _logBuffer.TryDequeue(out _);
        }

        if (_connections.IsEmpty) return;

        // Ensure message doesn't contain problematic characters
        var sanitizedMessage = new ConsoleLogMessage
        {
            Timestamp = logMessage.Timestamp,
            Level = logMessage.Level,
            Message = SanitizeForJson(logMessage.Message),
            Exception = SanitizeForJson(logMessage.Exception)
        };

        var jsonData = JsonSerializer.Serialize(sanitizedMessage, new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
            Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
        });

        var message = $"event: log\ndata: {jsonData}\n\n";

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
                Console.WriteLine($"[ConsoleLogHub] Error broadcasting to {connection.Key}: {ex.Message}");
                disconnectedClients.Add(connection.Key);
            }
        }

        // Clean up disconnected clients
        foreach (var clientId in disconnectedClients)
        {
            RemoveConnection(clientId);
        }
    }

    public List<ConsoleLogMessage> GetRecentLogs(int count = 100)
    {
        return _logBuffer.TakeLast(Math.Min(count, _logBuffer.Count)).ToList();
    }

    private static string SanitizeForJson(string? input)
    {
        if (string.IsNullOrEmpty(input))
            return string.Empty;

        // Remove all control characters that can break JSON
        return System.Text.RegularExpressions.Regex.Replace(input, @"[\x00-\x1F\x7F]", " ");
    }
}

public class ConsoleLogMessage
{
    public DateTime Timestamp { get; set; } = DateTime.UtcNow;
    public string Level { get; set; } = "Information";
    public string Message { get; set; } = string.Empty;
    public string? Exception { get; set; }
}
