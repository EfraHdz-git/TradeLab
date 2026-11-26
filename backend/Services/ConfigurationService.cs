using System.Text.Json;
using Microsoft.Data.SqlClient;
using Dapper;
using TradeLab.Core.Models;

namespace TradeLab.Services;

/// <summary>
/// Singleton service for managing dynamic configuration from database
/// Caches values in memory and reloads on notification from frontend
/// </summary>
public class ConfigurationService
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<ConfigurationService> _logger;
    private readonly string _connectionString;

    // In-memory cache
    private Dictionary<string, ConfigItem> _cache = new();
    private readonly SemaphoreSlim _cacheLock = new(1, 1);
    private DateTime _lastReload = DateTime.MinValue;

    public ConfigurationService(
        IConfiguration configuration,
        ILogger<ConfigurationService> logger)
    {
        _configuration = configuration;
        _logger = logger;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");

        // Load cache on startup
        ReloadCacheAsync().GetAwaiter().GetResult();
    }

    /// <summary>
    /// Get configuration value with type conversion
    /// Falls back to appsettings.json if not found in database cache
    /// </summary>
    public T Get<T>(string key, T defaultValue)
    {
        try
        {
            // First check database cache
            if (_cache.TryGetValue(key, out var item))
            {
                return ConvertValue<T>(item.ConfigValue, item.ValueType);
            }

            // Fall back to appsettings.json (IConfiguration)
            // IConfiguration uses colon (:) for nested keys, but database uses dot (.)
            // Try both formats to ensure compatibility
            var colonKey = key.Replace('.', ':');
            var appSettingsValue = _configuration.GetValue<T>(colonKey);
            if (appSettingsValue != null && !appSettingsValue.Equals(default(T)))
            {
                return appSettingsValue;
            }

            // Also try the original key format (dot notation)
            appSettingsValue = _configuration.GetValue<T>(key);
            if (appSettingsValue != null && !appSettingsValue.Equals(default(T)))
            {
                return appSettingsValue;
            }

            _logger.LogWarning("Configuration key '{Key}' not found in cache or appsettings.json, using default value", key);
            return defaultValue;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting configuration key '{Key}', using default value", key);
            return defaultValue;
        }
    }

    /// <summary>
    /// Reload cache from database (called on notification from frontend)
    /// </summary>
    public async Task ReloadCacheAsync()
    {
        await _cacheLock.WaitAsync();
        try
        {
            using var connection = new SqlConnection(_connectionString);
            var items = await connection.QueryAsync<ConfigItem>(
                "SELECT config_key AS ConfigKey, config_value AS ConfigValue, value_type AS ValueType, " +
                "category AS Category, description AS Description, updated_at AS UpdatedAt, updated_by AS UpdatedBy " +
                "FROM config");

            var newCache = items.ToDictionary(i => i.ConfigKey, i => i);
            _cache = newCache;
            _lastReload = DateTime.UtcNow;

            _logger.LogInformation("Configuration cache reloaded: {Count} items loaded", _cache.Count);
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error reloading configuration cache");
            throw;
        }
        finally
        {
            _cacheLock.Release();
        }
    }

    /// <summary>
    /// Get all configuration items grouped by category
    /// </summary>
    public async Task<Dictionary<string, List<ConfigItem>>> GetAllByCategoryAsync()
    {
        await _cacheLock.WaitAsync();
        try
        {
            return _cache.Values
                .GroupBy(i => i.Category)
                .ToDictionary(g => g.Key, g => g.ToList());
        }
        finally
        {
            _cacheLock.Release();
        }
    }

    /// <summary>
    /// Get all configuration items
    /// </summary>
    public async Task<List<ConfigItem>> GetAllAsync()
    {
        await _cacheLock.WaitAsync();
        try
        {
            return _cache.Values.ToList();
        }
        finally
        {
            _cacheLock.Release();
        }
    }

    /// <summary>
    /// Update configuration value in database
    /// </summary>
    public async Task UpdateAsync(string key, string value, string? updatedBy = null)
    {
        using var connection = new SqlConnection(_connectionString);

        var rowsAffected = await connection.ExecuteAsync(
            @"UPDATE config
              SET config_value = @Value, updated_at = GETDATE(), updated_by = @UpdatedBy
              WHERE config_key = @Key",
            new { Key = key, Value = value, UpdatedBy = updatedBy });

        if (rowsAffected == 0)
        {
            throw new InvalidOperationException($"Configuration key '{key}' not found");
        }

        _logger.LogInformation("Configuration '{Key}' updated to '{Value}' by {UpdatedBy}",
            key, value, updatedBy ?? "unknown");
    }

    /// <summary>
    /// Update multiple configuration values
    /// </summary>
    public async Task UpdateManyAsync(Dictionary<string, string> updates, string? updatedBy = null)
    {
        using var connection = new SqlConnection(_connectionString);

        foreach (var (key, value) in updates)
        {
            await connection.ExecuteAsync(
                @"UPDATE config
                  SET config_value = @Value, updated_at = GETDATE(), updated_by = @UpdatedBy
                  WHERE config_key = @Key",
                new { Key = key, Value = value, UpdatedBy = updatedBy });
        }

        _logger.LogInformation("Updated {Count} configuration values by {UpdatedBy}",
            updates.Count, updatedBy ?? "unknown");
    }

    /// <summary>
    /// Convert string value to typed value based on value_type
    /// </summary>
    private T ConvertValue<T>(string value, string valueType)
    {
        return valueType.ToLower() switch
        {
            "bool" => (T)(object)bool.Parse(value),
            "int" => (T)(object)int.Parse(value),
            "decimal" => (T)(object)decimal.Parse(value),
            "json" => JsonSerializer.Deserialize<T>(value) ?? throw new InvalidOperationException("Failed to deserialize JSON"),
            _ => (T)(object)value // string
        };
    }

    public DateTime LastReload => _lastReload;
    public int CacheSize => _cache.Count;
}
