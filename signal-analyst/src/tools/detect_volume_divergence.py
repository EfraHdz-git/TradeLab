"""Tool: detect_volume_divergence.

Find price-vs-volume peak divergences across the most recent swing highs
and swing lows. The discretionary trader's "money flow exhaustion" signal:
when price prints a new high but volume at that high is lower than the
previous high's volume, momentum is waning even though price hasn't broken.

Two patterns detected:

**Regular bearish divergence** — price makes HH, volume makes LH:
  swing high #1 at P1 with volume V1
  swing high #2 at P2 > P1 with volume V2 < V1
  Interpretation: price extending but participation falling. Often precedes
  trend stall or reversal.

**Regular bullish divergence** — price makes LL, volume makes LH:
  swing low #1 at P1 with volume V1
  swing low #2 at P2 < P1 with volume V2 < V1
  Interpretation: selling exhausting. Often precedes bounce.

**Hidden bearish divergence** — price makes LH, volume makes HH:
  swing high #1 at P1 with volume V1
  swing high #2 at P2 < P1 with volume V2 > V1
  Interpretation: downtrend pullback exhausting. Continuation signal —
  the downtrend resumes. Used to time SELL entries on LH retests.

**Hidden bullish divergence** — price makes HL, volume makes LL:
  swing low #1 at P1 with volume V1
  swing low #2 at P2 > P1 with volume V2 < V1
  Interpretation: uptrend pullback exhausting. Continuation signal —
  the uptrend resumes. Used to time BUY entries on HL retests.

Signal strength is reported as % volume drop and price gap in ATR units
so the agent can judge whether the divergence is meaningful or noise.

Reuses the existing _find_swings helper and _fetch_ohlc loader so swing
identification stays consistent with detect_swings_and_trendlines.
"""

from __future__ import annotations

from typing import Any

from ._sdk import tool

from ..db import DbUnavailable
from .detect_candle_patterns import _fetch_ohlc
from .detect_swings_and_trendlines import _find_swings
from .get_indicator_series import _obv_series


def _atr_simple(bars: list[dict[str, Any]], period: int = 14) -> float | None:
    """Mean true-range over the last `period` bars. None if not enough bars."""
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, lo, prev_c = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - lo, abs(h - prev_c), abs(lo - prev_c)))
    return sum(trs[-period:]) / period if len(trs) >= period else None


def _bar_at_index_from_latest(bars: list[dict[str, Any]], idx_from_latest: int) -> dict[str, Any] | None:
    """bars is oldest→newest; idx_from_latest 0 = bars[-1]."""
    real_idx = len(bars) - 1 - idx_from_latest
    if real_idx < 0 or real_idx >= len(bars):
        return None
    return bars[real_idx]


def _swing_volume_window(bars: list[dict[str, Any]], idx_from_latest: int, window: int = 1) -> float:
    """Return mean volume across [center - window, center + window] bars
    centered on the swing — smooths out single-bar volume noise."""
    real_idx = len(bars) - 1 - idx_from_latest
    lo = max(0, real_idx - window)
    hi = min(len(bars), real_idx + window + 1)
    vols = [bars[i]["volume"] for i in range(lo, hi) if bars[i]["volume"] > 0]
    if not vols:
        return float(bars[real_idx]["volume"] or 0)
    return sum(vols) / len(vols)


