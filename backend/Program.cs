using System.Text;
using Microsoft.AspNetCore.Authentication.JwtBearer;
using Microsoft.IdentityModel.Tokens;
using TradeLab.Services;
using TradeLab.Strategies;
using TradeLab.Core.Models;

var builder = WebApplication.CreateBuilder(args);

// Load tradingsettings.json configuration
builder.Configuration.AddJsonFile("tradingsettings.json", optional: true, reloadOnChange: true);

// Register ConsoleLogHub first
var consoleLogHub = new ConsoleLogHub();
builder.Services.AddSingleton(consoleLogHub);

// Add custom logging provider to intercept console logs
builder.Logging.ClearProviders();
builder.Logging.AddConsole();
builder.Logging.AddDebug();
builder.Logging.Services.AddSingleton<ILoggerProvider>(sp => new ConsoleLogInterceptor(consoleLogHub));

// Add services to the container
builder.Services.AddEndpointsApiExplorer();
builder.Services.AddSwaggerGen();

// Configure CORS - Allow all origins
builder.Services.AddCors(options =>
{
    options.AddDefaultPolicy(policy =>
    {
        policy.AllowAnyOrigin()
              .AllowAnyMethod()
              .AllowAnyHeader();
    });
});

// Configure JWT Authentication
var jwtSecret = builder.Configuration["Jwt:Secret"]!;
var jwtKey = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(jwtSecret));

builder.Services.AddAuthentication(JwtBearerDefaults.AuthenticationScheme)
    .AddJwtBearer(options =>
    {
        options.TokenValidationParameters = new TokenValidationParameters
        {
            ValidateIssuer = true,
            ValidateAudience = true,
            ValidateLifetime = true,
            ValidateIssuerSigningKey = true,
            ValidIssuer = builder.Configuration["Jwt:Issuer"] ?? "TradeLab",
            ValidAudience = builder.Configuration["Jwt:Audience"] ?? "TradeLab",
            IssuerSigningKey = jwtKey
        };
    });

// Configure HttpClient for Capital.com API
builder.Services.AddHttpClient<CapitalComService>();

// Signal Analyst service (claude-sdk-agent on :5030) — reviews each pre-placement signal.
// Fails open if unreachable; base URL/timeout configurable via AnalystService section.
builder.Services.AddHttpClient<TradeLab.Core.Interfaces.IAnalystReviewer, TradeLab.Services.AnalystReviewer>();

// Register services
// Backtesting services
builder.Services.AddScoped<IMarketDataService, MarketDataService>();
builder.Services.AddScoped<IIndicatorService, IndicatorService>();
builder.Services.AddScoped<IBacktestEngine, BacktestEngine>();
builder.Services.AddScoped<ISnapshotDataCollector, SnapshotDataCollector>();

// Capital.com service - Singleton to reuse session tokens across requests (9-minute cache)
builder.Services.AddSingleton<CapitalComService>();

// Currency conversion service - Singleton with 1-hour rate caching
builder.Services.AddSingleton<CurrencyConversionService>();

// Configuration service - Singleton with cached config from database
builder.Services.AddSingleton<ConfigurationService>();

// Strategy services
builder.Services.AddScoped<NaturalGasTunnelStrategy>();
builder.Services.AddScoped<NaturalGasTunnelDataCollectorStrategy>();

// Email notification service (Singleton - shared across services)
builder.Services.AddSingleton<EmailNotificationService>();

// SMS notification service (Singleton - shared across services)
builder.Services.AddSingleton<SmsNotificationService>();

// ML prediction service (Singleton - shared across services)
builder.Services.AddSingleton<MLPredictionService>();

// Market hours service (Singleton - shared validation logic)
builder.Services.AddSingleton<MarketHoursService>();

// Fund service (Scoped - NAV calculations, deposits, withdrawals)
builder.Services.AddScoped<FundService>();

// Manual trading service (Scoped - for manual trade signals via API)
builder.Services.AddScoped<ManualTradingService>();

// Candle broadcast service (Singleton - shared across all SSE connections)
builder.Services.AddSingleton<CandleBroadcastService>();

// Trade event hub (Singleton - shared across all SSE connections for trade events)
builder.Services.AddSingleton<TradeEventHub>();

// Trading analysis hub (Singleton - shared across all SSE connections for live analysis events)
builder.Services.AddSingleton<TradingAnalysisHub>();

// Position monitor hub (Singleton - shared across all SSE connections for live monitor data)
builder.Services.AddSingleton<PositionMonitorHub>();

// Register background services
builder.Services.AddHostedService<TradingDecisionService>();  // Hourly: H1 MFE Entry decisions
builder.Services.AddHostedService<PositionMonitorService>();  // 30-second: Orphan detection, Dynamic stops, Hourly reversal
builder.Services.AddHostedService<TradeSnapshotService>();  // 30-second: Record P/L snapshots
builder.Services.AddHostedService<SnapshotCleanupService>();  // 1-minute: Clear snapshots on market open (new day)
// DailyStatusService removed — no longer sending daily 6 AM status email
builder.Services.AddSingleton<MarketCloseService>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<MarketCloseService>());  // 4 PM Central trading summary email
builder.Services.AddHostedService<PnlRecoveryService>();  // 5-minute: Retry P/L recovery for unknown closures

// Configure JSON options
builder.Services.AddControllers()
    .AddJsonOptions(options =>
    {
        options.JsonSerializerOptions.PropertyNamingPolicy = System.Text.Json.JsonNamingPolicy.CamelCase;
    });

var app = builder.Build();

var logger = app.Services.GetRequiredService<ILogger<Program>>();

// Configure the HTTP request pipeline
// Enable Swagger in all environments for manual trading testing
app.UseSwagger(c =>
{
    c.PreSerializeFilters.Add((swagger, httpReq) =>
    {
        // Set servers based on request headers to support both direct and reverse proxy access
        var scheme = httpReq.Headers["X-Forwarded-Proto"].FirstOrDefault() ?? httpReq.Scheme;
        var host = httpReq.Headers["X-Forwarded-Host"].FirstOrDefault() ?? httpReq.Host.Value;

        // Check if request is coming through /tradeit reverse proxy
        if (httpReq.Path.StartsWithSegments("/swagger"))
        {
            var pathBase = httpReq.Headers["X-Forwarded-Prefix"].FirstOrDefault();
            if (string.IsNullOrEmpty(pathBase) && host.Contains("api.codetrend.com"))
            {
                // Running behind reverse proxy at /tradelab
                swagger.Servers = new List<Microsoft.OpenApi.Models.OpenApiServer>
                {
                    new() { Url = $"{scheme}://{host}/tradelab" }
                };
            }
            else
            {
                // Direct access
                swagger.Servers = new List<Microsoft.OpenApi.Models.OpenApiServer>
                {
                    new() { Url = $"{scheme}://{host}" }
                };
            }
        }
    });
});

app.UseSwaggerUI(c =>
{
    // Use relative path so it works behind reverse proxy
    c.SwaggerEndpoint("v1/swagger.json", "TradeLab API V1");
    c.RoutePrefix = "swagger";
});

app.UseCors();
app.UseAuthentication();
app.UseAuthorization();
app.MapControllers();

logger.LogInformation("Application started");

app.Run();
