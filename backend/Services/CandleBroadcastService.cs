using System.Collections.Concurrent;
using System.Text.Json;

namespace TradeLab.Services;

/// <summary>
/// Service for broadcasting new candles to SSE clients
/// </summary>
public class CandleBroadcastService
{
    private readonly ConcurrentDictionary<string, List<Func<string, Task>>> _subscribers = new();
    private readonly ILogger<CandleBroadcastService> _logger;

    public CandleBroadcastService(ILogger<CandleBroadcastService> logger)
    {
        _logger = logger;
    }

    /// <summary>
    /// Subscribe to candles for a specific instrument and resolution
    /// </summary>
    public string Subscribe(string epic, string resolution, Func<string, Task> onCandleReceived)
    {
        var key = GetSubscriptionKey(epic, resolution);
        var subscriberId = Guid.NewGuid().ToString();

        _subscribers.AddOrUpdate(
            key,
            _ => new List<Func<string, Task>> { onCandleReceived },
            (_, existingList) =>
            {
                existingList.Add(onCandleReceived);
                return existingList;
            }
        );

        _logger.LogInformation("New SSE subscriber for {Epic} {Resolution}", epic, resolution);
        return subscriberId;
    }

    /// <summary>
    /// Broadcast a new candle to all subscribers
    /// </summary>
    public async Task BroadcastCandleAsync(string epic, string resolution, object candleData)
    {
        var key = GetSubscriptionKey(epic, resolution);

        if (_subscribers.TryGetValue(key, out var subscribers) && subscribers.Any())
        {
            var json = JsonSerializer.Serialize(candleData);
            _logger.LogInformation("Broadcasting candle to {Count} subscribers for {Epic} {Resolution}",
                subscribers.Count, epic, resolution);

            var tasks = subscribers.Select(subscriber =>
            {
                try
                {
                    return subscriber(json);
                }
                catch (Exception ex)
                {
                    _logger.LogError(ex, "Error broadcasting to subscriber");
                    return Task.CompletedTask;
                }
            });

            await Task.WhenAll(tasks);
        }
    }

    private string GetSubscriptionKey(string epic, string resolution) => $"{epic}:{resolution}";
}
