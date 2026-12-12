# Dev runbook — local development against the real TradeLab DB

Everything you need to bring the service up locally, connect to the live
EC2 SQL Server through an SSH tunnel, and smoke-test against real data.

## One-time setup

1. **venv + install** (Python 3.11+):
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -e .[dev]
   ```
2. **Install Playwright Chromium** (needed by the natgas scraper):
   ```
   python -m playwright install chromium
   ```
3. **Copy `.env.example` → `.env`** and fill in:
   - `EIA_API_KEY`
   - `NATGAS_CENTRAL_EMAIL` / `NATGAS_CENTRAL_PASSWORD` (optional — tool skips if unset)
   - `DB_*` for SSH-tunnel access (see next section)
4. **ODBC Driver** — Microsoft ODBC Driver 17 or 18 for SQL Server. Check:
   ```
   python -c "import pyodbc; print(pyodbc.drivers())"
   ```

## Per-session: tunnel + server

**1. Open SSH tunnel** (use `127.0.0.1` explicitly — `localhost` in the forward
spec breaks on some Windows configs):
```
ssh -i "C:/Users/EfraimHernandez/Documents/Temp Claude Scripts/codetrend-key.pem" ^
    -N -L 14330:127.0.0.1:1433 ^
    -o StrictHostKeyChecking=no ^
    -o ServerAliveInterval=30 ^
    -o ExitOnForwardFailure=yes ^
    the app box (via SSM)
```

Leave this terminal running.

**2. In another terminal — start the analyst service:**
```
.venv\Scripts\activate
set AGENT_DEBUG=1          :: optional: verbose SDK stream logging
uvicorn src.main:app --host 127.0.0.1 --port 5030 --log-level info
```

**3. In a third terminal — smoke test:**
```
.venv\Scripts\activate
python tests\smoke_client.py
```

Expected: HTTP 200, real verdict with `fail_open: false`, latency 45–120s.

## `.env` for local dev

```
# Local dev via SSH tunnel
DB_SERVER=127.0.0.1,14330
DB_NAME=trading
DB_USER=sa
DB_PASSWORD=<sql-password>
DB_DRIVER=ODBC Driver 17 for SQL Server
DB_TRUST_CERT=true
DB_ENCRYPT=false              # SSH tunnel already encrypts

# Playwright chart tools are slow; disable for structured-only dev smoke tests
ENABLE_PLAYWRIGHT_CHART_TOOLS=false

# Wider than prod to tolerate agent slowdown during iteration
ANALYST_TIMEOUT_SECONDS=180
```

## Common gotchas

| Symptom | Cause | Fix |
|---|---|---|
| `Login failed for user 'sa'` | Local SQL Server on 1433 shadowed the tunnel | Use tunnel port 14330 (or any unused port) |
| `The wait operation timed out` when connecting | TLS handshake hangs over tunnel | Set `DB_ENCRYPT=false` (tunnel already encrypted) |
| `Login timeout expired` | Used `localhost` instead of `127.0.0.1` in SSH `-L` | Explicitly use `127.0.0.1` in forward spec |
| `bind [127.0.0.1]:14330: Address already in use` | Stale tunnel left a listener | `netstat -ano \| grep :14330` → `taskkill /PID <pid> /F` |
| Agent reports "tool completed with no output" | Tool returned a plain dict, SDK expected MCP content | Ensure tool uses `from ._sdk import tool` (our wrapper auto-wraps) |

## Running offline tests

Pure-function / non-network tests — no DB or tunnel needed:

```
pytest tests/ -v
```

Expected: 18 tests pass (schema round-trip, verdict extraction, FF/EIA parsers, natgas parsers).

## Live-tool probes (each runs against real data)

```
python tests\try_db_tools.py        :: 5 DB tools vs. live SQL (needs tunnel)
python tests\try_http_tools.py      :: 4 HTTP tools (FF / GDELT / EIA)
python tests\try_natgas_central.py  :: natgas_central scraper (needs creds)
```

## What's different on EC2 (production)

- No SSH tunnel — the service runs on the same host as SQL Server, so `DB_SERVER=localhost` works directly.
- Set `DB_ENCRYPT=true` (direct localhost connection can use TLS).
- Set `ENABLE_PLAYWRIGHT_CHART_TOOLS=true` once `playwright install-deps chromium` + `playwright install chromium` have been run on the host.
- Drop `ANALYST_TIMEOUT_SECONDS` to 120s if you want tighter SLO (observed 45–100s typical).
- Run under systemd (see `docs/integration.md` for the .NET side; EC2 deploy docs TBD).
