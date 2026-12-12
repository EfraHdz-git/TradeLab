"""Tool: natgas_central_daily_digest. NATURALGAS ONLY.

Fetches today's (or yesterday's, as fallback) natgascentral.com daily report by
driving a logged-in Playwright session. Returns a structured digest with:
- current flows (production, LNG, total supply/demand)
- storage levels & trajectory
- EIA weekly injection forecasts
- Market Balance + Production + LNG + Power Burn + Pipelines + Demand sector
- Natural Gas Futures (Henry Hub)
- International (TTF, NBP)
- 3-horizon outlook (1-3mo / 6mo / 12mo) with bias + confidence
- key commentary callouts

Session persistence: Playwright profile lives at `./playwright-profile-natgas`.
First run logs in with NATGAS_CENTRAL_EMAIL/PASSWORD, stores cookies, reuses
them thereafter. Re-auth happens automatically when cookies expire.

Cache: 6 hours in-process (the paywalled report updates once daily).

Fail-open: any error returns a `{"applicable": True, "error": "..."}` result so
the agent can continue without blocking on this tool.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ._sdk import tool

from ..config import get_settings

log = logging.getLogger(__name__)

# In-process cache — (date_key, payload, expires_ts)
_CACHE: dict[str, tuple[dict[str, Any], float]] = {}
_CACHE_TTL_SEC = 6 * 60 * 60

# Persistent Playwright profile dedicated to natgascentral (separate from the
# agent's Playwright MCP profile to avoid session collisions)
_PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / "playwright-profile-natgas"

_REPORT_URL_TMPL = "https://natgascentral.com/view-report/?date={date}&type=html"
_LOGIN_URL = "https://natgascentral.com/my-account"

# Detect headless: no TTY means we're running under systemd / unattended
_HEADLESS_DEFAULT = not sys.stdout.isatty()


# ─── Tool definition ─────────────────────────────────────────────────────────

@tool(
    "natgas_central_daily_digest",
    "Return today's natgascentral.com daily digest for NATURALGAS: current production, LNG exports, "
    "supply/demand balance, storage, 1-3m/6m/12m outlook with confidence, and proprietary "
    "commentary. NATURALGAS ONLY — returns applicable=false for other instruments. Covers daily "
    "pipeline flow data EIA does not publish and a directional bias synthesis the agent cannot "
    "reproduce from raw data. Use for NATURALGAS signals only.",
    {
        "instrument": str,
    },
)
async def natgas_central_daily_digest(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    if instrument not in {"NATURALGAS", "NATURALG"}:
        return {"applicable": False, "instrument": instrument,
                "note": "natgas_central_daily_digest applies only to NATURALGAS"}

    settings = get_settings()
    if not settings.natgas_central_email or not settings.natgas_central_password:
        return {"applicable": True, "instrument": instrument,
                "error": "credentials not configured (NATGAS_CENTRAL_EMAIL / NATGAS_CENTRAL_PASSWORD)"}

    # Cache check
    now = time.time()
    today_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if today_key in _CACHE:
        payload, expires = _CACHE[today_key]
        if expires > now:
            payload = dict(payload)
            payload["_cache_hit"] = True
            return payload

    # Hard wall-clock budget: if Playwright/browser gets stuck we must NOT block the
    # agent session. Cancel the scrape and return an error result the agent can ignore.
    try:
        payload = await asyncio.wait_for(_fetch_digest(settings, today_key), timeout=50.0)
        _CACHE[today_key] = (payload, now + _CACHE_TTL_SEC)
        return payload
    except asyncio.TimeoutError:
        log.warning("natgas_central scrape exceeded 50s budget")
        return {"applicable": True, "instrument": instrument,
                "error": "scrape exceeded 50s budget (Playwright stall)"}
    except Exception as e:
        log.exception("natgas_central scrape failed")
        return {"applicable": True, "instrument": instrument,
                "error": f"{type(e).__name__}: {e}"}


# ─── Scraping ────────────────────────────────────────────────────────────────

async def _fetch_digest(settings, today_key: str) -> dict[str, Any]:
    # Import lazily — playwright adds ~300ms startup even for import, keep it out of module-load path
    from playwright.async_api import async_playwright  # noqa: PLC0415

    _PROFILE_DIR.mkdir(exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch_persistent_context(
            user_data_dir=str(_PROFILE_DIR),
            headless=_HEADLESS_DEFAULT,
            viewport={"width": 1400, "height": 900},
        )
        try:
            page = browser.pages[0] if browser.pages else await browser.new_page()

            # Try today first, fall back to yesterday if report isn't published
            for day_offset in (0, -1):
                date_str = (datetime.now(timezone.utc) + timedelta(days=day_offset)).strftime("%Y-%m-%d")
                url = _REPORT_URL_TMPL.format(date=date_str)
                await page.goto(url, wait_until="domcontentloaded", timeout=15_000)

                # If we landed on login page or see "Login Required" → log in
                if "/my-account" in page.url or await _is_login_wall(page):
                    await _do_login(page, settings.natgas_central_email, settings.natgas_central_password)
                    await page.goto(url, wait_until="domcontentloaded", timeout=15_000)

                # Quick check: does the page have the report content?
                has_snapshot = await page.locator(".snapshot-card").count() > 0
                if has_snapshot:
                    digest = await _extract_digest(page)
                    digest["report_date_utc"] = date_str
                    digest["report_day_offset"] = day_offset  # 0 = today, -1 = yesterday fallback
                    return digest

            return {"applicable": True, "error": "no report found for today or yesterday"}
        finally:
            await browser.close()


async def _is_login_wall(page) -> bool:
    # The "Login Required" modal appears when session cookies are absent
    try:
        return await page.locator("text=Login Required").count() > 0
    except Exception:
        return False


async def _do_login(page, email: str, password: str) -> None:
    log.info("natgas_central: logging in as %s", email)
    await page.goto(_LOGIN_URL, wait_until="domcontentloaded", timeout=20_000)
    # WooCommerce login form
    await page.get_by_role("textbox", name="Username or email address").fill(email)
    await page.get_by_role("textbox", name=re.compile(r"^Password", re.I)).fill(password)
    async with page.expect_navigation(wait_until="domcontentloaded", timeout=30_000):
        await page.get_by_role("button", name="Log in").click()
    log.info("natgas_central: login complete, URL=%s", page.url)


async def _extract_digest(page) -> dict[str, Any]:
    """Run the structured extractor in-page and return parsed JSON."""
    raw = await page.evaluate("""() => {
      const out = {};
      out.title = document.title;

      // 4 top snapshot cards
      out.snapshot_cards = Array.from(document.querySelectorAll('.snapshot-card'))
        .map(c => c.innerText.replace(/\\s+/g, ' ').trim());

      // All sections with heading + stats
      out.sections = Array.from(document.querySelectorAll('.section'))
        .map(s => ({
          heading: s.querySelector('h1,h2,h3')?.innerText.trim() || null,
          stats: Array.from(s.querySelectorAll('.stat-item')).map(si =>
            si.innerText.replace(/\\s+/g, ' ').trim()
          ),
        }));

      // The market commentary section — full text for outlook parsing
      const commentaryHeading = Array.from(document.querySelectorAll('h1,h2,h3'))
        .find(h => /Market Commentary|Outlook/i.test(h.innerText));
      if (commentaryHeading) {
        const root = commentaryHeading.closest('.section') || commentaryHeading.parentElement;
        out.commentary_full = root ? root.innerText.replace(/\\s+/g, ' ').trim() : null;
      }

      return out;
    }""")

    return _parse_raw(raw)


# ─── Parsing raw extraction into structured digest ───────────────────────────

_NUM = r"[+\-]?\d[\d,]*\.?\d*"


def _parse_num(s: str) -> float | None:
    if s is None:
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def _parse_card(text: str) -> dict[str, Any]:
    """A snapshot card looks like:  'Production (Initial) 107.1 BCF/d Final: 107.4 ▼ 0.30 (-0.3%)' """
    m_label = re.match(r"([^0-9]+)", text)
    label = m_label.group(1).strip() if m_label else text
    m_value = re.search(rf"({_NUM})\s*BCF(?:/d)?", text)
    value = _parse_num(m_value.group(1)) if m_value else None
    m_chg = re.search(rf"[▲▼]\s*({_NUM})\s*\(({_NUM})%\)", text)
    change_abs = _parse_num(m_chg.group(1)) if m_chg else None
    change_pct = _parse_num(m_chg.group(2)) if m_chg else None
    is_up = "▲" in text
    return {
        "label": label,
        "value": value,
        "unit": "BCF/d" if "/d" in text else "BCF",
        "change_abs": change_abs if is_up or change_abs is None else -abs(change_abs),
        "change_pct": change_pct,
        "raw": text,
    }


# Split on the whitespace that precedes the value. Designed so that labels
# containing digit-dash-word patterns (e.g. "SUPPLY 7-DAY PROJ", "5-YR AVG CHANGE")
# are NOT split mid-label. A value starts with one of:
#   - a signed/unsigned decimal (e.g. +109, -0.5, 107.10)
#   - a dollar-prefixed price (e.g. $2.738)
#   - a bare integer immediately followed by whitespace or end-of-string (e.g. "WEEKS FORECAST 8")
#   - the keyword high/medium/low (CONFIDENCE rows)
#   - CONTANGO / BACKWARDATION (curve structure)
#   - an ISO date (ROLL DATE → 2026-04-27 ...)
_VALUE_BOUNDARY_RE = re.compile(
    # Skip a whitespace that's followed by N-WORD (e.g. "14-DAY", "5-YR") — that's
    # a label artifact like "SUPPLY 14-DAY PROJ", not the start of the value.
    r"\s+(?!\d+-[A-Za-z])"
    r"(?=[+\-]?\d[\d.,]"       # multi-digit / decimal value
    r"|\$\d"                   # $-prefixed price
    r"|\d+(?:\s|$|%)"          # bare integer ending at whitespace / eos / '%'
    r"|\d{4}-\d{2}-\d{2}"      # ISO date
    r"|high\b|medium\b|low\b"  # confidence keywords
    r"|CONTANGO\b|BACKWARDATION\b)"
)


def _kv_from_stats(stats: list[str]) -> dict[str, str]:
    """Stats come as 'LABEL value' strings — split into key/value dict.

    The tricky part is that labels often contain digits ('1-DAY CHANGE', '5-YR AVG CHANGE')
    and that multi-word labels need to be kept together ('TOTAL FORECAST CHANGE'). We split
    at the *first* whitespace that is immediately followed by a value-starting token.
    """
    out: dict[str, str] = {}
    for s in stats:
        parts = _VALUE_BOUNDARY_RE.split(s, maxsplit=1)
        if len(parts) == 2:
            out[parts[0].strip()] = parts[1].strip()
        else:
            out[s] = s  # fallback — keep raw if we can't find the boundary
    return out


_HORIZON_SPLIT_RE = re.compile(r"Next\s+(\d+(?:-\d+)?)\s+Months?", re.I)
_BIAS_CONF_RE = re.compile(r"(BEARISH|BULLISH|NEUTRAL)\s+(\d+)\s*%\s*confidence", re.I)


def _parse_outlook_from_commentary(text: str) -> dict[str, Any]:
    """Extract the three horizon panels from the Market Commentary full text."""
    horizons: dict[str, Any] = {}
    # Split by 'Next X Months' markers
    parts = _HORIZON_SPLIT_RE.split(text)
    # _HORIZON_SPLIT_RE returns [pre, key1, body1, key2, body2, key3, body3, ...]
    # The first element is the intro / tightening summary
    intro = parts[0].strip() if parts else None
    for i in range(1, len(parts) - 1, 2):
        horizon_key = parts[i].strip()  # e.g. "1-3", "6", "12"
        body = parts[i + 1]
        bc = _BIAS_CONF_RE.search(body)
        bias = bc.group(1).upper() if bc else None
        confidence = int(bc.group(2)) / 100 if bc else None
        # The "bullet body" is the text between the confidence line and the next Next-Months marker (already split off)
        # Trim intro cruft before the first meaningful word after confidence
        body_trimmed = body
        if bc:
            body_trimmed = body[bc.end():].strip()
        horizons[f"{horizon_key.replace('-', '_')}_months"] = {
            "bias": bias,
            "confidence": confidence,
            "body": body_trimmed[:1200],  # cap
        }
    return {"intro": intro[:800] if intro else None, "horizons": horizons}


def _parse_raw(raw: dict[str, Any]) -> dict[str, Any]:
    cards = [_parse_card(t) for t in raw.get("snapshot_cards", [])]
    sections_structured: dict[str, dict[str, str]] = {}
    for s in raw.get("sections", []):
        heading = s.get("heading") or ""
        # Strip leading emoji + whitespace
        clean = re.sub(r"^[^\w]+\s*", "", heading)
        sections_structured[clean] = _kv_from_stats(s.get("stats", []))

    commentary = raw.get("commentary_full") or ""
    outlook = _parse_outlook_from_commentary(commentary) if commentary else {}

    return {
        "applicable": True,
        "source_title": raw.get("title"),
        "current_flows_cards": cards,
        "sections": sections_structured,
        "outlook": outlook,
    }


__all__ = ["natgas_central_daily_digest"]
