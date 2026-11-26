using System.Text.Json;

namespace TradeLab.Services;

public class CurrencyConversionService
{
    private readonly HttpClient _httpClient;
    private readonly ConfigurationService _configService;
    private readonly ILogger<CurrencyConversionService> _logger;

    // Cache for exchange rates (1 hour expiration)
    private decimal? _cachedUsdMxnRate;
    private decimal? _cachedUsdJpyRate;
    private DateTime _cacheExpiration = DateTime.MinValue;
    private readonly TimeSpan _cacheLifetime = TimeSpan.FromHours(1);

    public CurrencyConversionService(
        HttpClient httpClient,
        ConfigurationService configService,
        ILogger<CurrencyConversionService> logger)
    {
        _httpClient = httpClient;
        _configService = configService;
        _logger = logger;
    }

    public async Task<decimal> GetUsdToMxnRateAsync()
    {
        // Check cache first
        if (_cachedUsdMxnRate.HasValue && DateTime.UtcNow < _cacheExpiration)
        {
            _logger.LogDebug("Using cached USDMXN rate: {Rate}", _cachedUsdMxnRate.Value);
            return _cachedUsdMxnRate.Value;
        }

        // Try external API
        try
        {
            var response = await _httpClient.GetAsync("https://api.exchangerate-api.com/v4/latest/USD");

            if (response.IsSuccessStatusCode)
            {
                var content = await response.Content.ReadAsStringAsync();
                var json = JsonDocument.Parse(content);

                if (json.RootElement.TryGetProperty("rates", out var rates) &&
                    rates.TryGetProperty("MXN", out var mxnRate))
                {
                    var rate = mxnRate.GetDecimal();

                    // Cache the rates
                    _cachedUsdMxnRate = rate;
                    _cacheExpiration = DateTime.UtcNow.Add(_cacheLifetime);

                    // Also cache USDJPY if available
                    if (rates.TryGetProperty("JPY", out var jpyRate))
                    {
                        _cachedUsdJpyRate = jpyRate.GetDecimal();
                        _logger.LogInformation("Fetched rates from API: USDMXN={MxnRate}, USDJPY={JpyRate} (cached for 1 hour)",
                            rate, _cachedUsdJpyRate.Value);
                    }
                    else
                    {
                        _logger.LogInformation("Fetched USDMXN rate from API: {Rate} (cached for 1 hour)", rate);
                    }

                    return rate;
                }
            }
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to fetch USDMXN rate from external API, using fallback");
        }

        // Fallback to dynamic configuration
        var fallbackRate = _configService.Get("CurrencyConversion.USDMXN", 18.40m);
        _logger.LogWarning("Using fallback USDMXN rate from configuration: {Rate}", fallbackRate);

        // Don't cache fallback rate to allow retry on next call
        return fallbackRate;
    }

    public async Task<decimal> ConvertUsdToMxnAsync(decimal usdAmount)
    {
        var rate = await GetUsdToMxnRateAsync();
        return usdAmount * rate;
    }

    /// <summary>
    /// Converts a profit amount from the given currency to MXN.
    /// Capital.com returns profit in the quote currency of the instrument
    /// (e.g., JPY for USDJPY, USD for most others, MXN for MXN-denominated accounts).
    /// </summary>
    public async Task<decimal> ConvertProfitToMxnAsync(decimal rawProfit, string? profitCurrency, long tradeId, ILogger logger)
    {
        var currency = profitCurrency?.ToUpperInvariant();

        if (currency == "MXN" || currency == null)
        {
            logger.LogDebug("Trade {TradeId} P/L: {PL} MXN (currency: {Currency})",
                tradeId, rawProfit, currency ?? "null");
            return rawProfit;
        }

        if (currency == "USD")
        {
            var result = await ConvertUsdToMxnAsync(rawProfit);
            logger.LogDebug("Trade {TradeId} P/L: ${PLUsd} USD = ${PLMxn} MXN",
                tradeId, rawProfit, result);
            return result;
        }

        if (currency == "JPY")
        {
            // GetUsdToMxnRateAsync also caches USDJPY from the same API call
            var usdMxnRate = await GetUsdToMxnRateAsync();
            var usdJpyRate = _cachedUsdJpyRate ?? _configService.Get("CurrencyConversion.USDJPY", 150m);
            // JPY→MXN = amount / USDJPY * USDMXN
            var result = rawProfit / usdJpyRate * usdMxnRate;
            logger.LogInformation("Trade {TradeId} P/L: ¥{PLJpy} JPY = ${PLMxn:F2} MXN (USDJPY={UsdJpy}, USDMXN={UsdMxn})",
                tradeId, rawProfit, result, usdJpyRate, usdMxnRate);
            return result;
        }

        // Unknown currency — log warning and attempt USD conversion as fallback
        logger.LogWarning("Trade {TradeId}: unknown profitCurrency '{Currency}', attempting USD conversion for profit {Profit}",
            tradeId, currency, rawProfit);
        return await ConvertUsdToMxnAsync(rawProfit);
    }
}
