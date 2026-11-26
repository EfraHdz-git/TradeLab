namespace TradeLab.Services;

/// <summary>
/// Shared service for market hours validation
/// Natural Gas trading hours on Capital.com
/// </summary>
public class MarketHoursService
{
    private readonly ILogger<MarketHoursService> _logger;
    private readonly IConfiguration _configuration;
    private readonly HashSet<DateTime> _holidays;
    private readonly int _fridayCloseUtcHour;
    private readonly int _sundayOpenUtcHour;
    private readonly int _dailyMaintenanceStartUtcHour;
    private readonly int _dailyMaintenanceEndUtcHour;

    public MarketHoursService(ILogger<MarketHoursService> logger, IConfiguration configuration)
    {
        _logger = logger;
        _configuration = configuration;
        _holidays = LoadHolidays();

        // Read market hours from config and convert to UTC
        var timezone = _configuration["MarketHours:Timezone"] ?? "Central Standard Time (Mexico)";
        var fridayCloseLocal = int.TryParse(_configuration["MarketHours:FridayCloseHour"], out var fc) ? fc : 13;
        var sundayOpenLocal = int.TryParse(_configuration["MarketHours:SundayOpenHour"], out var so) ? so : 16;
        var dailyMaintenanceLocal = int.TryParse(_configuration["MarketHours:DailyMaintenanceHour"], out var dm) ? dm : 15;

        var tz = TimeZoneInfo.FindSystemTimeZoneById(timezone);
        var utcOffset = tz.BaseUtcOffset;
        _fridayCloseUtcHour = (fridayCloseLocal - (int)utcOffset.TotalHours + 24) % 24;
        _sundayOpenUtcHour = (sundayOpenLocal - (int)utcOffset.TotalHours + 24) % 24;
        _dailyMaintenanceStartUtcHour = (dailyMaintenanceLocal - (int)utcOffset.TotalHours + 24) % 24;
        _dailyMaintenanceEndUtcHour = _sundayOpenUtcHour;

        _logger.LogInformation(
            "Market hours configured: FridayClose={FridayClose}:00 local ({FridayCloseUtc}:00 UTC), " +
            "SundayOpen={SundayOpen}:00 local ({SundayOpenUtc}:00 UTC), " +
            "DailyMaintenance={MaintStart}:00-{MaintEnd}:00 UTC, Timezone={TZ}",
            fridayCloseLocal, _fridayCloseUtcHour, sundayOpenLocal, _sundayOpenUtcHour,
            _dailyMaintenanceStartUtcHour, _dailyMaintenanceEndUtcHour, timezone);
    }

    /// <summary>
    /// Load holidays from configuration
    /// </summary>
    private HashSet<DateTime> LoadHolidays()
    {
        var holidays = new HashSet<DateTime>();
        var holidayStrings = _configuration.GetSection("MarketHours:Holidays").Get<string[]>();

        if (holidayStrings != null)
        {
            foreach (var dateStr in holidayStrings)
            {
                if (DateTime.TryParse(dateStr, out var date))
                {
                    holidays.Add(date.Date);
                }
                else
                {
                    _logger.LogWarning("Invalid holiday date format: {Date}", dateStr);
                }
            }
            _logger.LogInformation("Loaded {Count} market holidays from configuration", holidays.Count);
        }

        return holidays;
    }

    /// <summary>
    /// Check if the given date is a market holiday
    /// </summary>
    public bool IsHoliday(DateTime date)
    {
        return _holidays.Contains(date.Date);
    }

