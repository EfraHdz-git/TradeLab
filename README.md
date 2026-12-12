# TradeLab

An autonomous trading pipeline that takes a market from raw candle to closed position: deterministic signals, an XGBoost ML gate, an optional Claude analyst, broker execution and a position monitor, all observable in real time.

**Live app:** https://tradelab.codetrend.com (private login; the sign-in page walks through the pipeline)

> This is a research and portfolio system, not financial advice and not an offer of any investment product. Credentials, live strategy parameters, account identifiers and trained model artifacts are intentionally not included. Configuration files in this repository are examples with placeholder values.

## Overview

From candle to exit with no human in the loop. Rules find the setups, machine learning filters them, an AI agent can veto them, and code executes and manages every position. People only read the reports.

- **11 instruments** across energy, metals, indices and FX: natural gas, WTI crude, copper, gold, silver, US100, US500, EURUSD, GBPUSD, USDJPY and AUDUSD.
- **History:** about 578k hourly bars from 2018 to 2026 in SQL Server, kept current from the broker API.
- **Signals:** deterministic setups (EMA9 bounce, break of structure, EMA crossover and others) evaluated on each candle close, each stored with a full indicator snapshot (EMA, RSI, ATR, MACD, ADX, Bollinger Bands).
- **ML gate:** one XGBoost classifier per instrument scoring 8 event types, plus a natural gas regression model for maximum favourable excursion.
- **Claude analyst:** a Claude Agent SDK agent with 21 read-only tools served through an in-process MCP server. Optional, switched off in production.
- **Execution and risk:** Capital.com API, per-strategy sizing, R-based stops and targets, up to 3 scale-in entries per position.
- **Monitoring:** a one-minute position monitor, Server-Sent Events to the dashboards, the PixiJS Trading Floor and an iOS app, plus daily and weekly email reports via Amazon SES.

## Architecture

```mermaid
flowchart LR
    MD[Market data<br/>Capital.com API<br/>SQL Server history] --> SE[Signal engine<br/>.NET 9 rules + indicator snapshots]
    SE --> ML[ML gate<br/>Python service<br/>per-instrument XGBoost]
    ML --> CA{Claude analyst<br/>optional<br/>Agent SDK + MCP tools}
    CA -- ALLOW --> EX[Execution<br/>sizing, R-based stops,<br/>up to 3 scale-ins]
    CA -- BLOCK --> LOG[(Decision log)]
    ML -- gate disabled --> EX
    EX --> PM[Position monitor<br/>1-minute loop]
    PM --> SSE[SSE streams]
    SSE --> DB[Dashboards]
    SSE --> TF[Trading Floor<br/>PixiJS]
    SSE --> IOS[iOS app]
    PM --> SES[Daily and weekly<br/>reports via Amazon SES]
```

All services run side by side on one Linux host and talk over localhost. Only the React app and the API are exposed through Nginx.

## Components

| Folder | Stack | Responsibility |
|---|---|---|
| [`backend/`](backend) | .NET 9 Web API, Dapper, SQL Server, AWS SDK | Market data ingestion, indicator engine, strategies and backtester, ML and analyst clients, order execution through Capital.com, position monitor, SSE hubs, JWT auth, SES reports |
| [`frontend/`](frontend) | React 19, TypeScript, Lightweight Charts, PixiJS | Live monitor, analytics, backtest runner, fund management, configuration, analyst review log and the Trading Floor |
| [`ml-service/`](ml-service) | Python, Flask, scikit-learn, XGBoost, TensorFlow | Feature engineering, model training and inference over HTTP for the backend |
| [`signal-analyst/`](signal-analyst) | Python, FastAPI, Claude Agent SDK, MCP | Pre-placement signal review with tool use, verdict persistence and outcome backfill for retrieval |

## Machine learning

**Models.** The production gate uses eleven XGBoost classifiers, one per instrument. Each scores the current bar against 8 event types (for example break of structure, momentum expansion, sweep and reclaim) and returns the best event, direction and score against a per-model threshold. Natural gas additionally uses a regression model that predicts the maximum favourable excursion of a setup. The backend wraps each model as an event-entry strategy (`backend/Services/LiveStrategies/EventEntryStrategy.cs`) and calls the service per instrument every hour.

