"""Tool: get_daily_fundamentals.

Returns the most recent NG fundamentals report (uploaded by the user via the
personal advisor's PDF upload) as **structured fields only**. The full prose
commentary + the third-party outlook gauges are intentionally NOT exposed to
the intraday analyst — those are too directional and risk anchoring the
intraday agent's verdict on a multi-month thesis.

NATURALGAS only. Other instruments return `not_supported`.

What the intraday agent gets:
- production / LNG exports / power burn / supply / demand (BCF/d or BCF)
- storage level + 5-yr deviation
- forward curve months & prices
- contango spread
- TTF (international LNG) price
- report_date + age_hours

Note the staleness explicitly via `age_hours` so the agent can weigh the
data accordingly (a report from this morning is more relevant than one
from yesterday).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from ._sdk import tool

from ..services.natgas_pdf_parser import get_latest as get_latest_ng_report

log = logging.getLogger(__name__)


@tool(
    "get_daily_fundamentals",
    "Return the most recent NatGas Central daily fundamentals report (uploaded by the user "
    "via the personal advisor) as structured data: production, LNG exports, power burn, "
    "supply/demand, storage level + 5-yr deviation, forward curve, contango spread, TTF. "
    "NATURALGAS only — other instruments return 'not_supported'. The third-party outlook "
    "gauges and prose commentary are deliberately stripped — that's multi-month thesis stuff "
    "and not appropriate for intraday signal review. Use this to anchor your fundamentals view; "
    "for actionable intraday context, prefer the 'storage_vs_5yr' and 'contango_spread' fields.",
    {
        "instrument": str,
    },
)
async def get_daily_fundamentals(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    if instrument not in ("NATURALGAS", "NATURALG"):
        return {
            "instrument": instrument,
            "status": "not_supported",
            "supported_instruments": ["NATURALGAS"],
        }

    latest = get_latest_ng_report("NATURALGAS")
    if not latest:
        return {
            "instrument": instrument,
            "status": "no_report_uploaded",
            "note": (
                "No NatGas Central daily report has been uploaded yet. The user uploads these "
                "via the Advisor page in the frontend. Proceed without — your other tools cover "
                "EIA storage and news independently."
            ),
        }

    extracted = latest.get("extracted") or {}
    report_date = latest.get("report_date")
    uploaded_at = latest.get("uploaded_at")
    age_hours = None
    if uploaded_at:
        try:
            uploaded_dt = datetime.fromisoformat(uploaded_at.replace("Z", ""))
            if uploaded_dt.tzinfo is None:
                uploaded_dt = uploaded_dt.replace(tzinfo=timezone.utc)
            age_hours = round(
                (datetime.now(timezone.utc) - uploaded_dt).total_seconds() / 3600.0, 1
            )
        except Exception:
            pass

    # Whitelist exactly which structured fields we expose to the intraday agent.
    # Deliberately exclude: outlook_1_3m, outlook_6m, outlook_12m (third-party opinion).
    safe_fields = {
        "production_bcf_d":   extracted.get("production_bcf_d"),
        "lng_exports_bcf_d":  extracted.get("lng_exports_bcf_d"),
        "total_supply_bcf":   extracted.get("total_supply_bcf"),
        "total_demand_bcf":   extracted.get("total_demand_bcf"),
        "powerburn_bcf_d":    extracted.get("powerburn_bcf_d"),
        "storage_level_bcf":  extracted.get("storage_level_bcf"),
        "storage_vs_5yr_bcf": extracted.get("storage_vs_5yr_bcf"),
        "front_month_price":  extracted.get("front_month_price"),
        "front_next_spread":  extracted.get("front_next_spread"),
        "ttf_price":          extracted.get("ttf_price"),
        "forward_curve":      extracted.get("forward_curve") or [],
    }

    # Drop None values so the agent can quickly see what's available.
    safe_fields_present = {k: v for k, v in safe_fields.items() if v not in (None, [], {})}

    return {
        "instrument": instrument,
        "status": "ok",
        "source": latest.get("source"),
        "report_date": report_date,
        "uploaded_at": uploaded_at,
        "age_hours": age_hours,
        "fields_available": list(safe_fields_present.keys()),
        "data": safe_fields_present,
    }


__all__ = ["get_daily_fundamentals"]
