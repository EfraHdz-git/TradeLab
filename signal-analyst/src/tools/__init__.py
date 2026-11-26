"""Tool implementations exposed to the Claude Agent SDK.

Each tool is an async function decorated with @tool from claude_agent_sdk.
They are aggregated in registry.py and injected into the agent's SDK-MCP
server at runtime.

All tools hit real data sources: SQL Server for DB reads (candles, trades,
snapshots, analyst_reviews), live HTTPS for news/EIA/Forex Factory, and
on-disk playbooks for event criteria.
"""
