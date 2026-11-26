namespace TradeLab.Core.DTOs;

public class UpdateConfigRequest
{
    public string ConfigKey { get; set; } = string.Empty;
    public string ConfigValue { get; set; } = string.Empty;
    public string? UpdatedBy { get; set; }
}

public class ConfigResponse
{
    public string ConfigKey { get; set; } = string.Empty;
    public string ConfigValue { get; set; } = string.Empty;
    public string ValueType { get; set; } = string.Empty;
    public string Category { get; set; } = string.Empty;
    public string? Description { get; set; }
    public DateTime UpdatedAt { get; set; }
    public string? UpdatedBy { get; set; }
}

public class ConfigCategoryResponse
{
    public string Category { get; set; } = string.Empty;
    public List<ConfigResponse> Items { get; set; } = new();
}