    /// <summary>
    /// Check if market is currently open (hours read from MarketHours config)
    /// </summary>
    public bool IsMarketOpen()
    {
        try
        {
            var utcNow = DateTime.UtcNow;
            var utcHour = utcNow.Hour;
            var dayOfWeek = utcNow.DayOfWeek;

            // Check for market holidays first
            if (IsHoliday(utcNow))
            {
                _logger.LogDebug("Market CLOSED - Holiday ({Date:yyyy-MM-dd})", utcNow.Date);
                return false;
            }

            // Saturday: Always closed
            if (dayOfWeek == DayOfWeek.Saturday)
            {
                _logger.LogDebug("Market CLOSED - Saturday");
                return false;
            }

            // Sunday: Opens at configured hour UTC
            if (dayOfWeek == DayOfWeek.Sunday)
            {
                var isOpen = utcHour >= _sundayOpenUtcHour;
                _logger.LogDebug("Market {Status} - Sunday {Hour}:00 UTC (opens {OpenHour}:00)",
                    isOpen ? "OPEN" : "CLOSED", utcHour, _sundayOpenUtcHour);
                return isOpen;
            }

            // Friday: Closes at configured hour UTC
            if (dayOfWeek == DayOfWeek.Friday)
            {
                var isOpen = utcHour < _fridayCloseUtcHour;
                _logger.LogDebug("Market {Status} - Friday {Hour}:00 UTC (closes {CloseHour}:00)",
                    isOpen ? "OPEN" : "CLOSED", utcHour, _fridayCloseUtcHour);
                return isOpen;
            }

            // Monday-Thursday: Daily maintenance window
            if (utcHour >= _dailyMaintenanceStartUtcHour && utcHour < _dailyMaintenanceEndUtcHour)
            {
                _logger.LogDebug("Market CLOSED - Maintenance hour ({Start}:00-{End}:00 UTC)",
                    _dailyMaintenanceStartUtcHour, _dailyMaintenanceEndUtcHour);
                return false;
            }

            _logger.LogDebug("Market OPEN - Weekday {Day} {Hour}:00 UTC", dayOfWeek, utcHour);
            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking market hours. Assuming CLOSED for safety.");
            return false;
        }
    }

    /// <summary>
    /// Check if we are within the specified time before market close
    /// Used to prevent new entries close to market close
    /// </summary>
    public bool IsWithinPreCloseWindow(TimeSpan timeBeforeClose)
    {
        try
        {
            var utcNow = DateTime.UtcNow;
            var dayOfWeek = utcNow.DayOfWeek;

            // Saturday: Market closed, no pre-close window
            if (dayOfWeek == DayOfWeek.Saturday)
            {
                return false;
            }

            // Sunday: Market opens at 23:00, no close until Monday
            if (dayOfWeek == DayOfWeek.Sunday)
            {
                return false;
            }

            // Friday: Closes at configured hour UTC
            if (dayOfWeek == DayOfWeek.Friday)
            {
                var closingTime = new DateTime(utcNow.Year, utcNow.Month, utcNow.Day, _fridayCloseUtcHour, 0, 0, DateTimeKind.Utc);
                var timeUntilClose = closingTime - utcNow;

                if (timeUntilClose > TimeSpan.Zero && timeUntilClose <= timeBeforeClose)
                {
                    _logger.LogDebug("Within pre-close window: {TimeLeft} until Friday {CloseHour}:00 close",
                        timeUntilClose, _fridayCloseUtcHour);
                    return true;
                }

                return false;
            }

            // Monday-Thursday: Daily maintenance at configured hour UTC
            var maintenanceTime = new DateTime(utcNow.Year, utcNow.Month, utcNow.Day, _dailyMaintenanceStartUtcHour, 0, 0, DateTimeKind.Utc);
            var timeUntilMaintenance = maintenanceTime - utcNow;

            if (timeUntilMaintenance > TimeSpan.Zero && timeUntilMaintenance <= timeBeforeClose)
            {
                _logger.LogDebug("Within pre-close window: {TimeLeft} until {MaintHour}:00 maintenance",
                    timeUntilMaintenance, _dailyMaintenanceStartUtcHour);
                return true;
            }

            return false;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error checking pre-close window. Assuming within window for safety.");
            return true; // Block entries if there's an error
        }
    }
}