@tool(
    "detect_volume_divergence",
    "Detect price-vs-volume divergences across recent swing highs and swing lows. "
    "Returns four divergence types: REGULAR bearish (price HH, volume LH — top exhaustion), "
    "REGULAR bullish (price LL, volume LH — bottom exhaustion), HIDDEN bearish (price LH, "
    "volume HH — downtrend pullback exhausting, continuation), and HIDDEN bullish (price "
    "HL, volume LL — uptrend pullback exhausting, continuation). Regular variants are "
    "REVERSAL signals at trend ends; hidden variants are CONTINUATION signals during "
    "pullbacks inside an established trend — the textbook confirmation for HL retest BUYs "
    "and LH retest SELLs. Same four types are also computed against OBV (cumulative money "
    "flow) which is the stronger signal. Each verdict includes strength (% volume drop or "
    "rise) and price gap in ATR units so the agent can judge meaningfulness vs noise.",
    {
        "instrument": str,
        "resolution": str,        # MINUTE_15 / HOUR / HOUR_4 / DAY / WEEK
        "lookback_bars": int,     # default 80; min 30 (need room for at least 2 swings of each)
    },
)
async def detect_volume_divergence(args: dict[str, Any]) -> dict[str, Any]:
    instrument = args["instrument"]
    resolution = args["resolution"].upper()
    lookback = max(30, min(int(args.get("lookback_bars") or 80), 300))

    try:
        bars = _fetch_ohlc(instrument, resolution, lookback)
    except DbUnavailable as e:
        return {"error": f"db_unavailable: {e}", "instrument": instrument}
    except ValueError as e:
        return {"error": str(e), "instrument": instrument}

    if len(bars) < 20:
        return {
            "instrument":   instrument,
            "resolution":   resolution,
            "error":        "insufficient_bars",
            "bars_returned": len(bars),
        }

    # Swing identification — pivot lookback 2 (matches detect_swings_and_trendlines default)
    highs, lows = _find_swings(bars, lookback=2)
    if len(highs) < 2 and len(lows) < 2:
        return {
            "instrument":   instrument,
            "resolution":   resolution,
            "bars_scanned": len(bars),
            "error":        "not_enough_swings",
            "swing_highs_found": len(highs),
            "swing_lows_found":  len(lows),
        }

    atr = _atr_simple(bars, period=14) or 0.0

    # Enrich the swings with smoothed volume around the swing bar
    def _enrich(s: dict[str, Any]) -> dict[str, Any]:
        bar = _bar_at_index_from_latest(bars, s["bar_index_from_latest"])
        vol_bar = float(bar["volume"]) if bar and bar["volume"] else 0.0
        vol_smoothed = _swing_volume_window(bars, s["bar_index_from_latest"], window=1)
        return {**s, "volume_bar": round(vol_bar, 2), "volume_smoothed_3bar": round(vol_smoothed, 2)}

    highs_sorted = sorted([_enrich(h) for h in highs], key=lambda s: s["bar_index_from_latest"])
    lows_sorted  = sorted([_enrich(l) for l in lows],  key=lambda s: s["bar_index_from_latest"])

    # Compute OBV series to enrich swings with OBV-at-swing values.
    # OBV-based divergence is the strongest "money flow" signal — cumulative
    # buying/selling pressure rather than raw single-bar volume.
    obv = _obv_series(bars)

    def _obv_at(idx_from_latest: int) -> float | None:
        real_idx = len(bars) - 1 - idx_from_latest
        if real_idx < 0 or real_idx >= len(obv):
            return None
        v = obv[real_idx]
        return None if v is None else round(float(v), 2)

    for s in highs_sorted:
        s["obv_at_swing"] = _obv_at(s["bar_index_from_latest"])
    for s in lows_sorted:
        s["obv_at_swing"] = _obv_at(s["bar_index_from_latest"])

    out: dict[str, Any] = {
        "instrument":     instrument,
        "resolution":     resolution,
        "bars_scanned":   len(bars),
        "atr_14":         round(atr, 6),
        "swing_highs":    highs_sorted[:4],   # newest→oldest within 4
        "swing_lows":     lows_sorted[:4],
        "bearish_divergence": {"detected": False},
        "bullish_divergence": {"detected": False},
        "hidden_bearish_divergence": {"detected": False},
        "hidden_bullish_divergence": {"detected": False},
        "obv_bearish_divergence": {"detected": False},
        "obv_bullish_divergence": {"detected": False},
        "obv_hidden_bearish_divergence": {"detected": False},
        "obv_hidden_bullish_divergence": {"detected": False},
    }

    # Bearish: price HH, volume LH (compare newest 2 highs)
    if len(highs_sorted) >= 2:
        newer_h, older_h = highs_sorted[0], highs_sorted[1]
        price_gap = newer_h["price"] - older_h["price"]
        vol_drop = older_h["volume_smoothed_3bar"] - newer_h["volume_smoothed_3bar"]
        vol_drop_pct = (vol_drop / older_h["volume_smoothed_3bar"] * 100.0
                        if older_h["volume_smoothed_3bar"] > 0 else 0.0)
        price_gap_atr = (price_gap / atr) if atr > 0 else None
        if price_gap > 0 and vol_drop > 0:
            out["bearish_divergence"] = {
                "detected": True,
                "older_high":   {"price": older_h["price"], "bar_idx": older_h["bar_index_from_latest"],
                                 "ts": older_h.get("timestamp"), "volume": older_h["volume_smoothed_3bar"]},
                "newer_high":   {"price": newer_h["price"], "bar_idx": newer_h["bar_index_from_latest"],
                                 "ts": newer_h.get("timestamp"), "volume": newer_h["volume_smoothed_3bar"]},
                "price_gap":       round(price_gap, 6),
                "price_gap_atr":   round(price_gap_atr, 2) if price_gap_atr is not None else None,
                "volume_drop_pct": round(vol_drop_pct, 1),
                "strength":  "STRONG" if vol_drop_pct >= 30 else ("MODERATE" if vol_drop_pct >= 15 else "WEAK"),
            }
        else:
            out["bearish_divergence"] = {
                "detected": False,
                "reason": (f"newer high not above older ({newer_h['price']} vs {older_h['price']})"
                           if price_gap <= 0 else
                           f"newer-high volume not lower (newer {newer_h['volume_smoothed_3bar']:.0f} "
                           f"vs older {older_h['volume_smoothed_3bar']:.0f})"),
            }

    # Bullish: price LL, volume LH (compare newest 2 lows)
    if len(lows_sorted) >= 2:
        newer_l, older_l = lows_sorted[0], lows_sorted[1]
        price_gap = older_l["price"] - newer_l["price"]  # positive if newer is lower
        vol_drop = older_l["volume_smoothed_3bar"] - newer_l["volume_smoothed_3bar"]
        vol_drop_pct = (vol_drop / older_l["volume_smoothed_3bar"] * 100.0
                        if older_l["volume_smoothed_3bar"] > 0 else 0.0)
        price_gap_atr = (price_gap / atr) if atr > 0 else None
        if price_gap > 0 and vol_drop > 0:
            out["bullish_divergence"] = {
                "detected": True,
                "older_low":    {"price": older_l["price"], "bar_idx": older_l["bar_index_from_latest"],
                                 "ts": older_l.get("timestamp"), "volume": older_l["volume_smoothed_3bar"]},
                "newer_low":    {"price": newer_l["price"], "bar_idx": newer_l["bar_index_from_latest"],
                                 "ts": newer_l.get("timestamp"), "volume": newer_l["volume_smoothed_3bar"]},
                "price_gap":       round(price_gap, 6),
                "price_gap_atr":   round(price_gap_atr, 2) if price_gap_atr is not None else None,
                "volume_drop_pct": round(vol_drop_pct, 1),
                "strength":  "STRONG" if vol_drop_pct >= 30 else ("MODERATE" if vol_drop_pct >= 15 else "WEAK"),
            }
        else:
            out["bullish_divergence"] = {
                "detected": False,
                "reason": (f"newer low not below older ({newer_l['price']} vs {older_l['price']})"
                           if price_gap <= 0 else
                           f"newer-low volume not lower (newer {newer_l['volume_smoothed_3bar']:.0f} "
                           f"vs older {older_l['volume_smoothed_3bar']:.0f})"),
            }

    # Hidden bearish: price LH (newer high below older), volume HH (newer volume above older)
    # Signals downtrend pullback exhaustion — the LH bounce is failing on rising
    # participation, downtrend likely resumes.
    if len(highs_sorted) >= 2:
        newer_h, older_h = highs_sorted[0], highs_sorted[1]
        price_drop = older_h["price"] - newer_h["price"]  # positive if newer high is lower
        vol_rise = newer_h["volume_smoothed_3bar"] - older_h["volume_smoothed_3bar"]
        vol_rise_pct = (vol_rise / older_h["volume_smoothed_3bar"] * 100.0
                        if older_h["volume_smoothed_3bar"] > 0 else 0.0)
        price_drop_atr = (price_drop / atr) if atr > 0 else None
        if price_drop > 0 and vol_rise > 0:
            out["hidden_bearish_divergence"] = {
                "detected": True,
                "older_high":   {"price": older_h["price"], "bar_idx": older_h["bar_index_from_latest"],
                                 "ts": older_h.get("timestamp"), "volume": older_h["volume_smoothed_3bar"]},
                "newer_high":   {"price": newer_h["price"], "bar_idx": newer_h["bar_index_from_latest"],
                                 "ts": newer_h.get("timestamp"), "volume": newer_h["volume_smoothed_3bar"]},
                "price_drop":      round(price_drop, 6),
                "price_drop_atr":  round(price_drop_atr, 2) if price_drop_atr is not None else None,
                "volume_rise_pct": round(vol_rise_pct, 1),
                "strength": "STRONG" if vol_rise_pct >= 30 else ("MODERATE" if vol_rise_pct >= 15 else "WEAK"),
                "interpretation": (
                    f"Price made LH ({older_h['price']:.4f} → {newer_h['price']:.4f}) but "
                    f"volume rose ({older_h['volume_smoothed_3bar']:.0f} → "
                    f"{newer_h['volume_smoothed_3bar']:.0f}, +{vol_rise_pct:.0f}%). "
                    f"Downtrend pullback exhausting on rising sell participation — "
                    f"continuation SELL signal at the LH retest."
                ),
            }

    # Hidden bullish: price HL (newer low above older), volume LL (newer volume below older)
    # Signals uptrend pullback exhaustion — the HL is holding on falling
    # participation, uptrend likely resumes.
    if len(lows_sorted) >= 2:
        newer_l, older_l = lows_sorted[0], lows_sorted[1]
        price_rise = newer_l["price"] - older_l["price"]  # positive if newer low is higher
        vol_drop = older_l["volume_smoothed_3bar"] - newer_l["volume_smoothed_3bar"]
        vol_drop_pct = (vol_drop / older_l["volume_smoothed_3bar"] * 100.0
                        if older_l["volume_smoothed_3bar"] > 0 else 0.0)
        price_rise_atr = (price_rise / atr) if atr > 0 else None
        if price_rise > 0 and vol_drop > 0:
            out["hidden_bullish_divergence"] = {
                "detected": True,
                "older_low":    {"price": older_l["price"], "bar_idx": older_l["bar_index_from_latest"],
                                 "ts": older_l.get("timestamp"), "volume": older_l["volume_smoothed_3bar"]},
                "newer_low":    {"price": newer_l["price"], "bar_idx": newer_l["bar_index_from_latest"],
                                 "ts": newer_l.get("timestamp"), "volume": newer_l["volume_smoothed_3bar"]},
                "price_rise":      round(price_rise, 6),
                "price_rise_atr":  round(price_rise_atr, 2) if price_rise_atr is not None else None,
                "volume_drop_pct": round(vol_drop_pct, 1),
                "strength": "STRONG" if vol_drop_pct >= 30 else ("MODERATE" if vol_drop_pct >= 15 else "WEAK"),
                "interpretation": (
                    f"Price made HL ({older_l['price']:.4f} → {newer_l['price']:.4f}) but "
                    f"volume fell ({older_l['volume_smoothed_3bar']:.0f} → "
                    f"{newer_l['volume_smoothed_3bar']:.0f}, -{vol_drop_pct:.0f}%). "
                    f"Uptrend pullback exhausting on falling sell participation — "
                    f"continuation BUY signal at the HL retest."
                ),
            }

    # ─── OBV-based divergence (the "money flow" signal) ───────────────────────
    # OBV divergence is stronger than raw-volume divergence because OBV is
    # cumulative — it reflects total buying minus selling pressure up to each
    # swing, not just the volume printed on the single swing bar.
    if len(highs_sorted) >= 2:
        nh, oh = highs_sorted[0], highs_sorted[1]
        if nh.get("obv_at_swing") is not None and oh.get("obv_at_swing") is not None:
            price_gap = nh["price"] - oh["price"]
            obv_gap = nh["obv_at_swing"] - oh["obv_at_swing"]
            if price_gap > 0 and obv_gap < 0:
                out["obv_bearish_divergence"] = {
                    "detected": True,
                    "older_high": {"price": oh["price"], "obv": oh["obv_at_swing"],
                                   "bar_idx": oh["bar_index_from_latest"], "ts": oh.get("timestamp")},
                    "newer_high": {"price": nh["price"], "obv": nh["obv_at_swing"],
                                   "bar_idx": nh["bar_index_from_latest"], "ts": nh.get("timestamp")},
                    "price_gap":  round(price_gap, 6),
                    "obv_gap":    round(obv_gap, 2),
                    "interpretation": (
                        f"Price made HH ({oh['price']:.4f} → {nh['price']:.4f}) but OBV made LH "
                        f"({oh['obv_at_swing']:.0f} → {nh['obv_at_swing']:.0f}). Distribution into "
                        f"the new high — net selling pressure even as price extended."
                    ),
                }
            else:
                out["obv_bearish_divergence"] = {
                    "detected": False,
                    "reason": ("newer high not above older" if price_gap <= 0
                               else f"OBV did not make a lower high (gap {obv_gap:.0f})"),
                }

    if len(lows_sorted) >= 2:
        nl, ol = lows_sorted[0], lows_sorted[1]
        if nl.get("obv_at_swing") is not None and ol.get("obv_at_swing") is not None:
            price_gap = ol["price"] - nl["price"]  # positive if newer is lower
            obv_gap = nl["obv_at_swing"] - ol["obv_at_swing"]  # positive if newer is higher
            if price_gap > 0 and obv_gap > 0:
                out["obv_bullish_divergence"] = {
                    "detected": True,
                    "older_low": {"price": ol["price"], "obv": ol["obv_at_swing"],
                                  "bar_idx": ol["bar_index_from_latest"], "ts": ol.get("timestamp")},
                    "newer_low": {"price": nl["price"], "obv": nl["obv_at_swing"],
                                  "bar_idx": nl["bar_index_from_latest"], "ts": nl.get("timestamp")},
                    "price_gap":  round(price_gap, 6),
                    "obv_gap":    round(obv_gap, 2),
                    "interpretation": (
                        f"Price made LL ({ol['price']:.4f} → {nl['price']:.4f}) but OBV made HL "
                        f"({ol['obv_at_swing']:.0f} → {nl['obv_at_swing']:.0f}). Accumulation at "
                        f"the new low — net buying pressure absorbing the dip."
                    ),
                }
            else:
                out["obv_bullish_divergence"] = {
                    "detected": False,
                    "reason": ("newer low not below older" if price_gap <= 0
                               else f"OBV did not make a higher low (gap {obv_gap:.0f})"),
                }

    # OBV hidden bearish: price LH (newer below older), OBV HH (newer above older)
    if len(highs_sorted) >= 2:
        nh, oh = highs_sorted[0], highs_sorted[1]
        if nh.get("obv_at_swing") is not None and oh.get("obv_at_swing") is not None:
            price_drop = oh["price"] - nh["price"]  # positive if newer is lower
            obv_gap   = nh["obv_at_swing"] - oh["obv_at_swing"]  # positive if newer is higher
            if price_drop > 0 and obv_gap > 0:
                out["obv_hidden_bearish_divergence"] = {
                    "detected": True,
                    "older_high": {"price": oh["price"], "obv": oh["obv_at_swing"],
                                   "bar_idx": oh["bar_index_from_latest"], "ts": oh.get("timestamp")},
                    "newer_high": {"price": nh["price"], "obv": nh["obv_at_swing"],
                                   "bar_idx": nh["bar_index_from_latest"], "ts": nh.get("timestamp")},
                    "price_drop": round(price_drop, 6),
                    "obv_gap":    round(obv_gap, 2),
                    "interpretation": (
                        f"Price made LH ({oh['price']:.4f} → {nh['price']:.4f}) but OBV made HH "
                        f"({oh['obv_at_swing']:.0f} → {nh['obv_at_swing']:.0f}). "
                        f"Downtrend pullback exhausting on net buying — but cumulative flow still "
                        f"distributes net at the LH. Continuation SELL signal."
                    ),
                }
            else:
                out["obv_hidden_bearish_divergence"] = {
                    "detected": False,
                    "reason": ("newer high not below older" if price_drop <= 0
                               else f"OBV did not make a higher high (gap {obv_gap:.0f})"),
                }

    # OBV hidden bullish: price HL (newer above older), OBV LL (newer below older)
    if len(lows_sorted) >= 2:
        nl, ol = lows_sorted[0], lows_sorted[1]
        if nl.get("obv_at_swing") is not None and ol.get("obv_at_swing") is not None:
            price_rise = nl["price"] - ol["price"]  # positive if newer is higher
            obv_gap   = ol["obv_at_swing"] - nl["obv_at_swing"]  # positive if newer OBV is lower
            if price_rise > 0 and obv_gap > 0:
                out["obv_hidden_bullish_divergence"] = {
                    "detected": True,
                    "older_low": {"price": ol["price"], "obv": ol["obv_at_swing"],
                                  "bar_idx": ol["bar_index_from_latest"], "ts": ol.get("timestamp")},
                    "newer_low": {"price": nl["price"], "obv": nl["obv_at_swing"],
                                  "bar_idx": nl["bar_index_from_latest"], "ts": nl.get("timestamp")},
                    "price_rise": round(price_rise, 6),
                    "obv_gap":    round(obv_gap, 2),
                    "interpretation": (
                        f"Price made HL ({ol['price']:.4f} → {nl['price']:.4f}) but OBV made LL "
                        f"({ol['obv_at_swing']:.0f} → {nl['obv_at_swing']:.0f}). "
                        f"Uptrend pullback held on lighter net flow — sellers exhausting at the HL. "
                        f"Continuation BUY signal."
                    ),
                }
            else:
                out["obv_hidden_bullish_divergence"] = {
                    "detected": False,
                    "reason": ("newer low not above older" if price_rise <= 0
                               else f"OBV did not make a lower low (gap {obv_gap:.0f})"),
                }

    return out


__all__ = ["detect_volume_divergence"]
