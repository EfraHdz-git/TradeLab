"""Wrapper around claude_agent_sdk.tool that auto-wraps a plain-dict return into
the MCP content format the SDK expects.

The raw SDK contract requires tools to return:
    {"content": [{"type": "text", "text": "..."}]}

Our tools return plain dicts for readability (and direct unit testing). This
wrapper serializes the dict as JSON and wraps it in the expected envelope,
keeping tool code clean.
"""

from __future__ import annotations

import json
from functools import wraps
from typing import Any, Awaitable, Callable

from claude_agent_sdk import tool as _sdk_tool


def tool(name: str, description: str, args_schema: dict[str, Any]):
    """Drop-in replacement for claude_agent_sdk.tool that wraps plain-dict returns.

    If the tool already returns a dict with a top-level `content` key, we pass
    it through untouched (lets us mark errors with `is_error: True` if needed).
    """

    def decorator(fn: Callable[[dict[str, Any]], Awaitable[Any]]):
        @wraps(fn)
        async def wrapped(args: dict[str, Any]) -> dict[str, Any]:
            result = await fn(args)
            if isinstance(result, dict) and "content" in result:
                return result  # already in MCP format — pass through
            text = json.dumps(result, default=str, indent=2)
            return {"content": [{"type": "text", "text": text}]}

        return _sdk_tool(name, description, args_schema)(wrapped)

    return decorator
