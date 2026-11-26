"""Tool: get_cot_report.

Returns the most recent CFTC Commitments of Traders (COT) report for the
instrument, plus week-over-week changes and a 52-week percentile of net
non-commercial positioning. Useful for spotting positioning extremes that
often precede multi-week reversals — large-spec net positioning at the 95th
percentile of the last year is a warning that "everyone is on this side."

Source: CFTC Public Reporting API (Socrata) — Legacy Combined dataset
`6dca-aqww`. No API key required, free, current data with 3-trading-day lag
(CFTC releases Friday at 3:30pm ET for data through Tuesday).

Available for: NATURALGAS, OIL_CRUDE, US100. Other instruments return a
"not_supported" status.

Why Legacy COT (not Disaggregated): Legacy provides the cleanest two-bucket
view (non-commercials = speculators, commercials = hedgers) with reliably-
populated fields across all three target instruments. Disaggregated is more
granular but inconsistently populated for some markets.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from ._sdk import tool

log = logging.getLogger(__name__)

CFTC_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
CFTC_TIMEOUT_SECONDS = 15.0
CFTC_MAX_ATTEMPTS = 2

# Instrument → exact CFTC `market_and_exchange_names` mapping.
INSTRUMENT_MARKET: dict[str, str] = {
    "NATURALGAS": "HENRY HUB - NEW YORK MERCANTILE EXCHANGE",
    "NATURALG":   "HENRY HUB - NEW YORK MERCANTILE EXCHANGE",
    "OIL_CRUDE":  "WTI FINANCIAL CRUDE OIL - NEW YORK MERCANTILE EXCHANGE",
    "US100":      "NASDAQ MINI - CHICAGO MERCANTILE EXCHANGE",
}


def _to_int(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _percentile(value: float, series: list[float]) -> float | None:
    """Percentile rank of `value` within `series`. 0..100."""
    if not series:
        return None
    ranked = sorted(series)
    n = len(ranked)
    # count of values strictly less than `value`
    below = sum(1 for x in ranked if x < value)
    equal = sum(1 for x in ranked if x == value)
    # Mid-rank (handles ties)
    rank = below + (equal / 2.0)
    return round(100.0 * rank / n, 1)


@tool(
    "get_cot_report",
    "Return the most recent CFTC Commitments of Traders (COT) report for an instrument: "
    "non-commercial (speculator) and commercial (hedger) long/short positions, week-over-week "
    "changes, open interest, and the 52-week percentile of non-commercial NET positioning. "
    "Use to spot positioning extremes that often precede reversals (e.g. specs at 95th %ile "
    "long = crowded trade). Available for NATURALGAS, OIL_CRUDE, US100 only — other instruments "
    "return 'not_supported'. Data is published weekly Friday 3:30pm ET (Tuesday-end snapshot).",
    {
        "instrument": str,
    },
)
async def get_cot_report(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    market_name = INSTRUMENT_MARKET.get(instrument)
    if market_name is None:
        return {
            "instrument": instrument,
            "status": "not_supported",
            "supported_instruments": sorted(set(INSTRUMENT_MARKET.keys())),
        }

    # Pull last 53 weeks of reports so we can compute current + 52-week percentile.
    params = [
        ("$where", f"market_and_exchange_names='{market_name}'"),
        ("$order", "report_date_as_yyyy_mm_dd DESC"),
        ("$limit", "53"),
    ]

    last_error: Exception | None = None
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=CFTC_TIMEOUT_SECONDS) as c:
        for attempt in range(1, CFTC_MAX_ATTEMPTS + 1):
            try:
                r = await c.get(CFTC_URL, params=params)
                r.raise_for_status()
                rows = r.json()
                last_error = None
                break
            except Exception as e:
                last_error = e
                log.warning("CFTC attempt %d/%d failed: %s (%r)",
                            attempt, CFTC_MAX_ATTEMPTS, type(e).__name__, e)
                if attempt < CFTC_MAX_ATTEMPTS:
                    await asyncio.sleep(1.5)

    if last_error is not None or not rows:
        return {
            "instrument": instrument,
            "market": market_name,
            "status": "unavailable",
            "status_detail": (
                f"{type(last_error).__name__}: {last_error!r}" if last_error else "no data"
            ),
            "note": (
                "CFTC public reporting API unreachable or returned no data. "
                "COT is a weekly snapshot; absence is informational, not a block reason."
            ),
        }

    latest = rows[0]
    nc_long = _to_int(latest.get("noncomm_positions_long_all"))
    nc_short = _to_int(latest.get("noncomm_positions_short_all"))
    c_long = _to_int(latest.get("comm_positions_long_all"))
    c_short = _to_int(latest.get("comm_positions_short_all"))
    oi = _to_int(latest.get("open_interest_all"))

    nc_net = (nc_long - nc_short) if (nc_long is not None and nc_short is not None) else None
    c_net = (c_long - c_short) if (c_long is not None and c_short is not None) else None

    # 52-week percentile of non-commercial net (today vs last 52 weeks)
    nc_net_history = []
    for r in rows[1:53]:  # skip current row, take 52 prior
        l = _to_int(r.get("noncomm_positions_long_all"))
        s = _to_int(r.get("noncomm_positions_short_all"))
        if l is not None and s is not None:
            nc_net_history.append(float(l - s))
    nc_net_pctile = (
        _percentile(float(nc_net), nc_net_history)
        if nc_net is not None and len(nc_net_history) >= 26  # need at least half a year
        else None
    )

    # Interpretation hints
    interpretation: list[str] = []
    if nc_net_pctile is not None:
        if nc_net_pctile >= 90:
            interpretation.append(
                f"Non-commercial NET at the {nc_net_pctile:.0f}th percentile of the last 52 weeks "
                "— extremely crowded long; reversal risk is elevated."
            )
        elif nc_net_pctile >= 75:
            interpretation.append(
                f"Non-commercial NET at the {nc_net_pctile:.0f}th percentile — heavily long, "
                "approaching crowded territory."
            )
        elif nc_net_pctile <= 10:
            interpretation.append(
                f"Non-commercial NET at the {nc_net_pctile:.0f}th percentile — extremely short positioning, "
                "contrarian bullish setup possible."
            )
        elif nc_net_pctile <= 25:
            interpretation.append(
                f"Non-commercial NET at the {nc_net_pctile:.0f}th percentile — net short, "
                "speculators leaning bearish."
            )
        else:
            interpretation.append(
                f"Non-commercial NET at the {nc_net_pctile:.0f}th percentile — neutral positioning."
            )

    return {
        "instrument": instrument,
        "market": market_name,
        "report_date": latest.get("report_date_as_yyyy_mm_dd", "")[:10],
        "open_interest": oi,
        "non_commercial": {
            "long": nc_long,
            "short": nc_short,
            "net": nc_net,
            "wow_change_long": _to_int(latest.get("change_in_noncomm_long_all")),
            "wow_change_short": _to_int(latest.get("change_in_noncomm_short_all")),
        },
        "commercial": {
            "long": c_long,
            "short": c_short,
            "net": c_net,
            "wow_change_long": _to_int(latest.get("change_in_comm_long_all")),
            "wow_change_short": _to_int(latest.get("change_in_comm_short_all")),
        },
        "non_commercial_net_52w_percentile": nc_net_pctile,
        "history_weeks_used": len(nc_net_history),
        "interpretation": interpretation,
    }


__all__ = ["get_cot_report"]
