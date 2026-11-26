namespace TradeLab.Core.Models;

public class HistoricalCandle
{
    public long CandleId { get; set; }
    public string Epic { get; set; } = string.Empty;
    public string Resolution { get; set; } = string.Empty;
    public DateTime Timestamp { get; set; }
    public decimal OpenPrice { get; set; }
    public decimal HighPrice { get; set; }
    public decimal LowPrice { get; set; }
    public decimal ClosePrice { get; set; }
    public decimal? Volume { get; set; }
    public DateTime CreatedAt { get; set; }
}
