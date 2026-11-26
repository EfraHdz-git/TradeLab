using Microsoft.AspNetCore.Mvc;
using Microsoft.Data.SqlClient;
using Dapper;

namespace TradeLab.Controllers;

[ApiController]
[Route("api/[controller]")]
public class LookupsController : ControllerBase
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<LookupsController> _logger;

    public LookupsController(
        IConfiguration configuration,
        ILogger<LookupsController> logger)
    {
        _configuration = configuration;
        _logger = logger;
    }

    /// <summary>
    /// Get all available strategies
    /// </summary>
    [HttpGet("strategies")]
    public async Task<IActionResult> GetStrategies()
    {
        try
        {
            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            var sql = @"
                SELECT
                    strategy_id,
                    strategy_name,
                    description
                FROM strategies
                WHERE is_active = 1
                ORDER BY strategy_id";

            var strategies = await connection.QueryAsync<dynamic>(sql);

            return Ok(new
            {
                success = true,
                strategies = strategies
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving strategies");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Get all backtest runs with summary info
    /// </summary>
    [HttpGet("backtests")]
    public async Task<IActionResult> GetBacktests()
    {
        try
        {
            var connectionString = _configuration.GetConnectionString("TradingDatabase");
            using var connection = new SqlConnection(connectionString);

            var sql = @"
                SELECT
                    backtest_id,
                    strategy_id,
                    epic,
                    resolution,
                    from_date,
                    to_date,
                    total_trades,
                    winning_trades,
                    losing_trades,
                    win_rate,
                    total_profit_loss,
                    sharpe_ratio,
                    started_at
                FROM backtest_runs
                ORDER BY backtest_id DESC";

            var backtests = await connection.QueryAsync<dynamic>(sql);

            return Ok(new
            {
                success = true,
                backtests = backtests
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving backtests");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Get available instruments/epics
    /// </summary>
    [HttpGet("instruments")]
    public IActionResult GetInstruments()
    {
        try
        {
            var instruments = new[]
            {
                new { epic = "NATURALGAS", name = "Natural Gas", type = "COMMODITIES" },
                new { epic = "US100", name = "US Tech 100", type = "INDICES" },
                new { epic = "OIL_CRUDE", name = "Crude Oil", type = "COMMODITIES" },
                new { epic = "GOLD", name = "Gold", type = "COMMODITIES" },
                new { epic = "SILVER", name = "Silver", type = "COMMODITIES" },
                new { epic = "EURUSD", name = "EUR/USD", type = "FOREX" },
                new { epic = "US500", name = "US 500", type = "INDICES" },
                new { epic = "GBPUSD", name = "GBP/USD", type = "FOREX" },
                new { epic = "COPPER", name = "Copper", type = "COMMODITIES" },
                new { epic = "USDJPY", name = "USD/JPY", type = "FOREX" },
                new { epic = "AUDUSD", name = "AUD/USD", type = "FOREX" }
            };

            return Ok(new
            {
                success = true,
                instruments = instruments
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving instruments");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }

    /// <summary>
    /// Get available resolutions/timeframes
    /// </summary>
    [HttpGet("resolutions")]
    public IActionResult GetResolutions()
    {
        try
        {
            var resolutions = new[]
            {
                new { value = "MINUTE", label = "1 Minute" },
                new { value = "MINUTE_5", label = "5 Minutes" },
                new { value = "MINUTE_15", label = "15 Minutes" },
                new { value = "MINUTE_30", label = "30 Minutes" },
                new { value = "HOUR", label = "1 Hour" },
                new { value = "HOUR_4", label = "4 Hours" },
                new { value = "DAY", label = "1 Day" }
            };

            return Ok(new
            {
                success = true,
                resolutions = resolutions
            });
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error retrieving resolutions");
            return StatusCode(500, new
            {
                success = false,
                message = ex.Message
            });
        }
    }
}
