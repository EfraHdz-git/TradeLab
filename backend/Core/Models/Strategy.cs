namespace TradeLab.Core.Models;

public class Strategy
{
    public int StrategyId { get; set; }
    public int UserId { get; set; }
    public string StrategyName { get; set; } = string.Empty;
    public string StrategyType { get; set; } = string.Empty;
    public string? Description { get; set; }
    public string? Parameters { get; set; } // JSON string
    public bool IsActive { get; set; }
    public DateTime CreatedAt { get; set; }
    public DateTime UpdatedAt { get; set; }
}
