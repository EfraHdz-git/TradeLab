# TradeLab signal analyst

FastAPI service built on the Claude Agent SDK that reviews a trade signal before it is placed and returns a structured verdict.

## How it works

1. The backend posts `POST /analyze-signal` with the signal (instrument, direction, indicators, ML output), filter results and account context.
2. `src/agent.py` starts an Agent SDK session with the system prompt in `CLAUDE.md` and 21 read-only tools registered on an in-process MCP server (`src/tools/registry.py`).
3. The agent applies the hard block rules first, then investigates structure, news, calendar and fundamentals, and returns `ALLOW` or `BLOCK` with confidence, reasoning and red and green flags.
4. Every review is stored (`sql/001_analyst_reviews.sql`); `src/jobs/backfill_outcomes.py` attaches trade outcomes so `recall_similar_past_reviews` can retrieve comparable cases.

Also included: a long-horizon advisor (`src/personal_advisor.py`, prompt in `CLAUDE-personal.md`), a discovery agent (`src/agents/discovery_trader.py`, prompt in `CLAUDE-discovery.md`), experimental agent-led strategies (`src/agents/experimental/`) and event playbooks (`src/playbooks/`).

## Configuration

Copy `.env.example` to `.env`. The agent authenticates either with `ANTHROPIC_API_KEY` or through Amazon Bedrock (`CLAUDE_CODE_USE_BEDROCK=1` plus AWS credentials). `FAIL_OPEN_ON_ANALYST_ERROR` decides whether an error returns ALLOW or BLOCK. EIA and Finnhub keys enable the corresponding tools.

## Run

```
python -m venv .venv && . .venv/bin/activate
pip install -e .[dev]
uvicorn src.main:app --host 127.0.0.1 --port 5030
python tests/smoke_client.py   # end-to-end check against a running service
```

`systemd/` contains example unit files for running the service and the scheduled agents on Linux.
