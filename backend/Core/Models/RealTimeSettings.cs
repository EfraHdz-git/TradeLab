namespace TradeLab.Core.Models;

/// <summary>
/// Configuration settings for real-time data fetching via WebSocket
/// </summary>
public class RealTimeSettings
{
    /// <summary>
    /// Enable or disable real-time data fetching
    /// </summary>
    public bool Enabled { get; set; }

    /// <summary>
    /// WebSocket URL for Capital.com streaming API
    /// </summary>
    public string WebSocketUrl { get; set; } = "wss://api-streaming-capital.backend-capital.com/connect";

    /// <summary>
    /// List of instruments to fetch data for (e.g., "NATURALGAS", "US100")
    /// </summary>
    public List<string> Instruments { get; set; } = new();

    /// <summary>
    /// List of timeframes/resolutions for candles (e.g., ["HOUR", "HOUR_4", "DAY"])
    /// </summary>
    public List<string> Resolutions { get; set; } = new();

    /// <summary>
    /// Timezone for market hours check (e.g., "Central Standard Time (Mexico)")
    /// </summary>
    public string Timezone { get; set; } = "Central Standard Time (Mexico)";

    /// <summary>
    /// Market open hour in local timezone (24-hour format, e.g., 16 for 4 PM)
    /// </summary>
    public int MarketOpenHour { get; set; } = 16;

    /// <summary>
    /// Market close hour in local timezone (24-hour format, e.g., 15 for 3 PM)
    /// </summary>
    public int MarketCloseHour { get; set; } = 15;

    /// <summary>
    /// Sunday market open hour in local timezone (24-hour format, e.g., 16 for 4 PM)
    /// </summary>
    public int SundayOpenHour { get; set; } = 16;

    /// <summary>
    /// Live trading configuration settings
    /// </summary>
    public LiveTradingSettings LiveTrading { get; set; } = new();
}
