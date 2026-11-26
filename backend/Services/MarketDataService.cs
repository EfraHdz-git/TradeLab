using System.Data;
using Dapper;
using Microsoft.Data.SqlClient;
using TradeLab.Core.Models;
using TradeLab.Core.DTOs;

namespace TradeLab.Services;

public interface IMarketDataService
{
    Task<List<HistoricalCandle>> GetHistoricalCandlesAsync(string epic, string resolution, DateTime from, DateTime to);
    Task FetchAndStoreHistoricalDataAsync(string epic, string resolution, DateTime from, DateTime to, string cst, string securityToken);
}

public class MarketDataService : IMarketDataService
{
    private readonly IConfiguration _configuration;
    private readonly ILogger<MarketDataService> _logger;
    private readonly string _connectionString;
    private readonly string _capitalBaseUrl;

    public MarketDataService(IConfiguration configuration, ILogger<MarketDataService> logger)
    {
        _configuration = configuration;
        _logger = logger;
        _connectionString = _configuration.GetConnectionString("TradingDatabase")
            ?? throw new InvalidOperationException("Connection string 'TradingDatabase' not found");
        _capitalBaseUrl = _configuration["CapitalCom:BaseUrl"]
            ?? "https://api-capital.backend-capital.com";
    }

    public async Task<List<HistoricalCandle>> GetHistoricalCandlesAsync(
        string epic, string resolution, DateTime from, DateTime to)
    {
        using var connection = new SqlConnection(_connectionString);

        var sql = @"
            SELECT
                candle_id as CandleId,
                epic as Epic,
                resolution as Resolution,
                timestamp as Timestamp,
                open_price as OpenPrice,
                high_price as HighPrice,
                low_price as LowPrice,
                close_price as ClosePrice,
                volume as Volume,
                created_at as CreatedAt
            FROM historical_candles
            WHERE epic = @Epic
                AND resolution = @Resolution
                AND timestamp >= @From
                AND timestamp <= @To
            ORDER BY timestamp ASC";

        var candles = await connection.QueryAsync<HistoricalCandle>(sql, new
        {
            Epic = epic,
            Resolution = resolution,
            From = from,
            To = to
        });

        return candles.ToList();
    }

    public async Task FetchAndStoreHistoricalDataAsync(
        string epic, string resolution, DateTime from, DateTime to,
        string cst, string securityToken)
    {
        // `epic` arrives as the INTERNAL name (e.g. OIL_CRUDE). We translate to the
        // broker symbol (e.g. USOIL) only for the Capital.com URL; storage below
        // keeps using the internal name so historical_candles rows stay continuous
        // across the 2026-05-16 broker rename.
        var brokerEpic = BrokerSymbolMap.ToBroker(epic);

        _logger.LogInformation("Fetching historical data for {Epic} {Resolution} from {From} to {To}",
            epic, resolution, from, to);

        var client = new HttpClient();
        client.BaseAddress = new Uri(_capitalBaseUrl);
        client.DefaultRequestHeaders.Add("CST", cst);
        client.DefaultRequestHeaders.Add("X-SECURITY-TOKEN", securityToken);

        // Capital.com API limits: max 1000 candles per request
        // We might need to batch if date range is large
        var currentFrom = from;
        var totalSaved = 0;

        while (currentFrom < to)
        {
            var currentTo = currentFrom.AddDays(30); // Fetch in 30-day chunks
            if (currentTo > to) currentTo = to;

            var url = $"/api/v1/prices/{brokerEpic}?" +
                     $"resolution={resolution}" +
                     $"&from={currentFrom:yyyy-MM-ddTHH:mm:ss}" +
                     $"&to={currentTo:yyyy-MM-ddTHH:mm:ss}" +
                     $"&max=1000";

            try
            {
                var response = await client.GetAsync(url);
                response.EnsureSuccessStatusCode();

                var data = await response.Content.ReadFromJsonAsync<HistoricalPricesResponse>();

                if (data?.Prices != null && data.Prices.Count > 0)
                {
                    var saved = await StoreCandlesAsync(epic, resolution, data.Prices);
                    totalSaved += saved;
                    _logger.LogInformation("Saved {Count} candles for {Epic} from {From} to {To}",
                        saved, epic, currentFrom, currentTo);
                }
                else
                {
                    _logger.LogWarning("No candles returned for {Epic} from {From} to {To}",
                        epic, currentFrom, currentTo);
                }
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error fetching historical data for {Epic} from {From} to {To}",
                    epic, currentFrom, currentTo);
                throw;
            }

            currentFrom = currentTo;

            // Rate limiting - wait 100ms between requests
            await Task.Delay(100);
        }

        _logger.LogInformation("Total {Count} candles saved for {Epic}", totalSaved, epic);
    }

    private async Task<int> StoreCandlesAsync(string epic, string resolution, List<PricePoint> prices)
    {
        using var connection = new SqlConnection(_connectionString);
        await connection.OpenAsync();

        var saved = 0;

        foreach (var price in prices)
        {
            // Parse timestamp
            if (!DateTime.TryParse(price.SnapshotTimeUTC, out DateTime timestamp))
            {
                _logger.LogWarning("Failed to parse timestamp: {Timestamp}", price.SnapshotTimeUTC);
                continue;
            }

            // Use mid price (average of bid/ask) for OHLC values
            var openPrice = price.OpenPrice != null ? (price.OpenPrice.Bid + price.OpenPrice.Ask) / 2 : 0;
            var highPrice = price.HighPrice != null ? (price.HighPrice.Bid + price.HighPrice.Ask) / 2 : 0;
            var lowPrice = price.LowPrice != null ? (price.LowPrice.Bid + price.LowPrice.Ask) / 2 : 0;
            var closePrice = price.ClosePrice != null ? (price.ClosePrice.Bid + price.ClosePrice.Ask) / 2 : 0;

            // Upsert: fetches run mid-bar, so the newest bar is still forming when first
            // saved. Updating on match lets the next fetch overwrite it with the final OHLC
            // (insert-only left every live bar truncated to its first 2-17 minutes).
            var sql = @"
                MERGE INTO historical_candles AS target
                USING (SELECT @Epic AS epic, @Resolution AS resolution, @Timestamp AS timestamp) AS source
                ON target.epic = source.epic
                    AND target.resolution = source.resolution
                    AND target.timestamp = source.timestamp
                WHEN MATCHED AND (target.open_price <> @OpenPrice OR target.high_price <> @HighPrice
                    OR target.low_price <> @LowPrice OR target.close_price <> @ClosePrice
                    OR ISNULL(target.volume, -1) <> ISNULL(@Volume, -1)) THEN
                    UPDATE SET open_price = @OpenPrice, high_price = @HighPrice, low_price = @LowPrice,
                        close_price = @ClosePrice, volume = @Volume
                WHEN NOT MATCHED THEN
                    INSERT (epic, resolution, timestamp, open_price, high_price, low_price, close_price, volume, created_at)
                    VALUES (@Epic, @Resolution, @Timestamp, @OpenPrice, @HighPrice, @LowPrice, @ClosePrice, @Volume, GETUTCDATE());";

            var rowsAffected = await connection.ExecuteAsync(sql, new
            {
                Epic = epic,
                Resolution = resolution,
                Timestamp = timestamp,
                OpenPrice = openPrice,
                HighPrice = highPrice,
                LowPrice = lowPrice,
                ClosePrice = closePrice,
                Volume = price.LastTradedVolume
            });

            saved += rowsAffected;
        }

        return saved;
    }
}
