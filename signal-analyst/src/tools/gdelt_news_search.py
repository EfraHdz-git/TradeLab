"""Tool: gdelt_news_search.

Free no-key news search via the GDELT Project's public article API.
Filters to English + a whitelist of trusted finance/news domains so the agent
doesn't wander into low-quality sources.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from ._sdk import tool

log = logging.getLogger(__name__)

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_TIMEOUT_SECONDS = 25.0
GDELT_MAX_ATTEMPTS = 3

# Instrument-specific query seeds — broader phrases that GDELT's fuzzy text match handles well.
INSTRUMENT_QUERIES: dict[str, str] = {
    "NATURALGAS": '("natural gas" OR "LNG" OR "Henry Hub")',
    "NATURALG":   '("natural gas" OR "LNG" OR "Henry Hub")',
    "OIL_CRUDE":  '("crude oil" OR "WTI" OR "OPEC" OR "EIA inventories")',
    "GOLD":       'gold',
    "SILVER":     'silver',
    "COPPER":     'copper',
    "COO":        'copper',
    "US100":      '("Nasdaq" OR "tech stocks" OR "mega cap")',
    "US500":      '("S&P 500" OR "SPX")',
    "EURUSD":     '("ECB" OR "euro zone" OR "EUR/USD")',
    "GBPUSD":     '("Bank of England" OR "BoE" OR "pound sterling" OR "GBP/USD")',
    "USDJPY":     '("BOJ" OR "Bank of Japan" OR "yen" OR "USD/JPY")',
    "AUDUSD":     '("RBA" OR "Australian dollar" OR "Aussie" OR "AUD/USD")',
}

# Trusted finance/news domain whitelist — short, hand-picked.
TRUSTED_DOMAINS = {
    "reuters.com", "bloomberg.com", "wsj.com", "ft.com", "cnbc.com",
    "marketwatch.com", "apnews.com", "bbc.com", "bbc.co.uk", "economist.com",
    "barrons.com", "theguardian.com", "nytimes.com", "forbes.com",
    "seekingalpha.com", "investing.com", "morningstar.com",
    "fortune.com", "businessinsider.com", "axios.com", "politico.com",
    # energy-specialized
    "oilprice.com", "rigzone.com", "spglobal.com", "reuters.com",
}


def _filter_articles(raw: list[dict[str, Any]], max_results: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for a in raw:
        domain = (a.get("domain") or "").lower().strip()
        if not domain or domain not in TRUSTED_DOMAINS:
            continue
        url = a.get("url") or ""
        if url in seen_urls:
            continue
        seen_urls.add(url)
        out.append({
            "title":      a.get("title"),
            "url":        url,
            "domain":     domain,
            "seendate":   a.get("seendate"),
            "language":   a.get("language"),
            "sourcecountry": a.get("sourcecountry"),
        })
        if len(out) >= max_results:
            break
    return out


@tool(
    "gdelt_news_search",
    "Search GDELT for recent English-language articles about the given instrument. Results are "
    "filtered to a whitelist of trusted finance/news domains (Reuters, Bloomberg, WSJ, CNBC, etc.). "
    "Use to spot breaking events (OPEC, geopolitical, inventory-related) that could affect the trade.",
    {
        "instrument": str,
        "lookback_hours": int,
        "max_results": int,
    },
)
async def gdelt_news_search(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    lookback_hours = int(args["lookback_hours"])
    max_results = int(args.get("max_results") or 5)

    query = INSTRUMENT_QUERIES.get(instrument, instrument)
    params = {
        "query": query,
        "mode": "artlist",
        "maxrecords": max(50, max_results * 10),  # buffer for the trusted-domain filter
        "format": "json",
        "timespan": f"{lookback_hours}h",
        "sort": "datedesc",
        "sourcelang": "eng",
    }

    last_error: Exception | None = None
    payload: dict[str, Any] | None = None
    async with httpx.AsyncClient(timeout=GDELT_TIMEOUT_SECONDS) as c:
        for attempt in range(1, GDELT_MAX_ATTEMPTS + 1):
            try:
                r = await c.get(GDELT_URL, params=params)
                r.raise_for_status()
                body = r.text
                if not body.strip():
                    # GDELT returns 200 + empty body when no results for the timespan.
                    # Treat as a successful "zero articles" response, not an error.
                    payload = {"articles": []}
                    last_error = None
                    break
                payload = r.json()  # raises ValueError on malformed
                last_error = None
                break
            except Exception as e:
                last_error = e
                log.warning("gdelt attempt %d/%d failed: %s (%r)",
                            attempt, GDELT_MAX_ATTEMPTS, type(e).__name__, e)
                if attempt < GDELT_MAX_ATTEMPTS:
                    await asyncio.sleep(1.5 * attempt)  # small backoff

    if last_error is not None or payload is None:
        # GDELT is a best-effort signal. After exhausting retries, surface this as a
        # `status=unavailable` result (not `error=...`) so the agent understands the
        # news check was attempted and cannot be confirmed — NOT that the tool is broken.
        # The forex_factory_calendar tool remains the authoritative scheduled-events check.
        return {
            "instrument": instrument,
            "query_used": query,
            "lookback_hours": lookback_hours,
            "status": "unavailable",
            "status_detail": f"{type(last_error).__name__}: {last_error!r}",
            "note": (
                "GDELT's public API returned no usable response after "
                f"{GDELT_MAX_ATTEMPTS} retries. This is a known flakiness pattern for "
                "GDELT — not a bug in the pipeline. Breaking-news absence cannot be "
                "confirmed from this source alone; rely on forex_factory_calendar for "
                "scheduled high-impact events, and proceed if other context is clean."
            ),
            "count": 0,
            "articles": [],
        }

    raw_articles = payload.get("articles", [])
    articles = _filter_articles(raw_articles, max_results)

    return {
        "instrument": instrument,
        "query_used": query,
        "lookback_hours": lookback_hours,
        "count": len(articles),
        "total_matched_before_whitelist": len(raw_articles),
        "articles": articles,
    }


__all__ = ["gdelt_news_search"]
