"""Tool: finnhub_news_search.

Drop-in replacement for the (now retired) GDELT news search. Pulls the latest
market news from Finnhub's free `/news?category=general` endpoint — which is
populated by Reuters, CNBC, and Bloomberg — and filters by instrument-specific
keyword whitelists so the agent gets directly-relevant headlines.

Why Finnhub over GDELT:
- Reliability: 8/8 successful calls in burst test, ~220ms latency, 60 req/min
  rate limit. GDELT routinely returned HTTP 200 with empty/non-JSON bodies.
- Quality: curated finance sources vs the open web.
- Coverage parity or better on instruments that matter (oil ~19 hits / 2 days,
  US100 ~6, GOLD ~4). Sparse on cross-FX (USDJPY/AUDUSD) — but those
  instruments lean on `forex_factory_calendar` for scheduled events anyway.

Honest coverage caveat: empty results for an instrument do NOT necessarily
mean "no news exists in the world" — they mean "no Reuters/CNBC/Bloomberg
headline matched our keyword whitelist in the last ~2 days." Treat empty
results as informational, not as a green flag in either direction.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx
from ._sdk import tool

from ..config import get_settings

log = logging.getLogger(__name__)

FINNHUB_URL = "https://finnhub.io/api/v1/news"
FINNHUB_TIMEOUT_SECONDS = 15.0
FINNHUB_MAX_ATTEMPTS = 2

# Per-instrument keyword whitelist. Use word boundaries for short tokens to avoid
# false positives (e.g. "aud" must not match "Lauderdale", "gold" must not match
# "golden"). Multi-word phrases match as substrings (lower-cased).
# NOTE: The general feed is broad — these queries trade recall for precision.
# For instruments not listed here, we fall back to a substring match on the
# instrument name itself.
INSTRUMENT_KEYWORDS: dict[str, list[str]] = {
    "OIL_CRUDE":  ["oil", "crude", "opec", "wti", "brent", "refinery", "petroleum"],
    "NATURALGAS": ["natural gas", "lng", "henry hub", "gas storage", "pipeline gas", "natgas"],
    "NATURALG":   ["natural gas", "lng", "henry hub", "gas storage", "pipeline gas", "natgas"],
    "GOLD":       ["gold", "bullion", "precious metal", "xauusd"],
    "SILVER":     ["silver"],
    "COPPER":     ["copper"],
    "COO":        ["copper"],
    "US100":      ["nasdaq", "ndx", "qqq", "tech rally", "tech stocks", "mega cap", "tech sector"],
    "US500":      ["s&p 500", "spx", "stock market", "wall street", "us stocks"],
    "EURUSD":     ["ecb", "euro zone", "eur/usd", "lagarde", "european central"],
    "GBPUSD":     ["bank of england", "boe", "pound sterling", "sterling", "gbp/usd", "uk inflation"],
    "USDJPY":     ["boj", "bank of japan", "yen", "jpy", "ueda", "kuroda"],
    "AUDUSD":     ["rba", "reserve bank of australia", "aussie dollar", "aud/usd"],
}

# Keywords that should match only as whole words to avoid false positives.
WHOLE_WORD_KEYWORDS = {"oil", "crude", "gold", "silver", "copper", "yen", "jpy",
                       "aud", "gbp", "spx", "ndx", "qqq", "boj", "boe", "ecb",
                       "rba", "wti", "brent", "lng", "natgas"}


def _domain_from_source(source: str | None) -> str:
    """Loose mapping from Finnhub source name to canonical domain (best-effort)."""
    if not source:
        return ""
    s = source.lower().strip()
    mapping = {
        "reuters": "reuters.com",
        "cnbc": "cnbc.com",
        "bloomberg": "bloomberg.com",
        "wsj": "wsj.com",
        "wall street journal": "wsj.com",
        "ft": "ft.com",
        "financial times": "ft.com",
        "marketwatch": "marketwatch.com",
        "ap": "apnews.com",
        "associated press": "apnews.com",
        "yahoo": "finance.yahoo.com",
        "forexlive": "forexlive.com",
        "seekingalpha": "seekingalpha.com",
        "globalnewswire": "globenewswire.com",
        "businesswire": "businesswire.com",
    }
    for needle, domain in mapping.items():
        if needle in s:
            return domain
    return s.replace(" ", "") + ".com"  # fallback guess


def _matches_keywords(text: str, keywords: list[str]) -> bool:
    text_lower = text.lower()
    for kw in keywords:
        kw_lower = kw.lower()
        if kw_lower in WHOLE_WORD_KEYWORDS:
            # Whole-word match
            if re.search(r"\b" + re.escape(kw_lower) + r"\b", text_lower):
                return True
        else:
            # Substring match (multi-word phrases or non-ambiguous tokens)
            if kw_lower in text_lower:
                return True
    return False


@tool(
    "finnhub_news_search",
    "Search Finnhub's general market news feed (Reuters, CNBC, Bloomberg) for recent articles "
    "about the given instrument. Filtered to a per-instrument keyword whitelist so results are "
    "directly relevant. Use to spot breaking events (OPEC, geopolitical, central-bank, EIA-related) "
    "that could affect the trade. Coverage is strong for OIL_CRUDE/US100/GOLD; sparse for cross-FX "
    "pairs (USDJPY/AUDUSD) — empty results on those is informational, not a problem.",
    {
        "instrument": str,
        "lookback_hours": int,
        "max_results": int,
    },
)
async def finnhub_news_search(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    lookback_hours = max(1, int(args["lookback_hours"]))
    max_results = max(1, min(int(args.get("max_results") or 5), 20))

    settings = get_settings()
    api_key = settings.finnhub_api_key
    if not api_key:
        return {
            "instrument": instrument,
            "lookback_hours": lookback_hours,
            "status": "unavailable",
            "status_detail": "FINNHUB_API_KEY not configured",
            "count": 0,
            "articles": [],
        }

    keywords = INSTRUMENT_KEYWORDS.get(instrument, [instrument.lower()])

    # Single endpoint hit; we'll filter client-side. Could cache but each review
    # is a fresh process so in-memory cache wouldn't survive — keep it simple.
    last_error: Exception | None = None
    payload: list[dict] | None = None
    async with httpx.AsyncClient(timeout=FINNHUB_TIMEOUT_SECONDS) as c:
        for attempt in range(1, FINNHUB_MAX_ATTEMPTS + 1):
            try:
                r = await c.get(FINNHUB_URL, params={"category": "general", "token": api_key})
                r.raise_for_status()
                payload = r.json()
                last_error = None
                break
            except Exception as e:
                last_error = e
                log.warning("finnhub attempt %d/%d failed: %s (%r)",
                            attempt, FINNHUB_MAX_ATTEMPTS, type(e).__name__, e)
                if attempt < FINNHUB_MAX_ATTEMPTS:
                    await asyncio.sleep(1.0 * attempt)

    if last_error is not None or payload is None:
        return {
            "instrument": instrument,
            "lookback_hours": lookback_hours,
            "status": "unavailable",
            "status_detail": f"{type(last_error).__name__}: {last_error!r}",
            "note": (
                "Finnhub general news endpoint unreachable after retries. "
                "Fall back to forex_factory_calendar for scheduled events; "
                "structural and HTF context still hold."
            ),
            "count": 0,
            "articles": [],
        }

    if not isinstance(payload, list):
        return {
            "instrument": instrument,
            "lookback_hours": lookback_hours,
            "status": "unavailable",
            "status_detail": f"unexpected payload type: {type(payload).__name__}",
            "count": 0,
            "articles": [],
        }

    # Time cutoff
    now = datetime.now(timezone.utc)
    cutoff_unix = int(now.timestamp()) - (lookback_hours * 3600)

    # Filter: time + keyword
    matched: list[dict[str, Any]] = []
    for a in payload:
        ts = a.get("datetime")
        if not isinstance(ts, (int, float)) or ts < cutoff_unix:
            continue
        text = (a.get("headline") or "") + " " + (a.get("summary") or "")
        if not _matches_keywords(text, keywords):
            continue
        matched.append(a)

    matched.sort(key=lambda x: x.get("datetime", 0), reverse=True)
    matched = matched[:max_results]

    articles = [
        {
            "title":   a.get("headline"),
            "summary": (a.get("summary") or "")[:400],
            "url":     a.get("url"),
            "source":  a.get("source"),
            "domain":  _domain_from_source(a.get("source")),
            "seendate": datetime.fromtimestamp(a["datetime"], tz=timezone.utc).isoformat()
                        if isinstance(a.get("datetime"), (int, float)) else None,
            "language": "eng",
        }
        for a in matched
    ]

    return {
        "instrument":     instrument,
        "lookback_hours": lookback_hours,
        "query_used":     keywords,
        "count":          len(articles),
        "total_in_feed":  len(payload),
        "articles":       articles,
    }


__all__ = ["finnhub_news_search"]
