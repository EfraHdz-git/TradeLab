using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using TradeLab.Core.DTOs;
using TradeLab.Services;

namespace TradeLab.Controllers;

[Authorize]
[ApiController]
[Route("api/[controller]")]
public class ConfigurationController : ControllerBase
{
    private readonly ConfigurationService _configService;
    private readonly ILogger<ConfigurationController> _logger;

    public ConfigurationController(
        ConfigurationService configService,
        ILogger<ConfigurationController> logger)
    {
        _configService = configService;
        _logger = logger;
    }

    /// <summary>
    /// Get all configuration items grouped by category
    /// </summary>
    [HttpGet]
    public async Task<ActionResult<List<ConfigCategoryResponse>>> GetAll()
    {
        try
        {
            var configByCategory = await _configService.GetAllByCategoryAsync();

            var response = configByCategory.Select(kvp => new ConfigCategoryResponse
            {
                Category = kvp.Key,
                Items = kvp.Value.Select(item => new ConfigResponse
                {
                    ConfigKey = item.ConfigKey,
                    ConfigValue = item.ConfigValue,
                    ValueType = item.ValueType,
                    Category = item.Category,
                    Description = item.Description,
                    UpdatedAt = item.UpdatedAt,
                    UpdatedBy = item.UpdatedBy
                }).ToList()
            }).ToList();

            return Ok(response);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching configuration");
            return StatusCode(500, new { error = "Failed to fetch configuration" });
        }
    }

    /// <summary>
    /// Get configuration by category
    /// </summary>
    [HttpGet("category/{category}")]
    public async Task<ActionResult<List<ConfigResponse>>> GetByCategory(string category)
    {
        try
        {
            var allConfig = await _configService.GetAllAsync();
            var categoryConfig = allConfig
                .Where(c => c.Category.Equals(category, StringComparison.OrdinalIgnoreCase))
                .Select(item => new ConfigResponse
                {
                    ConfigKey = item.ConfigKey,
                    ConfigValue = item.ConfigValue,
                    ValueType = item.ValueType,
                    Category = item.Category,
                    Description = item.Description,
                    UpdatedAt = item.UpdatedAt,
                    UpdatedBy = item.UpdatedBy
                }).ToList();

            return Ok(categoryConfig);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error fetching configuration for category {Category}", category);
            return StatusCode(500, new { error = "Failed to fetch configuration" });
        }
    }

    /// <summary>
    /// Update a single configuration value
    /// </summary>
    [HttpPost("update")]
    public async Task<ActionResult> UpdateConfig([FromBody] UpdateConfigRequest request)
    {
        try
        {
            await _configService.UpdateAsync(request.ConfigKey, request.ConfigValue, request.UpdatedBy);

            _logger.LogInformation("Configuration updated via API: {Key} = {Value} by {UpdatedBy}",
                request.ConfigKey, request.ConfigValue, request.UpdatedBy ?? "unknown");

            return Ok(new { message = "Configuration updated successfully" });
        }
        catch (InvalidOperationException ex)
        {
            return NotFound(new { error = ex.Message });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error updating configuration {Key}", request.ConfigKey);
            return StatusCode(500, new { error = "Failed to update configuration" });
        }
    }

    /// <summary>
    /// Update multiple configuration values at once
    /// </summary>
    [HttpPost("update-many")]
    public async Task<ActionResult> UpdateMany([FromBody] List<UpdateConfigRequest> requests)
    {
        try
        {
            var updates = requests.ToDictionary(r => r.ConfigKey, r => r.ConfigValue);
            var updatedBy = requests.FirstOrDefault()?.UpdatedBy;

            await _configService.UpdateManyAsync(updates, updatedBy);

            _logger.LogInformation("{Count} configurations updated via API by {UpdatedBy}",
                requests.Count, updatedBy ?? "unknown");

            return Ok(new { message = $"{requests.Count} configuration(s) updated successfully" });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error updating multiple configurations");
            return StatusCode(500, new { error = "Failed to update configurations" });
        }
    }

    /// <summary>
    /// Reload configuration cache from database
    /// Call this after updating configs to immediately apply changes
    /// </summary>
    [HttpPost("reload")]
    public async Task<ActionResult> ReloadCache()
    {
        try
        {
            await _configService.ReloadCacheAsync();

            _logger.LogInformation("Configuration cache reloaded via API request");

            return Ok(new
            {
                message = "Configuration cache reloaded successfully",
                cacheSize = _configService.CacheSize,
                lastReload = _configService.LastReload
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error reloading configuration cache");
            return StatusCode(500, new { error = "Failed to reload configuration cache" });
        }
    }

    /// <summary>
    /// Get cache statistics
    /// </summary>
    [HttpGet("stats")]
    public ActionResult GetCacheStats()
    {
        return Ok(new
        {
            cacheSize = _configService.CacheSize,
            lastReload = _configService.LastReload,
            cacheAge = DateTime.UtcNow - _configService.LastReload
        });
    }
}
