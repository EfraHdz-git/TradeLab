"""Tool: eia_latest_report.

Returns the most recent EIA inventory figure for the instrument. Uses the EIA
v2 API — requires EIA_API_KEY in config.

For OIL_CRUDE — series WCESTUS1 (U.S. Ending Stocks excluding SPR of Crude Oil,
Thousand Barrels, weekly).
For NATURALGAS — series NW2_EPG0_SWO_R48_BCF (Working Gas in Underground
Storage, Lower 48 States, Bcf, weekly).

Returns last two periods so we can compute the week-over-week change.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from ._sdk import tool

from ..config import get_settings

log = logging.getLogger(__name__)

_PETROLEUM_URL = "https://api.eia.gov/v2/petroleum/stoc/wstk/data/"
_NATGAS_URL = "https://api.eia.gov/v2/natural-gas/stor/wkly/data/"

_CRUDE_SERIES = "WCESTUS1"      # US Ending Stocks excluding SPR of Crude Oil
_NATGAS_SERIES = "NW2_EPG0_SWO_R48_BCF"  # Working Gas Lower 48


async def _fetch_latest(client: httpx.AsyncClient, url: str, series: str, api_key: str) -> list[dict]:
    params = {
        "api_key": api_key,
        "frequency": "weekly",
        "data[0]": "value",
        "facets[series][]": series,
        "sort[0][column]": "period",
        "sort[0][direction]": "desc",
        "length": "2",
    }
    r = await client.get(url, params=params, timeout=15.0)
    r.raise_for_status()
    payload = r.json()
    return payload.get("response", {}).get("data", []) or []


@tool(
    "eia_latest_report",
    "Return the most recent EIA inventory figure for the instrument: level, period end date, "
    "vs-prior-week change. Gives a sense of whether recent fundamentals are supportive. "
    "Only applicable to OIL_CRUDE (crude stocks) and NATURALGAS (working gas in storage).",
    {
        "instrument": str,
    },
)
async def eia_latest_report(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    settings = get_settings()
    if not settings.eia_api_key:
        return {"instrument": instrument, "error": "EIA_API_KEY not configured"}

    if instrument == "OIL_CRUDE":
        url, series = _PETROLEUM_URL, _CRUDE_SERIES
        unit, report_name = "thousand_barrels", "Weekly Crude Oil Stocks (ex-SPR)"
    elif instrument in {"NATURALGAS", "NATURALG"}:
        url, series = _NATGAS_URL, _NATGAS_SERIES
        unit, report_name = "bcf", "Weekly Working Gas in Underground Storage (Lower 48)"
    else:
        return {"instrument": instrument, "has_report": False}

    try:
        async with httpx.AsyncClient() as client:
            rows = await _fetch_latest(client, url, series, settings.eia_api_key)
    except httpx.HTTPStatusError as e:
        log.warning("EIA HTTP error for %s: %s", instrument, e)
        return {"instrument": instrument, "error": f"http_{e.response.status_code}"}
    except Exception as e:
        log.warning("EIA fetch failed for %s: %s", instrument, e)
        return {"instrument": instrument, "error": f"fetch_failed: {e}"}

    if not rows:
        return {"instrument": instrument, "error": "no_data_returned",
                "note": f"series={series}"}

    # rows[0] is the newest period, rows[1] is the prior week
    latest = rows[0]
    prior = rows[1] if len(rows) > 1 else None

    def _val(row: dict) -> float | None:
        v = row.get("value")
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    latest_v = _val(latest)
    prior_v = _val(prior) if prior else None
    change = (latest_v - prior_v) if (latest_v is not None and prior_v is not None) else None

    interpretation = None
    if change is not None:
        if instrument == "OIL_CRUDE":
            # Inventory draw (-) is bullish for crude; build (+) is bearish
            interpretation = "draw — bullish" if change < 0 else "build — bearish"
        else:  # NATURALGAS
            # Injection (+) is bearish for NG; withdrawal (-) is bullish
            interpretation = "injection — bearish" if change > 0 else "withdrawal — bullish"

    return {
        "instrument": instrument,
        "has_report": True,
        "report": report_name,
        "series": series,
        "unit": unit,
        "period": latest.get("period"),
        "level": latest_v,
        "prior_period": prior.get("period") if prior else None,
        "prior_level": prior_v,
        "change_wow": change,
        "interpretation": interpretation,
    }


__all__ = ["eia_latest_report"]
