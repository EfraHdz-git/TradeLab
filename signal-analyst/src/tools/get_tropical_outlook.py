"""Tool: get_tropical_outlook.

Returns active Atlantic/Caribbean/Gulf-of-Mexico tropical activity from the
NOAA National Hurricane Center. Used by NG-relevant agents (advisor + NatGas
Agent + intraday analyst on NG signals) since ~15% of US natural gas
production comes from offshore Gulf platforms — tropical disruption is a
direct supply-side bullish catalyst.

NHC Atlantic season: officially June 1 – November 30. Off-season this tool
returns instantly with `season: "off-season"` and no API call.

Data source: NOAA NHC `nhc.noaa.gov/CurrentStorms.json` — free, no key,
official US source.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any

import httpx
from ._sdk import tool

log = logging.getLogger(__name__)

NHC_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
NHC_USER_AGENT = "TradeLab-Advisor/0.1 (contact: admin@codetrend.com)"

# Atlantic basin season: Jun 1 - Nov 30 official. We extend slightly each side
# to cover early/late storms (climatology-driven; rare but happens).
SEASON_START_MONTH = 5  # May (loose, for early-season storms)
SEASON_END_MONTH = 12   # December (loose, for late-season tail)
PEAK_SEASON_MONTHS = (8, 9, 10)  # Aug-Oct = climatological peak

# Gulf of Mexico bounding box (rough, includes the offshore production zone)
GOM_LAT_MIN, GOM_LAT_MAX = 18.0, 31.0
GOM_LON_MIN, GOM_LON_MAX = -98.0, -80.0


def _parse_lat_lon(s: str | None) -> tuple[float, float] | None:
    """NHC may return lat/lon as numeric or formatted strings. Best-effort parse."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return (float(s), 0.0)  # caller should pass both separately
    return None


def _classification_human(c: str | None) -> str:
    if not c:
        return "Unknown"
    mapping = {
        "TD": "Tropical Depression",
        "TS": "Tropical Storm",
        "HU": "Hurricane",
        "PT": "Post-Tropical",
        "STD": "Subtropical Depression",
        "STS": "Subtropical Storm",
        "DB": "Disturbance",
    }
    return mapping.get(c.upper(), c)


def _is_in_gom(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None:
        return False
    return (GOM_LAT_MIN <= lat <= GOM_LAT_MAX) and (GOM_LON_MIN <= lon <= GOM_LON_MAX)


@tool(
    "get_tropical_outlook",
    "Return current Atlantic/Gulf tropical activity from NOAA NHC. NG-relevant: ~15% of US "
    "natural gas production is offshore Gulf, so any storm tracking into the Gulf is a direct "
    "supply-disruption catalyst. Returns active storms with names, classifications, locations, "
    "and a Gulf-of-Mexico threat flag. Off-season (Dec-Apr) returns instantly without an API "
    "call. NATURALGAS only.",
    {
        "instrument": str,
    },
)
async def get_tropical_outlook(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    if instrument not in ("NATURALGAS", "NATURALG"):
        return {
            "instrument": instrument,
            "status": "not_supported",
            "supported_instruments": ["NATURALGAS"],
            "note": "Tropical outlook only relevant for NG due to GoM offshore production exposure.",
        }

    today = date.today()
    month = today.month

    if month < SEASON_START_MONTH or month > SEASON_END_MONTH:
        return {
            "instrument": instrument,
            "status": "ok",
            "season": "off-season",
            "season_dates": "Atlantic hurricane season: Jun 1 – Nov 30",
            "active_storms": [],
            "gulf_threat": "none",
            "note": "Off-season — no tropical activity considered. Re-checking June onward.",
        }

    is_peak = month in PEAK_SEASON_MONTHS

    headers = {"User-Agent": NHC_USER_AGENT, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
            r = await client.get(NHC_URL)
            r.raise_for_status()
            payload = r.json()
    except Exception as e:
        log.warning("NHC fetch failed: %s", e)
        return {
            "instrument": instrument,
            "status": "unavailable",
            "season": "active-season" if not is_peak else "peak-season",
            "status_detail": f"{type(e).__name__}: {e!r}",
            "note": "NHC API unreachable. Fall back to news search for storm headlines.",
        }

    raw_storms = payload.get("activeStorms", []) or []
    storms_out: list[dict[str, Any]] = []
    gom_threat = "none"

    for s in raw_storms:
        # NHC returns lat/lon as separate numeric fields (e.g. "latitudeNumeric", "longitudeNumeric")
        lat = s.get("latitudeNumeric")
        lon = s.get("longitudeNumeric")
        try:
            lat = float(lat) if lat is not None else None
            lon = float(lon) if lon is not None else None
        except (TypeError, ValueError):
            lat, lon = None, None

        in_gom = _is_in_gom(lat, lon)
        classification = (s.get("classification") or "").upper()
        is_organized = classification in ("TD", "TS", "HU", "STD", "STS")

        # Threat escalation rules:
        if in_gom and classification == "HU":
            gom_threat = "active"  # Hurricane in GoM
        elif in_gom and is_organized and gom_threat != "active":
            gom_threat = "active"  # Organized storm in GoM
        elif (lat is not None and lat < 25 and lon is not None and -90 <= lon <= -60
              and is_organized and gom_threat == "none"):
            # Organized storm in Caribbean / approaching GoM
            gom_threat = "watching"

        storms_out.append({
            "id": s.get("id"),
            "name": s.get("name"),
            "classification": classification,
            "classification_human": _classification_human(classification),
            "intensity": s.get("intensity"),
            "movement": s.get("movement"),
            "latitude": lat,
            "longitude": lon,
            "in_gulf_of_mexico": in_gom,
        })

    season_label = "peak-season" if is_peak else "active-season"
    if gom_threat == "active":
        note = (
            "ACTIVE storm in the Gulf of Mexico — material risk of offshore "
            "NG production shut-ins. Bullish supply catalyst until the storm clears."
        )
    elif gom_threat == "watching":
        note = (
            "Organized storm in the Caribbean / approaching the Gulf. Not a confirmed "
            "GoM threat yet; monitor track forecasts."
        )
    elif raw_storms:
        note = (
            f"{len(raw_storms)} active Atlantic storm(s), but none currently threatening "
            "the Gulf of Mexico production zone."
        )
    else:
        note = "No active named storms. Atlantic basin currently quiet."

    return {
        "instrument": instrument,
        "status": "ok",
        "season": season_label,
        "season_peak_months": "August - October",
        "active_storms": storms_out,
        "active_count": len(storms_out),
        "gulf_threat": gom_threat,
        "note": note,
    }


__all__ = ["get_tropical_outlook"]
