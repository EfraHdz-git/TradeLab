# claude-sdk-agent — TradeLab Signal Analyst

A Python FastAPI service that receives trade-signal context from TradeLab-Backend, spawns a Claude Agent SDK review, and returns a BLOCK/ALLOW verdict before the order is placed.

## Architecture

```
TradeLab-Backend (.NET)
    │  POST /analyze-signal  (signal + filter_results + context)
    ▼
claude-sdk-agent (this service, Python FastAPI, port 5030)
    │
    │  spawns ClaudeSDKClient session per request
    ▼
Claude Sonnet 4.6 agent
    │  tool calls (DB, Playwright, news APIs)
    ▼
JSON verdict returned to TradeLab-Backend
```

Fail-open on errors: if the analyst times out, crashes, or hits the quota cap, the trade proceeds.

## Runtime requirements

- **Python 3.11+**
- **Claude Code CLI** installed and authenticated (SDK reads the local OAuth token)
- **Node.js** (for Playwright MCP launched on demand via `npx`)
- **Playwright Chromium** (`npx playwright install chromium`)
- **SQL Server client** for TradeLab DB access (pyodbc + ODBC Driver 18)

## Local dev

```powershell
cd claude-sdk-agent
python -m venv .venv
.venv\Scripts\activate
pip install -e .[dev]
cp .env.example .env
# Edit .env — DB creds, EIA key, etc.
uvicorn src.main:app --host 0.0.0.0 --port 5030 --reload
```

Smoke test:
```powershell
python tests/smoke_client.py
```

## Production (EC2)

Install path: `/var/www/api/claude-sdk-agent`.
Run under systemd, `ExecStart=/var/www/api/claude-sdk-agent/.venv/bin/uvicorn src.main:app --host 0.0.0.0 --port 5030`.

Playwright requires `npx playwright install-deps chromium` on the host the first time. On headless Linux the MCP will run in headless mode automatically.

## HTTP contract

### `POST /analyze-signal`

Request body (see `src/schemas.py:SignalReviewRequest`):

```jsonc
{
  "signal": { ... },             // strategy name, instrument, direction, indicators, ml_output
  "filter_results": { ... },     // counter_trend, ema9_distance — always included, may be disabled as gates
  "context": { ... }             // open positions count, today's pnl, losses today, etc.
}
```

Response:

```json
{
  "verdict": "ALLOW",
  "confidence": 0.68,
  "reasoning": "Setup technically sound, no news conflict, recent on this instrument.",
  "red_flags": [],
  "green_flags": ["ADX 23 confirms trend", "EMA structure intact on higher timeframes"],
  "review_id": "...",
  "latency_ms": 18432,
  "model": "claude-sonnet-4-6",
  "tools_used": 5
}
```

### `GET /health`

Basic liveness. Returns `{"status": "ok", "model": "...", "db": "connected|down"}`.

## Environment variables

See `.env.example` for the full list.

- **No `ANTHROPIC_API_KEY` required.** Leave it unset to use your Claude Code team OAuth (subscription billing). Setting it forces pay-per-token instead.
- `EIA_API_KEY` required for EIA tools.
- `NATGAS_CENTRAL_EMAIL` / `NATGAS_CENTRAL_PASSWORD` optional — the NG daily digest tool is skipped if unset.

## Project layout

```
src/
  main.py           FastAPI app, POST /analyze-signal, GET /health
  agent.py          ClaudeSDKClient wrapper + verdict extraction
  schemas.py        pydantic request/response models
  config.py         env loader via pydantic-settings
  db.py             pyodbc connection pool to TradeLab SQL Server
  tools/            13 tool stubs exposed to the agent via create_sdk_mcp_server
sql/
  001_analyst_reviews.sql   new table: verdicts + outcomes (RAG store)
tests/
  test_smoke.py     end-to-end smoke test with a fake signal
docs/
  integration.md    .NET changes needed in TradeLab-Backend to wire this in
```

## What's a "stub"

The tool files in `src/tools/` currently return hard-coded fake data. This lets us wire up the HTTP contract and agent-loop end-to-end before the DB and news APIs are real. Each stub has a `# TODO: real impl` comment showing exactly what needs to be replaced.

Scaffold first, replace stubs second. That's the plan.
