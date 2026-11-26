"""JSON-from-agent-text extraction.

The Claude Agent SDK gives us the agent's final text. We want the JSON
verdict embedded in it, which may arrive as:
  - A ```json ... ``` fenced block (most common)
  - Bare JSON with nested objects (our triggers arrays nest one level deep)

A naive regex like `\{.*\}` can't handle nested braces. We do a balanced-brace
scan over the full text, parse each candidate, and return the latest one that
matches `is_valid` (lets callers filter for "must have action key" / etc.).
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable


def _find_balanced_json_objects(text: str) -> list[str]:
    """Return every top-level balanced `{...}` substring. Strings (and their
    escapes) are honored so braces inside string literals don't fool the
    bracket counter."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth = 0
        in_str = False
        escape = False
        start = i
        while i < n:
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        out.append(text[start : i + 1])
                        i += 1
                        break
            i += 1
        else:
            break
    return out


def extract_json(
    text: str,
    is_valid: Callable[[dict[str, Any]], bool],
) -> dict[str, Any] | None:
    """Find the latest valid JSON object in `text`.

    Strategy:
      1. Pull fenced ```json ... ``` blocks (cheapest)
      2. Pull all balanced-brace candidates from the raw text
      3. Try newest-first (agents typically put the final answer last)
      4. Return the first one that parses + passes `is_valid`

    `is_valid` lets the caller pick the right verdict type — e.g.
    `lambda o: "action" in o` for entry, `lambda o: "decision" in o` for exit.
    """
    candidates: list[str] = re.findall(
        r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL,
    )
    candidates.extend(_find_balanced_json_objects(text))
    for raw in reversed(candidates):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and is_valid(obj):
            return obj
    return None


def has_market_view_or_mode(obj: dict[str, Any]) -> bool:
    """Validator for the unified strategist output (must have market_view or mode)."""
    return "market_view" in obj or "mode" in obj