**Features.** Engineered from the stored indicator snapshot: EMA 9/21/50 relationships and alignment, price distance to each EMA, normalised RSI with regime flags, ATR-normalised volatility, Bollinger position and squeeze, MACD state and momentum, ADX trend strength, volume regime and the entry reason. Exit and profit-reversal models add trade-state features such as time in trade and excursion so far (`ml-service/app/services/*feature_engineering.py`).

**Validation.** Models are trained on 2018 to 2025 data with separate train, validation and test sets of events. On the held-out test sets (about 4,100 to 5,600 events per instrument) AUC ranges from 0.57 to 0.69 across the 11 instruments. These are modest numbers by design: the model is a filter on top of deterministic setups, not a price predictor. The per-instrument metadata in `ml-service/models_metadata/` records each model's features, thresholds, event counts and train, validation and test AUC.

**In this repository.** `ml-service/` is the service as deployed: the event-entry inference engine for the 11 instruments (`app/services/event_entry_prediction_service.py`), the natural gas MFE models, and the earlier entry, exit and profit-reversal pipelines (Random Forest, XGBoost and Keras ensemble). Trained model files are excluded; their metadata is included.

## Claude analyst

The signal analyst is a FastAPI service built on the Claude Agent SDK. For each candidate trade the backend posts the signal, filter results and account context; the agent investigates and returns a structured verdict (`ALLOW` or `BLOCK`, confidence, reasoning, red and green flags).

- **Tools.** 21 read-only tools are registered on an in-process MCP server (`create_sdk_mcp_server`): candles and indicator series, higher-timeframe summary, key levels, chop detection, session move and market session, volume profile, open positions and today's P/L, recent decisions and trade outcomes, the Forex Factory economic calendar, Finnhub news, EIA release timing and latest report, daily fundamentals, weather demand and tropical outlook (natural gas), event playbooks, and retrieval over its own past reviews. GDELT news and CFTC COT positioning tools are also implemented and used by the advisor agent.
- **Hard rules first.** The system prompt (`signal-analyst/CLAUDE.md`) defines block criteria that are checked before any judgment call: chop on the signal timeframe, opposition from both daily and weekly structure, high-impact news against the direction within the holding window, and scheduled releases such as EIA storage.
- **Learning loop.** Every review is stored with its outcome; a daily job backfills results so the agent can recall similar past reviews.
- **Failure policy and deployment.** Failure handling is explicit configuration: the service can fail open (`FAIL_OPEN_ON_ANALYST_ERROR`), and the backend can bypass the gate entirely (`AnalystService:Enabled=false`). The agent runs on Amazon Bedrock through the Agent SDK's Bedrock mode. In production the gate is currently switched off and signals flow from the ML gate straight to execution.

## Execution and risk

- Orders go through the Capital.com REST API with session handling and symbol mapping per instrument.
- Each strategy has its own size and account; risk is expressed in R per instrument (`RPerUnit`, `PointValue`), with fixed take-profit in R and tiered dynamic stops that lock in profit as the trade moves.
- Scale-in builds a position in up to three entries with configurable size split, trigger distances and a hard stop.
- The position monitor runs every minute: take-profit, trailing and dynamic stops, loss limits, emergency stops, orphan detection and P/L recovery for broker-side closures, with every action logged.

## Tech stack

- **Backend:** C# / .NET 9, ASP.NET Core, Dapper, Microsoft.Data.SqlClient, BackgroundService workers, Server-Sent Events, JWT with BCrypt, Swagger
- **Data:** SQL Server
- **ML:** Python, Flask, pandas, scikit-learn, XGBoost, TensorFlow/Keras
- **AI agent:** Python, FastAPI, Claude Agent SDK, MCP, Amazon Bedrock, pyodbc
- **Frontend:** React 19, TypeScript, Lightweight Charts, PixiJS 8, React Router
- **Cloud and ops:** AWS EC2, Amazon SES, Nginx, systemd

