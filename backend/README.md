# TradeLab backend

.NET 9 Web API that runs the trading pipeline: market data, signals, ML and analyst gating, execution, position management, real-time streams and reports.

## Responsibilities

- **Market data:** pulls hourly and 15-minute candles from the Capital.com API into SQL Server and computes indicators (`Services/MarketDataService.cs`, `Services/IndicatorService.cs`).
- **Strategies and backtesting:** rule-based strategies in `Strategies/` and a backtest engine (`Services/BacktestEngine.cs`) that records every signal with its indicator snapshot.
- **Live decisions:** hourly workers (`Services/TradingDecisionService.cs`, `Services/LiveStrategies/`) call the ML service per instrument, optionally ask the signal analyst (`Services/AnalystReviewer.cs`), and place orders (`Services/CapitalComService.cs`).
- **Risk:** per-strategy sizing, R-based stops and targets, tiered dynamic stops and up to three scale-in entries, configured in `tradingsettings.json`.
- **Position monitor:** `Services/PositionMonitorService.cs` manages open positions on a one-minute loop, with orphan detection and P/L recovery for broker-side closures.
- **Real-time:** SSE endpoints and hubs stream candles, trades, decisions and console output to the frontend, the Trading Floor and the iOS app.
- **Reports:** daily status and market-close/weekly performance emails through Amazon SES.

## Run

```
cp appsettings.example.json appsettings.json
cp tradingsettings.example.json tradingsettings.json
# fill in SQL Server, Capital.com, JWT and AWS values
dotnet run
```

The API listens on `http://0.0.0.0:5010`; Swagger is available at `/swagger`. Apply the SQL scripts in `Migrations/` to a `trading` database first.

The example `tradingsettings.json` contains placeholder sizes, risk units and thresholds, not the values used live.
