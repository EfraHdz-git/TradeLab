"""Tool: get_weather_demand_forecast.

7-day temperature outlook + Heating/Cooling Degree Day (HDD/CDD) anomaly vs
30-year (1991-2020) climate normals for 8 US population-weighted demand centers.

Used by advisor + NatGasAgent + intraday analyst (NG signals only) to anchor
"is upcoming weather supportive of demand" — the dominant short/medium-term
fundamentals driver for NG.

Data source: NOAA National Weather Service public API (api.weather.gov) —
free, no key, official US government source. Rate limit is generous; we cache
the lat/lon → gridpoint resolution per city in-process so subsequent calls
only hit the gridpoints forecast endpoint.

Climate normals are hand-curated from NOAA NCEI's 1991-2020 monthly mean
temperature publications. They live in this module (one row per city, 12
months). Refresh once per decade.

NG-only by design — temperature anomalies are essentially noise for the other
instruments TradeLab trades.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timezone
from typing import Any

import httpx
from ._sdk import tool

log = logging.getLogger(__name__)

NWS_USER_AGENT = "TradeLab-Advisor/0.1 (contact: admin@codetrend.com)"
NWS_TIMEOUT_SECONDS = 15.0
NWS_MAX_ATTEMPTS = 2

# US NG demand centers, population-weighted shares (approximate, sums to 1.0).
# Monthly mean temp normals (°F, 1991-2020 from NOAA NCEI), index 0=Jan ... 11=Dec.
DEMAND_CENTERS: dict[str, dict[str, Any]] = {
    "Northeast (NYC)": {
        "lat": 40.71, "lon": -74.01, "weight": 0.18,
        "normals_f": [33.4, 35.5, 42.6, 53.0, 63.1, 71.7, 77.3, 75.8, 68.7, 57.0, 47.8, 38.4],
    },
    "Mid-Atlantic (DC)": {
        "lat": 38.91, "lon": -77.04, "weight": 0.10,
        "normals_f": [37.5, 40.4, 47.7, 57.4, 67.1, 75.7, 80.4, 78.9, 71.7, 60.0, 49.6, 41.7],
    },
    "Midwest (Chicago)": {
        "lat": 41.88, "lon": -87.63, "weight": 0.15,
        "normals_f": [26.5, 30.0, 39.5, 50.7, 61.8, 72.0, 76.7, 75.1, 67.4, 54.7, 41.6, 30.2],
    },
    "Southeast (Atlanta)": {
        "lat": 33.75, "lon": -84.39, "weight": 0.12,
        "normals_f": [44.9, 49.1, 56.5, 64.4, 72.6, 79.5, 81.6, 80.8, 75.0, 64.5, 54.4, 47.2],
    },
    "Texas (Dallas)": {
        "lat": 32.78, "lon": -96.80, "weight": 0.14,
        "normals_f": [47.4, 51.5, 59.8, 67.7, 75.6, 83.1, 86.6, 86.6, 79.7, 68.7, 58.0, 49.2],
    },
    "Gulf (Houston)": {
        "lat": 29.76, "lon": -95.37, "weight": 0.13,
        "normals_f": [53.3, 56.4, 63.6, 70.0, 77.5, 83.1, 84.9, 84.7, 80.4, 71.8, 62.4, 55.1],
    },
    "California (LA)": {
        "lat": 34.05, "lon": -118.24, "weight": 0.10,
        "normals_f": [58.6, 59.0, 60.7, 62.6, 64.6, 67.6, 70.8, 71.8, 71.0, 67.7, 62.5, 58.4],
    },
    "Pacific NW (Seattle)": {
        "lat": 47.61, "lon": -122.33, "weight": 0.08,
        "normals_f": [41.7, 43.2, 47.0, 51.6, 57.3, 62.5, 67.2, 67.7, 63.1, 54.4, 46.4, 41.6],
    },
}

# Lazy in-process cache: city name → (gridId, gridX, gridY). NWS gridpoints rarely
# change, so we look up once per process and reuse.
_grid_cache: dict[str, tuple[str, int, int]] = {}


def _c_to_f(c: float | None) -> float | None:
    if c is None:
        return None
    return c * 9.0 / 5.0 + 32.0


async def _get_gridpoint(client: httpx.AsyncClient, name: str, info: dict[str, Any]) -> tuple[str, int, int]:
    if name in _grid_cache:
        return _grid_cache[name]
    url = f"https://api.weather.gov/points/{info['lat']},{info['lon']}"
    r = await client.get(url)
    r.raise_for_status()
    props = r.json()["properties"]
    grid = (str(props["gridId"]), int(props["gridX"]), int(props["gridY"]))
    _grid_cache[name] = grid
    return grid


async def _fetch_city_forecast(
    client: httpx.AsyncClient, name: str, info: dict[str, Any], horizon_days: int,
) -> dict[str, Any]:
    """Returns {hdd, cdd, days_used, daily} for one city, or None on failure.
    Each `daily` entry: {date, high_f, low_f, mean_f, hdd, cdd}."""
    try:
        grid_id, gx, gy = await _get_gridpoint(client, name, info)
    except Exception as e:
        log.warning("gridpoint lookup failed for %s: %r", name, e)
        return {"error": f"gridpoint_lookup_failed: {type(e).__name__}"}

    url = f"https://api.weather.gov/gridpoints/{grid_id}/{gx},{gy}"
    try:
        r = await client.get(url)
        r.raise_for_status()
        props = r.json().get("properties", {})
    except Exception as e:
        log.warning("gridpoints fetch failed for %s: %r", name, e)
        return {"error": f"gridpoints_fetch_failed: {type(e).__name__}"}

    # NWS gridpoints returns max/min as separate arrays of {validTime, value} in °C.
    max_arr = props.get("maxTemperature", {}).get("values", []) or []
    min_arr = props.get("minTemperature", {}).get("values", []) or []

    # Bucket by ISO date
    highs_by_day: dict[str, float] = {}
    lows_by_day: dict[str, float] = {}
    for v in max_arr:
        ts = v.get("validTime", "")
        d = ts[:10]  # 'YYYY-MM-DD'
        highs_by_day.setdefault(d, _c_to_f(v.get("value")))
    for v in min_arr:
        ts = v.get("validTime", "")
        d = ts[:10]
        lows_by_day.setdefault(d, _c_to_f(v.get("value")))

    today = date.today()
    daily: list[dict[str, Any]] = []
    for offset in range(horizon_days):
        d = (today.replace() if offset == 0 else (today.fromordinal(today.toordinal() + offset))).isoformat()
        hi = highs_by_day.get(d)
        lo = lows_by_day.get(d)
        if hi is None or lo is None:
            continue
        mean = (hi + lo) / 2.0
        hdd = max(0.0, 65.0 - mean)
        cdd = max(0.0, mean - 65.0)
        daily.append({
            "date": d,
            "high_f": round(hi, 1),
            "low_f": round(lo, 1),
            "mean_f": round(mean, 1),
            "hdd": round(hdd, 2),
            "cdd": round(cdd, 2),
        })

    total_hdd = sum(x["hdd"] for x in daily)
    total_cdd = sum(x["cdd"] for x in daily)
    return {
        "hdd": round(total_hdd, 1),
        "cdd": round(total_cdd, 1),
        "days_used": len(daily),
        "daily": daily,
    }


def _normal_hdd_cdd_for_today(info: dict[str, Any], horizon_days: int) -> tuple[float, float]:
    """Approximate HDD/CDD per N days at this time of year, derived from monthly
    mean normals. Crosses month boundaries by linearly weighting Day's-month vs
    next-month means. Returns (normal_hdd_total, normal_cdd_total)."""
    today = date.today()
    normals = info["normals_f"]
    total_hdd = 0.0
    total_cdd = 0.0
    for offset in range(horizon_days):
        d = today.fromordinal(today.toordinal() + offset)
        mean = normals[d.month - 1]
        total_hdd += max(0.0, 65.0 - mean)
        total_cdd += max(0.0, mean - 65.0)
    return total_hdd, total_cdd


def _build_verdict(
    hdd_forecast: float, hdd_normal: float,
    cdd_forecast: float, cdd_normal: float,
    hdd_pct: float, cdd_pct: float,
) -> str:
    """Plain-english summary. Uses ABSOLUTE degree-day deltas (not %) for the bias
    because percentages explode when the normal base is small (e.g. May HDD).

    NG demand model (rough but defensible):
      - 1 HDD ≈ 1.0 effective NG-demand unit (heating is mostly direct burn)
      - 1 CDD ≈ 0.5 effective NG-demand unit (cooling is via power gen; NG covers
        ~40-50% of US power gen, so cooling translates partially)
    Net anomaly in NG-demand units = (HDD_fc - HDD_norm) + 0.5*(CDD_fc - CDD_norm)
    """
    parts: list[str] = []
    if abs(hdd_forecast - hdd_normal) >= 1.5:
        sign = "above" if hdd_pct > 0 else "below"
        if abs(hdd_pct) > 200:
            parts.append(f"heating demand sharply {sign} normal "
                         f"({hdd_forecast:.0f} HDD vs {hdd_normal:.0f} normal)")
        else:
            parts.append(f"heating demand {sign} normal by {abs(hdd_pct):.0f}% "
                         f"({hdd_forecast:.0f} vs {hdd_normal:.0f} HDD)")
    if abs(cdd_forecast - cdd_normal) >= 1.5:
        sign = "above" if cdd_pct > 0 else "below"
        if abs(cdd_pct) > 200:
            parts.append(f"cooling demand sharply {sign} normal "
                         f"({cdd_forecast:.0f} CDD vs {cdd_normal:.0f} normal)")
        else:
            parts.append(f"cooling demand {sign} normal by {abs(cdd_pct):.0f}% "
                         f"({cdd_forecast:.0f} vs {cdd_normal:.0f} CDD)")
    summary = "; ".join(parts) if parts else "demand near normal across the board"

    net_dd_anomaly = (hdd_forecast - hdd_normal) + 0.5 * (cdd_forecast - cdd_normal)
    # Thresholds in NG-demand units for a 7-day national weighted total
    if net_dd_anomaly >= 12:
        bias = " — net BULLISH for NG demand"
    elif net_dd_anomaly >= 4:
        bias = " — mildly bullish for NG demand"
    elif net_dd_anomaly <= -12:
        bias = " — net BEARISH for NG demand"
    elif net_dd_anomaly <= -4:
        bias = " — mildly bearish for NG demand"
    else:
        bias = " — no significant demand signal"

    return summary + bias


@tool(
    "get_weather_demand_forecast",
    "Return the 7-day population-weighted US heating/cooling demand outlook for natural gas. "
    "Pulls NOAA NWS forecasts for 8 demand-weighted regions (NYC, Chicago, Atlanta, Dallas, "
    "Houston, LA, Seattle, DC) and computes total HDD (heating) + CDD (cooling) anomaly vs the "
    "1991-2020 30-year climate normal. Returns daily breakdown, weighted national totals, "
    "anomaly %, and a plain-english bullish/bearish verdict. NATURALGAS only — temperature "
    "doesn't drive the other TradeLab instruments.",
    {
        "instrument": str,
        "forecast_days": int,
    },
)
async def get_weather_demand_forecast(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    if instrument not in ("NATURALGAS", "NATURALG"):
        return {
            "instrument": instrument,
            "status": "not_supported",
            "supported_instruments": ["NATURALGAS"],
            "note": "Weather demand forecast is only relevant for NG.",
        }

    horizon = max(1, min(int(args.get("forecast_days") or 7), 7))

    headers = {"User-Agent": NWS_USER_AGENT, "Accept": "application/geo+json"}
    async with httpx.AsyncClient(timeout=NWS_TIMEOUT_SECONDS, headers=headers) as client:
        # Parallelize per-city fetches; gridpoint lookup cached after first hit
        results = await asyncio.gather(
            *[_fetch_city_forecast(client, name, info, horizon)
              for name, info in DEMAND_CENTERS.items()],
            return_exceptions=True,
        )

    today_month = date.today().month
    by_region = []
    weighted_hdd = 0.0
    weighted_cdd = 0.0
    weighted_hdd_normal = 0.0
    weighted_cdd_normal = 0.0
    total_weight_used = 0.0

    for (name, info), result in zip(DEMAND_CENTERS.items(), results):
        if isinstance(result, Exception) or result.get("error"):
            err = str(result) if isinstance(result, Exception) else result["error"]
            by_region.append({
                "region": name,
                "weight": info["weight"],
                "status": "error",
                "error": err,
            })
            continue
        normal_hdd, normal_cdd = _normal_hdd_cdd_for_today(info, result["days_used"])
        anomaly_hdd_pct = ((result["hdd"] - normal_hdd) / normal_hdd * 100.0) if normal_hdd > 0.5 else None
        anomaly_cdd_pct = ((result["cdd"] - normal_cdd) / normal_cdd * 100.0) if normal_cdd > 0.5 else None
        by_region.append({
            "region": name,
            "weight": info["weight"],
            "days_used": result["days_used"],
            "next_period_hdd": result["hdd"],
            "normal_hdd_for_period": round(normal_hdd, 1),
            "hdd_anomaly_pct": round(anomaly_hdd_pct, 1) if anomaly_hdd_pct is not None else None,
            "next_period_cdd": result["cdd"],
            "normal_cdd_for_period": round(normal_cdd, 1),
            "cdd_anomaly_pct": round(anomaly_cdd_pct, 1) if anomaly_cdd_pct is not None else None,
            "daily": result["daily"],
        })
        weighted_hdd += result["hdd"] * info["weight"]
        weighted_cdd += result["cdd"] * info["weight"]
        weighted_hdd_normal += normal_hdd * info["weight"]
        weighted_cdd_normal += normal_cdd * info["weight"]
        total_weight_used += info["weight"]

    if total_weight_used <= 0:
        return {
            "instrument": instrument,
            "status": "all_regions_failed",
            "by_region": by_region,
            "note": "All NWS calls failed. Try again — the API is intermittently flaky during forecast updates.",
        }

    # Re-weight in case some regions failed (so the % is computed on the actually-used weight)
    weighted_hdd /= total_weight_used
    weighted_cdd /= total_weight_used
    weighted_hdd_normal /= total_weight_used
    weighted_cdd_normal /= total_weight_used

    hdd_pct = ((weighted_hdd - weighted_hdd_normal) / weighted_hdd_normal * 100.0) if weighted_hdd_normal > 0.5 else 0.0
    cdd_pct = ((weighted_cdd - weighted_cdd_normal) / weighted_cdd_normal * 100.0) if weighted_cdd_normal > 0.5 else 0.0

    today = date.today()
    valid_through = today.fromordinal(today.toordinal() + horizon - 1).isoformat()
    net_dd_anomaly = round((weighted_hdd - weighted_hdd_normal) + 0.5 * (weighted_cdd - weighted_cdd_normal), 1)

    return {
        "instrument": instrument,
        "status": "ok",
        "forecast_days": horizon,
        "valid_from": today.isoformat(),
        "valid_through": valid_through,
        "data_source": "NOAA NWS api.weather.gov + NCEI 1991-2020 monthly normals",
        "national_summary": {
            "weighted_hdd_forecast": round(weighted_hdd, 1),
            "weighted_hdd_normal": round(weighted_hdd_normal, 1),
            "hdd_anomaly_pct": round(hdd_pct, 1),
            "weighted_cdd_forecast": round(weighted_cdd, 1),
            "weighted_cdd_normal": round(weighted_cdd_normal, 1),
            "cdd_anomaly_pct": round(cdd_pct, 1),
            "net_demand_anomaly_dd": net_dd_anomaly,
            "net_demand_units_explained": (
                "HDD_fc-HDD_norm + 0.5*(CDD_fc-CDD_norm). +ve = more NG demand "
                "than normal, -ve = less. The 0.5 CDD weight reflects NG covering "
                "~40-50% of US power gen (cooling drives power demand, partially via NG)."
            ),
            "verdict": _build_verdict(weighted_hdd, weighted_hdd_normal,
                                      weighted_cdd, weighted_cdd_normal, hdd_pct, cdd_pct),
        },
        "by_region": by_region,
    }


__all__ = ["get_weather_demand_forecast"]