## Repository structure

```
TradeLab/
  backend/            .NET 9 Web API (TradeLab.sln)
    Controllers/      REST and SSE endpoints
    Core/             DTOs, interfaces, models
    Services/         live trading, position monitor, broker, ML and analyst clients, reports
    Strategies/       backtestable strategy implementations
    Migrations/       SQL migrations
  frontend/           React + TypeScript single-page app
    src/pages/        LiveMonitor, Analytics, TradingFloor, RunBacktest, Advisor, ...
    src/services/     REST and SSE clients
  ml-service/         Flask ML service
    app/services/     feature engineering, training, prediction
    models_metadata/  feature lists and sample counts of trained models (no binaries)
  signal-analyst/     Claude Agent SDK analyst service
    src/tools/        MCP tools exposed to the agent
    src/playbooks/    event playbooks the agent can consult
    sql/              schema for reviews, outcomes and agent runs
    systemd/          example unit files
```

## Getting started

**Prerequisites:** .NET 9 SDK, Node.js 20+, Python 3.11+, SQL Server with ODBC Driver 18, a Capital.com API key (demo is fine), and for the analyst either an Anthropic API key or Amazon Bedrock access.

1. **Configuration.** Copy each example and fill in your own values. The real files are git-ignored.
   ```
   backend/appsettings.example.json      -> backend/appsettings.json
   backend/tradingsettings.example.json  -> backend/tradingsettings.json
   ml-service/.env.example               -> ml-service/.env
   signal-analyst/.env.example           -> signal-analyst/.env
   ```
2. **Database.** Create a `trading` database and apply the scripts in `backend/Migrations/` and `signal-analyst/sql/`.
3. **Backend** (port 5010)
   ```
   cd backend
   dotnet run
   ```
4. **ML service** (port 5020)
   ```
   cd ml-service
   python -m venv .venv && . .venv/bin/activate
   pip install -r requirements.txt
   python run.py
   ```
5. **Signal analyst** (port 5030, optional)
   ```
   cd signal-analyst
   python -m venv .venv && . .venv/bin/activate
   pip install -e .[dev]
   uvicorn src.main:app --host 127.0.0.1 --port 5030
   ```
6. **Frontend** (port 3000)
   ```
   cd frontend
   npm install
   REACT_APP_API_BASE_URL=http://localhost:5010 npm start
   ```

Without trained models the ML endpoints report models as unavailable; the backtester, dashboards and analyst can still be exercised.

## Status

Deployed on a single EC2 host, configured for 11 instruments on hourly candles. The Claude analyst is implemented and tested but currently disabled in production. An iOS client consumes the same SSE streams and is maintained separately. Development continues on the event models and on experimental agent-led strategies (`signal-analyst/src/agents/experimental/`).

> **About this repository.** This is a public snapshot of a project I develop privately. It was published with credentials, account identifiers and private data removed, so its history starts at publication.

## Author

Built by Efraim Hernandez · https://efraprojects.com

Principal software architect for applied AI with 17+ years of enterprise experience, building applied AI systems end to end: data, models, agents and the production software around them.

## Deployment

Each component is its own container, built and shipped by its own GitHub Actions workflow on push to `main`
(path-filtered): build, smoke test, push to Amazon ECR, then a health-checked rollout on the app server over
AWS Systems Manager with automatic rollback to the previous image.

| Component | Workflow | Image |
|---|---|---|
| `backend/` (.NET 9 API) | `deploy-tradelab-api.yml` | `tradelab-api` |
| `frontend/` (React) | `deploy-tradelab-web.yml` | `tradelab-web` |
| `ml-service/` (Flask, XGBoost/TensorFlow) | `deploy-tradelab-ml.yml` | `tradelab-ml` |
| `signal-analyst/` (FastAPI + Claude Agent SDK, also runs the instrument watchers) | `deploy-tradelab-agent.yml` | `tradelab-agent` |

Runtime secrets come from AWS Secrets Manager; live strategy settings and trained models are mounted on the
server and are not part of this repository.
