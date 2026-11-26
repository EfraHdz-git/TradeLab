"""Tests for get_higher_tf_summary.

Two tiers:
  1. Unit tests — no DB needed. Verify EMA, ADX, bucketing math.
  2. Live DB tests — point .env at the live DB (or via SSH tunnel), verify
     end-to-end aggregation against real HOUR candles for every TradeLab
     instrument.

Run via:  .venv/bin/python -m tests.test_higher_tf
"""

from __future__ import annotations

import sys
import traceback
from datetime import datetime, timezone

from src.tools.get_higher_tf_summary import (
    _adx,
    _aggregate_to_tf,
    _ema,
    _summarize,
)


# ─── Unit tests ──────────────────────────────────────────────────────────────

def test_ema():
    # Constant series → EMA equals the constant
    assert abs(_ema([5.0] * 100, 9) - 5.0) < 1e-6, "EMA of constant series failed"
    # Strictly ascending 1..100 → EMA9 should be in upper quintile (recent weight)
    asc = [float(x) for x in range(1, 101)]
    e = _ema(asc, 9)
    assert 88 < e < 100, f"EMA9 of 1..100 out of expected band: {e}"
    # Too-short series → 0
    assert _ema([1.0, 2.0, 3.0], 9) == 0.0
    print(f"  [OK] EMA: constant=5.0 ascending={e:.2f}")


def test_adx():
    # Flat prices → no directional movement → ADX ~ 0
    flat = [{"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0}] * 60
    adx_flat = _adx(flat, 14)
    assert adx_flat < 1.0, f"Flat ADX should be ~0, got {adx_flat}"

    # Strong uptrend → ADX should be high (> 25)
    trend = [{"open": 100.0 + i, "high": 101.0 + i, "low": 99.5 + i, "close": 100.8 + i}
             for i in range(80)]
    adx_trend = _adx(trend, 14)
    assert adx_trend > 25, f"Strong uptrend ADX should be > 25, got {adx_trend}"

    # Too-short → 0
    assert _adx(flat[:10], 14) == 0.0
    print(f"  [OK] ADX: flat={adx_flat:.2f} trending={adx_trend:.2f}")


def test_aggregation_1d():
    """1D aggregation collapses 24 hourly rows into 1 daily bar per UTC date.
    OHLC invariants: open=first open, close=last close, high=max high, low=min low."""
    base = datetime(2026, 4, 20, 0, 0, tzinfo=timezone.utc)
    rows = []
    # 2 full days of hourly candles, 24 each
    for day in range(2):
        for h in range(24):
            rows.append({
                "timestamp": base.replace(day=20 + day, hour=h),
                "open_price":  100 + day * 10 + h * 0.1,
                "high_price":  100 + day * 10 + h * 0.1 + 0.5,
                "low_price":   100 + day * 10 + h * 0.1 - 0.5,
                "close_price": 100 + day * 10 + h * 0.1 + 0.2,
                "volume": 1,
            })

    bars = _aggregate_to_tf(rows, "1D")
    assert len(bars) == 2, f"Expected 2 daily bars, got {len(bars)}"

    # First day: hours 0-23 with opens 100.0..102.3
    d0 = bars[0]
    assert abs(d0["open"] - 100.0) < 1e-6, f"day0 open {d0['open']}"
    # Last close of day 0 = 100 + 0 + 23*0.1 + 0.2 = 102.5
    assert abs(d0["close"] - 102.5) < 1e-6, f"day0 close {d0['close']}"
    # High = 100 + 23*0.1 + 0.5 = 102.8
    assert abs(d0["high"] - 102.8) < 1e-6, f"day0 high {d0['high']}"
    # Low = 100 + 0 - 0.5 = 99.5
    assert abs(d0["low"] - 99.5) < 1e-6, f"day0 low {d0['low']}"
    assert d0["volume"] == 24
    print(f"  [OK] 1D aggregation: 2 days from 48 hourly candles, OHLC invariants hold")


def test_aggregation_4h():
    """4H buckets: 00-03, 04-07, 08-11, 12-15, 16-19, 20-23. 24 hours → 6 4H bars."""
    base = datetime(2026, 4, 20, 0, 0, tzinfo=timezone.utc)
    rows = [{
        "timestamp": base.replace(hour=h),
        "open_price": 100 + h, "high_price": 100 + h, "low_price": 100 + h,
        "close_price": 100 + h, "volume": 1,
    } for h in range(24)]
    bars = _aggregate_to_tf(rows, "4H")
    assert len(bars) == 6, f"Expected 6 4H bars, got {len(bars)}"
    # Bucket 0 (hours 0-3): open should be hour-0 price = 100, close = hour-3 price = 103
    assert bars[0]["open"] == 100 and bars[0]["close"] == 103
    # Bucket 5 (hours 20-23): open=120 close=123
    assert bars[5]["open"] == 120 and bars[5]["close"] == 123
    print(f"  [OK] 4H aggregation: 6 bars from 24 hourly candles, bucket boundaries correct")


# ─── Live DB tests ───────────────────────────────────────────────────────────

INSTRUMENTS = ["NATURALGAS", "OIL_CRUDE", "US100", "US500", "GOLD", "SILVER",
               "COPPER", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD"]


def test_live_aggregation():
    from src.db import fetchall
    print()
    print("  Instrument     | 4H bars | 1D bars | 1W bars | 1D stack  | 1D ADX  | 1W stack  | 1W ADX")
    print("  ---------------+---------+---------+---------+-----------+---------+-----------+--------")
    for inst in INSTRUMENTS:
        try:
            rows = fetchall(
                "SELECT TOP (?) timestamp, open_price, high_price, low_price, close_price, volume "
                "FROM historical_candles WHERE epic = ? AND resolution = 'HOUR' "
                "ORDER BY timestamp DESC",
                (16800, inst),
            )
        except Exception as e:
            print(f"  {inst:<14} | DB error: {e}")
            continue
        if not rows:
            print(f"  {inst:<14} | no HOUR data")
            continue
        rows.reverse()
        bars_4h = _aggregate_to_tf(rows[-400:], "4H")
        bars_1d = _aggregate_to_tf(rows[-2400:], "1D")
        bars_1w = _aggregate_to_tf(rows, "1W")
        s_1d = _summarize(bars_1d)
        s_1w = _summarize(bars_1w)
        print(f"  {inst:<14} | {len(bars_4h):>7} | {len(bars_1d):>7} | {len(bars_1w):>7} | "
              f"{s_1d['ema_stack']:<9} | {s_1d.get('adx14', 0):>6.1f}  | "
              f"{s_1w['ema_stack']:<9} | {s_1w.get('adx14', 0):>6.1f}")
        # Sanity: 1D should have plenty of bars from 100 days of hourly data
        assert len(bars_1d) > 50, f"{inst}: expected > 50 daily bars, got {len(bars_1d)}"


# ─── Runner ──────────────────────────────────────────────────────────────────

def main() -> int:
    ok = True

    print("== Unit tests ==")
    for fn in (test_ema, test_adx, test_aggregation_1d, test_aggregation_4h):
        try:
            fn()
        except Exception:
            ok = False
            print(f"  [FAIL] {fn.__name__}")
            traceback.print_exc()

    print()
    print("== Live DB aggregation ==")
    try:
        test_live_aggregation()
    except Exception:
        ok = False
        print("  [FAIL] live test")
        traceback.print_exc()

    print()
    print("== %s ==" % ("ALL OK" if ok else "FAILURES"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
