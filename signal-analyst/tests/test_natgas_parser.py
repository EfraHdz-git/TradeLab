"""Offline tests for natgas_central parsing functions.

Test data mirrors exactly what was observed on the live report. If natgascentral
changes their DOM, these tests stay green (they don't hit the network) but the
live scrape would fail — detect that separately via integration monitoring.
"""

from __future__ import annotations

from src.tools.natgas_central_daily_digest import (
    _kv_from_stats,
    _parse_card,
    _parse_outlook_from_commentary,
)


def test_card_down_with_minus_pct() -> None:
    card = _parse_card("Production (Initial) 107.1 BCF/d Final: 107.4 ▼ 0.30 (-0.3%)")
    assert card["label"] == "Production (Initial)"
    assert card["value"] == 107.1
    assert card["unit"] == "BCF/d"
    assert card["change_pct"] == -0.3
    assert card["change_abs"] == -0.3


def test_card_up_with_plus_pct() -> None:
    card = _parse_card("LNG Exports 19.1 BCF/d Yesterday: 19.0 ▲ 0.10 (+0.5%)")
    assert card["label"] == "LNG Exports"
    assert card["value"] == 19.1
    assert card["change_pct"] == 0.5
    # Up arrow, change_abs should be positive
    assert card["change_abs"] is not None and card["change_abs"] > 0


def test_kv_respects_multiword_label() -> None:
    stats = [
        "TOTAL FORECAST CHANGE +778 BCF",
        "5-YR AVG CHANGE +669 BCF",
        "NET CHANGE VS 5-YR +109 BCF",
        "WEEKS FORECAST 8",
    ]
    out = _kv_from_stats(stats)
    assert out == {
        "TOTAL FORECAST CHANGE": "+778 BCF",
        "5-YR AVG CHANGE": "+669 BCF",
        "NET CHANGE VS 5-YR": "+109 BCF",
        "WEEKS FORECAST": "8",
    }


def test_kv_n_day_label_not_split() -> None:
    # Both single-digit N-DAY (7-DAY) and two-digit (14-DAY) must stay attached to label
    stats = [
        "SUPPLY 7-DAY PROJ 111.1 BCF",
        "SUPPLY 14-DAY PROJ 111.0 BCF",
        "SUPPLY TREND -0.03 BCF/day",
        "SUPPLY CONFIDENCE high",
    ]
    out = _kv_from_stats(stats)
    assert out == {
        "SUPPLY 7-DAY PROJ": "111.1 BCF",
        "SUPPLY 14-DAY PROJ": "111.0 BCF",
        "SUPPLY TREND": "-0.03 BCF/day",
        "SUPPLY CONFIDENCE": "high",
    }


def test_kv_dollar_prefix_and_curve_keyword() -> None:
    stats = [
        "FRONT MONTH $2.738",
        "DAY CHANGE +1.5%",
        "CURVE STRUCTURE CONTANGO",
        "ROLL DATE 2026-04-27 4 days",
    ]
    out = _kv_from_stats(stats)
    assert out == {
        "FRONT MONTH": "$2.738",
        "DAY CHANGE": "+1.5%",
        "CURVE STRUCTURE": "CONTANGO",
        "ROLL DATE": "2026-04-27 4 days",
    }


def test_kv_bare_integer_with_percent() -> None:
    out = _kv_from_stats(["PERCENTILE 4%", "CAPACITY UTIL 95%"])
    assert out == {"PERCENTILE": "4%", "CAPACITY UTIL": "95%"}


def test_outlook_parses_three_horizons() -> None:
    # Trimmed-down sample matching the observed live format
    text = (
        "Market Commentary & Outlook "
        "Tightening near-term trims prompt bearishness; summer bull case strengthens. "
        "Next 1-3 Months "
        "Bear Neutral Bull "
        "BEARISH 50% confidence "
        "EIA weekly injection stack still above 5-yr avg. "
        "Next 6 Months "
        "Bear Neutral Bull "
        "BULLISH 66% confidence "
        "Forward strip pays up for summer. "
        "Next 12 Months "
        "Bear Neutral Bull "
        "BEARISH 55% confidence "
        "El Niño Watch officially issued. "
    )
    out = _parse_outlook_from_commentary(text)
    assert "horizons" in out
    h = out["horizons"]
    assert h["1_3_months"]["bias"] == "BEARISH"
    assert h["1_3_months"]["confidence"] == 0.5
    assert h["6_months"]["bias"] == "BULLISH"
    assert h["6_months"]["confidence"] == 0.66
    assert h["12_months"]["bias"] == "BEARISH"
    assert h["12_months"]["confidence"] == 0.55
    assert "EIA weekly injection stack" in h["1_3_months"]["body"]
    assert "Forward strip" in h["6_months"]["body"]
