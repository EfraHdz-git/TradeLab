using System.Text;
using System.Text.Json;
using TradeLab.Core.DTOs;
using TradeLab.Core.Models;

namespace TradeLab.Services;

public class CapitalComService
{
    private readonly HttpClient _httpClient;
    private readonly IConfiguration _configuration;
    private readonly ILogger<CapitalComService> _logger;
    private readonly EmailNotificationService? _emailService;
    private string? _cstToken;
    private string? _securityToken;
    private DateTime _lastAuthTime = DateTime.MinValue;
    private readonly TimeSpan _sessionTimeout = TimeSpan.FromMinutes(9); // Refresh before 10 min timeout

    // Store credentials for re-authentication
    private string? _storedApiKey;
    private string? _storedIdentifier;
    private string? _storedPassword;

    public CapitalComService(
        HttpClient httpClient,
        IConfiguration configuration,
        ILogger<CapitalComService> logger,
        EmailNotificationService? emailService = null)
    {
        _httpClient = httpClient;
        _configuration = configuration;
        _logger = logger;
        _emailService = emailService;

        var baseUrl = _configuration["CapitalCom:BaseUrl"] ?? "https://demo-api-capital.backend-capital.com";
        _httpClient.BaseAddress = new Uri(baseUrl);
    }

    public async Task<bool> AuthenticateAsync(string apiKey, string identifier, string password)
    {
        try
        {
            // Store credentials for future re-authentication
            _storedApiKey = apiKey;
            _storedIdentifier = identifier;
            _storedPassword = password;

            // Check if we have valid tokens for this session
            if (!string.IsNullOrEmpty(_cstToken) &&
                !string.IsNullOrEmpty(_securityToken) &&
                DateTime.UtcNow - _lastAuthTime < _sessionTimeout)
            {
                _logger.LogDebug("Using existing valid session tokens");
                return true;
            }

            _logger.LogInformation("Creating new Capital.com session for user");

            var request = new HttpRequestMessage(HttpMethod.Post, "/api/v1/session");
            request.Headers.Add("X-CAP-API-KEY", apiKey);

            var sessionRequest = new CreateSessionRequest
            {
                Identifier = identifier,
                Password = password,
                EncryptedPassword = false
            };

            var json = JsonSerializer.Serialize(sessionRequest);
            request.Content = new StringContent(json, Encoding.UTF8, "application/json");

            var response = await _httpClient.SendAsync(request);

            if (!response.IsSuccessStatusCode)
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogError("Authentication failed: {StatusCode} - {Error}",
                    response.StatusCode, errorContent);

                if (_emailService != null)
                {
                    await _emailService.SendCriticalErrorNotificationAsync(
                        "Capital.com Authentication Failed",
                        $"HTTP {response.StatusCode}: {errorContent}",
                        "CapitalComService",
                        null,
                        $"API Key: {apiKey?.Substring(0, Math.Min(8, apiKey.Length))}..., Identifier: {identifier}");
                }
                return false;
            }

            // Extract tokens from headers
            if (response.Headers.TryGetValues("CST", out var cstValues))
            {
                _cstToken = cstValues.FirstOrDefault();
            }

            if (response.Headers.TryGetValues("X-SECURITY-TOKEN", out var securityValues))
            {
                _securityToken = securityValues.FirstOrDefault();
            }

            if (string.IsNullOrEmpty(_cstToken) || string.IsNullOrEmpty(_securityToken))
            {
                _logger.LogError("Failed to extract authentication tokens from response");

                if (_emailService != null)
                {
                    await _emailService.SendCriticalErrorNotificationAsync(
                        "Failed to Extract Auth Tokens",
                        "Authentication response did not contain CST or X-SECURITY-TOKEN headers",
                        "CapitalComService",
                        null,
                        $"Identifier: {identifier}, Response Status: {response.StatusCode}");
                }
                return false;
            }

            _lastAuthTime = DateTime.UtcNow;
            _logger.LogInformation("Successfully authenticated with Capital.com");

            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error during authentication");
            return false;
        }
    }

    public async Task<CreatePositionResponse> CreatePositionAsync(CreatePositionRequest positionRequest)
    {
        await EnsureAuthenticatedAsync();

        // Translate internal name → broker symbol at the API boundary (2026-05-16 rename).
        positionRequest.Epic = BrokerSymbolMap.ToBroker(positionRequest.Epic);

        var request = new HttpRequestMessage(HttpMethod.Post, "/api/v1/positions");
        AddAuthHeaders(request);

        var json = JsonSerializer.Serialize(positionRequest);
        request.Content = new StringContent(json, Encoding.UTF8, "application/json");

        var response = await _httpClient.SendAsync(request);

        if (!response.IsSuccessStatusCode)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("Failed to create position: {StatusCode} - {Error}",
                response.StatusCode, errorContent);
            throw new HttpRequestException($"Failed to create position: {errorContent}");
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        var result = JsonSerializer.Deserialize<CreatePositionResponse>(responseContent);

        if (result == null)
        {
            throw new InvalidOperationException("Failed to deserialize create position response");
        }

        _logger.LogInformation("Position created with deal reference: {DealReference}", result.DealReference);
        return result;
    }

    public async Task<DealConfirmationResponse> GetDealConfirmationAsync(string dealReference)
    {
        await EnsureAuthenticatedAsync();

        var request = new HttpRequestMessage(HttpMethod.Get, $"/api/v1/confirms/{dealReference}");
        AddAuthHeaders(request);

        var response = await _httpClient.SendAsync(request);

        if (!response.IsSuccessStatusCode)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("Failed to get deal confirmation: {StatusCode} - {Error}",
                response.StatusCode, errorContent);
            throw new HttpRequestException($"Failed to get deal confirmation: {errorContent}");
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        var result = JsonSerializer.Deserialize<DealConfirmationResponse>(responseContent);

        if (result == null)
        {
            throw new InvalidOperationException("Failed to deserialize deal confirmation response");
        }

        // Translate broker symbol → internal name at the API boundary (2026-05-16 rename).
        result.Epic = BrokerSymbolMap.ToInternal(result.Epic);

        return result;
    }

    public async Task<AccountActivityResponse?> GetAccountActivityByDealIdAsync(string dealId)
    {
        await EnsureAuthenticatedAsync();

        // Query activity for the specific deal ID within the last 24 hours (Capital.com max is 1 day)
        var request = new HttpRequestMessage(HttpMethod.Get,
            $"/api/v1/history/activity?dealId={dealId}&lastPeriod=86400&detailed=true");
        AddAuthHeaders(request);

        var response = await _httpClient.SendAsync(request);

        if (!response.IsSuccessStatusCode)
        {
            _logger.LogWarning("Failed to get account activity for deal {DealId}: {StatusCode}",
                dealId, response.StatusCode);
            return null;
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        _logger.LogInformation("Activity API Response for {DealId}: {Response}", dealId, responseContent);

        var result = JsonSerializer.Deserialize<AccountActivityResponse>(responseContent);

        // Translate broker symbol → internal name on every activity record (2026-05-16 rename).
        if (result?.Activities != null)
        {
            foreach (var a in result.Activities) a.Epic = BrokerSymbolMap.ToInternal(a.Epic);
        }

        return result;
    }

    /// <summary>
    /// Get account activity by deal ID with custom date range (for older trades)
    /// </summary>
    public async Task<AccountActivityResponse?> GetAccountActivityByDealIdWithDateRangeAsync(string dealId, DateTime fromDate, DateTime toDate)
    {
        await EnsureAuthenticatedAsync();

        // Format dates as ISO 8601 for Capital.com API
        var fromStr = fromDate.ToString("yyyy-MM-ddTHH:mm:ss");
        var toStr = toDate.ToString("yyyy-MM-ddTHH:mm:ss");

        var request = new HttpRequestMessage(HttpMethod.Get,
            $"/api/v1/history/activity?dealId={dealId}&from={fromStr}&to={toStr}&detailed=true");
        AddAuthHeaders(request);

        var response = await _httpClient.SendAsync(request);

        if (!response.IsSuccessStatusCode)
        {
            _logger.LogWarning("Failed to get account activity for deal {DealId} with date range: {StatusCode}",
                dealId, response.StatusCode);
            return null;
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        _logger.LogDebug("Activity API Response for {DealId} (date range): {Response}", dealId, responseContent);

        var result = JsonSerializer.Deserialize<AccountActivityResponse>(responseContent);

        // Translate broker symbol → internal name on every activity record (2026-05-16 rename).
        if (result?.Activities != null)
        {
            foreach (var a in result.Activities) a.Epic = BrokerSymbolMap.ToInternal(a.Epic);
        }

        return result;
    }

    /// <summary>
    /// Update position with stop DISTANCE (distance from current price)
    /// </summary>
    public async Task<UpdatePositionResponse> UpdatePositionAsync(string dealId, decimal stopDistance, bool trailingStop = true)
    {
        await EnsureAuthenticatedAsync();

        var updateRequest = new
        {
            trailingStop = trailingStop,
            stopDistance = stopDistance
        };

        var request = new HttpRequestMessage(HttpMethod.Put, $"/api/v1/positions/{dealId}");
        AddAuthHeaders(request);

        var json = JsonSerializer.Serialize(updateRequest);
        request.Content = new StringContent(json, Encoding.UTF8, "application/json");

        var response = await _httpClient.SendAsync(request);

        // If session expired (401), re-authenticate and retry once
        if (response.StatusCode == System.Net.HttpStatusCode.Unauthorized)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogWarning("Session expired (401). Re-authenticating... Error: {Error}", errorContent);

            if (string.IsNullOrEmpty(_storedApiKey) || string.IsNullOrEmpty(_storedIdentifier) || string.IsNullOrEmpty(_storedPassword))
            {
                throw new InvalidOperationException("Cannot re-authenticate: credentials not stored. Please call AuthenticateAsync first.");
            }

            var authenticated = await AuthenticateAsync(_storedApiKey, _storedIdentifier, _storedPassword);
            if (!authenticated)
            {
                throw new InvalidOperationException("Re-authentication failed");
            }

            // Retry the request with new tokens
            request = new HttpRequestMessage(HttpMethod.Put, $"/api/v1/positions/{dealId}");
            AddAuthHeaders(request);
            request.Content = new StringContent(json, Encoding.UTF8, "application/json");
            response = await _httpClient.SendAsync(request);
        }

        if (!response.IsSuccessStatusCode)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("Failed to update position: {StatusCode} - {Error}",
                response.StatusCode, errorContent);
            throw new HttpRequestException($"Failed to update position: {errorContent}");
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        var result = JsonSerializer.Deserialize<UpdatePositionResponse>(responseContent);

        if (result == null)
        {
            throw new InvalidOperationException("Failed to deserialize update position response");
        }

        _logger.LogInformation("Position updated with deal reference: {DealReference}", result.DealReference);
        return result;
    }

    /// <summary>
    /// Update position with stop LEVEL (absolute price level)
    /// Use this for manual stop loss management where you specify an exact price
    /// </summary>
    public async Task<UpdatePositionResponse> UpdatePositionWithStopLevelAsync(string dealId, decimal stopLevel)
    {
        await EnsureAuthenticatedAsync();

        var updateRequest = new
        {
            stopLevel = stopLevel
        };

        var request = new HttpRequestMessage(HttpMethod.Put, $"/api/v1/positions/{dealId}");
        AddAuthHeaders(request);

        var json = JsonSerializer.Serialize(updateRequest);
        request.Content = new StringContent(json, Encoding.UTF8, "application/json");

        var response = await _httpClient.SendAsync(request);

        // If session expired (401), re-authenticate and retry once
        if (response.StatusCode == System.Net.HttpStatusCode.Unauthorized)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogWarning("Session expired (401). Re-authenticating... Error: {Error}", errorContent);

            if (string.IsNullOrEmpty(_storedApiKey) || string.IsNullOrEmpty(_storedIdentifier) || string.IsNullOrEmpty(_storedPassword))
            {
                throw new InvalidOperationException("Cannot re-authenticate: credentials not stored. Please call AuthenticateAsync first.");
            }

            var authenticated = await AuthenticateAsync(_storedApiKey, _storedIdentifier, _storedPassword);
            if (!authenticated)
            {
                throw new InvalidOperationException("Re-authentication failed");
            }

            // Retry the request with new tokens
            request = new HttpRequestMessage(HttpMethod.Put, $"/api/v1/positions/{dealId}");
            AddAuthHeaders(request);
            request.Content = new StringContent(json, Encoding.UTF8, "application/json");
            response = await _httpClient.SendAsync(request);
        }

        if (!response.IsSuccessStatusCode)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("Failed to update position with stop level: {StatusCode} - {Error}",
                response.StatusCode, errorContent);
            throw new HttpRequestException($"Failed to update position with stop level: {errorContent}");
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        var result = JsonSerializer.Deserialize<UpdatePositionResponse>(responseContent);

        if (result == null)
        {
            throw new InvalidOperationException("Failed to deserialize update position response");
        }

        _logger.LogInformation("Position updated with stop level {StopLevel}, deal reference: {DealReference}",
            stopLevel, result.DealReference);
        return result;
    }

    public async Task<ClosePositionResponse> ClosePositionAsync(string dealId)
    {
        await EnsureAuthenticatedAsync();

        var request = new HttpRequestMessage(HttpMethod.Delete, $"/api/v1/positions/{dealId}");
        AddAuthHeaders(request);

        var response = await _httpClient.SendAsync(request);

        // If session expired (401), re-authenticate and retry once
        if (response.StatusCode == System.Net.HttpStatusCode.Unauthorized)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogWarning("Session expired (401). Re-authenticating... Error: {Error}", errorContent);

            // Re-authenticate using stored credentials
            if (string.IsNullOrEmpty(_storedApiKey) || string.IsNullOrEmpty(_storedIdentifier) || string.IsNullOrEmpty(_storedPassword))
            {
                throw new InvalidOperationException("Cannot re-authenticate: credentials not stored. Please call AuthenticateAsync first.");
            }

            var authenticated = await AuthenticateAsync(_storedApiKey, _storedIdentifier, _storedPassword);
            if (!authenticated)
            {
                throw new InvalidOperationException("Re-authentication failed");
            }

            // Retry the request with new tokens
            request = new HttpRequestMessage(HttpMethod.Delete, $"/api/v1/positions/{dealId}");
            AddAuthHeaders(request);
            response = await _httpClient.SendAsync(request);
        }

        if (!response.IsSuccessStatusCode)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("Failed to close position: {StatusCode} - {Error}",
                response.StatusCode, errorContent);
            throw new HttpRequestException($"Failed to close position: {errorContent}");
        }

        var responseContent = await response.Content.ReadAsStringAsync();
        var result = JsonSerializer.Deserialize<ClosePositionResponse>(responseContent);

        if (result == null)
        {
            throw new InvalidOperationException("Failed to deserialize close position response");
        }

        _logger.LogInformation("Position closed with deal reference: {DealReference}", result.DealReference);
        return result;
    }

    public async Task<PositionsResponse> GetAllPositionsAsync()
    {
        await EnsureAuthenticatedAsync();

        var request = new HttpRequestMessage(HttpMethod.Get, "/api/v1/positions");
        AddAuthHeaders(request);

        var response = await _httpClient.SendAsync(request);

        // If session expired (401), re-authenticate and retry once
        if (response.StatusCode == System.Net.HttpStatusCode.Unauthorized)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogWarning("Session expired (401). Re-authenticating... Error: {Error}", errorContent);

            // Re-authenticate using stored credentials
            if (string.IsNullOrEmpty(_storedApiKey) || string.IsNullOrEmpty(_storedIdentifier) || string.IsNullOrEmpty(_storedPassword))
            {
                throw new InvalidOperationException("Cannot re-authenticate: credentials not stored. Please call AuthenticateAsync first.");
            }

            var authenticated = await AuthenticateAsync(_storedApiKey, _storedIdentifier, _storedPassword);
            if (!authenticated)
            {
                throw new InvalidOperationException("Re-authentication failed");
            }

            // Retry the request with new tokens
            request = new HttpRequestMessage(HttpMethod.Get, "/api/v1/positions");
            AddAuthHeaders(request);
            response = await _httpClient.SendAsync(request);
        }

        if (!response.IsSuccessStatusCode)
        {
            var errorContent = await response.Content.ReadAsStringAsync();
            _logger.LogError("Failed to get positions: {StatusCode} - {Error}",
                response.StatusCode, errorContent);
            throw new HttpRequestException($"Failed to get positions: {errorContent}");
        }

        var responseContent = await response.Content.ReadAsStringAsync();

        var result = JsonSerializer.Deserialize<PositionsResponse>(responseContent);

        if (result == null)
        {
            throw new InvalidOperationException("Failed to deserialize positions response");
        }

        // Translate broker symbol → internal name on every position's Market.Epic (2026-05-16 rename).
        foreach (var p in result.Positions)
        {
            if (p.Market != null) p.Market.Epic = BrokerSymbolMap.ToInternal(p.Market.Epic);
        }

        // Log concise single-line summary
        if (result.Positions.Count > 0)
        {
            var totalPL = result.Positions.Sum(p => p.PositionDetails.Upl ?? 0m);
            var positionSummary = result.Positions.Count == 1
                ? $"{result.Positions[0].PositionDetails.Direction} {result.Positions[0].PositionDetails.Size} @ {result.Positions[0].PositionDetails.Level:F4} (P/L: ${result.Positions[0].PositionDetails.Upl:F2})"
                : $"{result.Positions.Count} positions, Total P/L: ${totalPL:F2}";

            _logger.LogDebug("[CAPITAL.COM] {Summary}", positionSummary);
        }
        else
        {
            _logger.LogDebug("[CAPITAL.COM] No open positions");
        }

        return result;
    }

    public async Task<Position?> FindPositionByTradeIdAsync(string tradeId)
    {
        var positions = await GetAllPositionsAsync();

        // Try to match by deal reference which might contain the trade ID
        return positions.Positions.FirstOrDefault(p =>
            p.DealReference.Contains(tradeId, StringComparison.OrdinalIgnoreCase) ||
            p.DealId.Contains(tradeId, StringComparison.OrdinalIgnoreCase));
    }

    public async Task<Position?> GetPositionByDealIdAsync(string dealId)
    {
        await EnsureAuthenticatedAsync();

        var request = new HttpRequestMessage(HttpMethod.Get, $"/api/v1/positions/{dealId}");
        AddAuthHeaders(request);

        var response = await _httpClient.SendAsync(request);

        // Session expiry handling with retry
        if (response.StatusCode == System.Net.HttpStatusCode.Unauthorized)
        {
            _logger.LogWarning("Session expired during GetPositionByDealIdAsync, re-authenticating...");
            _cstToken = string.Empty;
            _securityToken = string.Empty;

            await EnsureAuthenticatedAsync();

            request = new HttpRequestMessage(HttpMethod.Get, $"/api/v1/positions/{dealId}");
            AddAuthHeaders(request);

            response = await _httpClient.SendAsync(request);
        }

        if (response.StatusCode == System.Net.HttpStatusCode.NotFound)
        {
            _logger.LogDebug("[CAPITAL.COM] Position with dealId {DealId} not found (404)", dealId);
            return null;
        }

        response.EnsureSuccessStatusCode();

        var responseContent = await response.Content.ReadAsStringAsync();
        var result = JsonSerializer.Deserialize<Position>(responseContent, new JsonSerializerOptions
        {
            PropertyNameCaseInsensitive = true
        });

        if (result != null)
        {
            // Translate broker symbol → internal name (2026-05-16 rename).
            if (result.Market != null) result.Market.Epic = BrokerSymbolMap.ToInternal(result.Market.Epic);

            _logger.LogDebug("[CAPITAL.COM] Found position via single-position endpoint: DealId={DealId}, Size={Size}, Direction={Direction}, UPL={Upl}",
                result.DealId, result.Size, result.Direction, result.Upl);
        }

        return result;
    }

    private async Task EnsureAuthenticatedAsync()
    {
        // Check if we have tokens and they're not expired
        var isExpired = DateTime.UtcNow - _lastAuthTime >= _sessionTimeout;

        if (string.IsNullOrEmpty(_cstToken) || string.IsNullOrEmpty(_securityToken) || isExpired)
        {
            // If we have stored credentials, re-authenticate automatically
            if (!string.IsNullOrEmpty(_storedApiKey) &&
                !string.IsNullOrEmpty(_storedIdentifier) &&
                !string.IsNullOrEmpty(_storedPassword))
            {
                _logger.LogInformation("Session expired or missing, re-authenticating automatically...");
                var success = await AuthenticateAsync(_storedApiKey, _storedIdentifier, _storedPassword);

                if (!success)
                {
                    if (_emailService != null)
                    {
                        await _emailService.SendCriticalErrorNotificationAsync(
                            "Auto-Authentication Failed",
                            "Session expired and automatic re-authentication failed. Trading operations will be blocked.",
                            "CapitalComService",
                            null,
                            $"Identifier: {_storedIdentifier}, Last Auth Time: {_lastAuthTime}");
                    }
                    throw new InvalidOperationException("Auto-authentication failed. Session expired and could not refresh.");
                }
            }
            else
            {
                throw new InvalidOperationException("Not authenticated. Call AuthenticateAsync first with user credentials.");
            }
        }
    }

    private void AddAuthHeaders(HttpRequestMessage request)
    {
        request.Headers.Add("CST", _cstToken);
        request.Headers.Add("X-SECURITY-TOKEN", _securityToken);
    }

    // Public properties for accessing tokens (for backtesting and real-time trading)
    public string? CstToken => _cstToken;
    public string? SecurityToken => _securityToken;

    // Public methods to get auth tokens for WebSocket
    public string? GetAuthToken() => _cstToken;
    public string? GetSecurityToken() => _securityToken;

    /// <summary>
    /// Switch to a different Capital.com account using PUT /api/v1/session
    /// This changes which account is active for subsequent trading operations
    /// </summary>
    private string? _currentAccountId;

    public async Task<bool> SwitchAccountAsync(string accountId)
    {
        try
        {
            if (_currentAccountId == accountId)
                return true;

            await EnsureAuthenticatedAsync();

            _logger.LogDebug("Switching to Capital.com account: {AccountId}", accountId);

            var request = new HttpRequestMessage(HttpMethod.Put, "/api/v1/session");
            AddAuthHeaders(request);

            var switchRequest = new { accountId = accountId };
            var json = JsonSerializer.Serialize(switchRequest);
            request.Content = new StringContent(json, Encoding.UTF8, "application/json");

            var response = await _httpClient.SendAsync(request);

            if (!response.IsSuccessStatusCode)
            {
                var errorContent = await response.Content.ReadAsStringAsync();

                // If error is "not-different.accountId", we're already on that account - treat as success
                if (errorContent.Contains("error.not-different.accountId"))
                {
                    _currentAccountId = accountId;
                    return true;
                }

                _logger.LogError("Failed to switch account: {StatusCode} - {Error}",
                    response.StatusCode, errorContent);
                return false;
            }

            // Update security token from response headers (it changes with account switch)
            if (response.Headers.TryGetValues("X-SECURITY-TOKEN", out var securityValues))
            {
                _securityToken = securityValues.FirstOrDefault();
            }

            _currentAccountId = accountId;
            _logger.LogInformation("Successfully switched to account: {AccountId}", accountId);
            return true;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error switching to account {AccountId}", accountId);
            return false;
        }
    }

    /// <summary>
    /// Get all accounts for the authenticated user
    /// Returns list of accounts with their IDs and names
    /// </summary>
    public async Task<List<AccountInfo>> GetAccountsAsync()
    {
        try
        {
            await EnsureAuthenticatedAsync();

            var request = new HttpRequestMessage(HttpMethod.Get, "/api/v1/accounts");
            AddAuthHeaders(request);

            var response = await _httpClient.SendAsync(request);

            if (!response.IsSuccessStatusCode)
            {
                var errorContent = await response.Content.ReadAsStringAsync();
                _logger.LogError("Failed to get accounts: {StatusCode} - {Error}",
                    response.StatusCode, errorContent);
                return new List<AccountInfo>();
            }

            var responseContent = await response.Content.ReadAsStringAsync();
            var result = JsonSerializer.Deserialize<AccountsResponse>(responseContent);

            if (result?.Accounts == null)
            {
                return new List<AccountInfo>();
            }

            _logger.LogInformation("Found {Count} Capital.com accounts", result.Accounts.Count);
            foreach (var account in result.Accounts)
            {
                _logger.LogDebug("  - {AccountId}: {AccountName} ({AccountType})",
                    account.AccountId, account.AccountName, account.AccountType);
            }

            return result.Accounts;
        }
        catch (Exception ex)
        {
            _logger.LogError(ex, "Error getting accounts");
            return new List<AccountInfo>();
        }
    }

    // Overload for CreatePositionAsync with individual parameters
    public async Task<CreatePositionResponse> CreatePositionAsync(
        string epic,
        string direction,
        decimal size,
        decimal? profitLevel = null,
        decimal? stopLevel = null)
    {
        var request = new CreatePositionRequest
        {
            Epic = epic,
            Direction = direction,
            Size = size,
            ProfitLevel = profitLevel,
            StopLevel = stopLevel
        };

        return await CreatePositionAsync(request);
    }

    // Helper to authenticate for a specific user and return tokens
    public async Task<(string cst, string securityToken)?> AuthenticateAndGetTokensAsync(int userId)
    {
        // Get user credentials from database
        using var connection = new Microsoft.Data.SqlClient.SqlConnection(
            _configuration.GetConnectionString("TradingDatabase"));

        var user = await Dapper.SqlMapper.QuerySingleOrDefaultAsync<dynamic>(connection,
            "SELECT capital_api_key, email, capital_api_password FROM users WHERE user_id = @UserId",
            new { UserId = userId });

        if (user == null)
        {
            _logger.LogError("User {UserId} not found", userId);
            return null;
        }

        if (string.IsNullOrEmpty(user.capital_api_key) ||
            string.IsNullOrEmpty(user.email) ||
            string.IsNullOrEmpty(user.capital_api_password))
        {
            _logger.LogError("User {UserId} does not have Capital.com credentials configured", userId);
            return null;
        }

        var authenticated = await AuthenticateAsync(
            user.capital_api_key,
            user.email,
            user.capital_api_password);

        if (!authenticated || string.IsNullOrEmpty(_cstToken) || string.IsNullOrEmpty(_securityToken))
        {
            return null;
        }

        return (_cstToken, _securityToken);
    }
}
