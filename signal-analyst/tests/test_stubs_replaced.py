"""Tests for the two newly-real tools: get_indicator_series + get_market_session.

Unit tests for all math, plus a live DB test that computes a real RSI14 series
on NATURALGAS 1H and sanity-checks the shape of the output.
"""

from __future__ import annotations

import sys
import traceback
from datetime import datetime, timezone

from src.tools.get_indicator_series import (
    _bollinger_series, _compute, _ema_series, _fetch_bars, _macd_series,
    _rsi_series, _atr_series, _adx_series,
)
from src.tools.get_market_session import (
    _energy_daily_break, _is_open, _minutes_to_next_close,
    _session_phase, _weekend_close,
)


# ═════════════════════════════════════════════════════════════════════════════
# get_indicator_series — unit tests
# ═════════════════════════════════════════════════════════════════════════════

def test_ema_series():
    # Constant series → EMA converges to the constant, values from index (period-1)
    series = _ema_series([5.0] * 100, 9)
    assert series[0] is None and series[7] is None, "EMA before period should be None"
    assert series[8] == 5.0, f"EMA seed at index 8 should be 5.0, got {series[8]}"
    assert abs(series[-1] - 5.0) < 1e-9
    print(f"  [OK] EMA series: constant → stable, first value at index 8")


def test_rsi_series():
    # Straight up = RSI should be 100 (only gains, no losses)
    rising = [100.0 + i for i in range(30)]
    rsi = _rsi_series(rising, 14)
    assert rsi[13] is None and rsi[14] == 100.0
    assert rsi[-1] == 100.0
    # Straight down = RSI should be 0
    falling = [100.0 - i for i in range(30)]
    rsi = _rsi_series(falling, 14)
    assert rsi[14] == 0.0
    # Oscillating = RSI should land near 50
    osc = [100.0 + (1 if i % 2 == 0 else -1) for i in range(30)]
    rsi = _rsi_series(osc, 14)
    assert 40 < rsi[-1] < 60, f"Oscillating RSI should be ~50, got {rsi[-1]}"
    print(f"  [OK] RSI series: rising=100 falling=0 oscillating={rsi[-1]:.1f}")


def test_atr_series():
    bars = [{"high": 101.0 + i, "low": 99.0 + i, "close": 100.0 + i} for i in range(30)]
    atr = _atr_series(bars, 14)
    assert atr[13] is None
    assert atr[14] is not None and atr[14] > 0
    print(f"  [OK] ATR series: stabilizes at index 14, value={atr[-1]:.3f}")


def test_adx_series():
    # Strong uptrend bars → ADX eventually exceeds 25 (trending)
    bars = [{"high": 101.0 + i, "low": 99.5 + i, "close": 100.8 + i} for i in range(80)]
    adx = _adx_series(bars, 14)
    non_null = [x for x in adx if x is not None]
    assert len(non_null) > 20, f"expected > 20 non-null ADX values, got {len(non_null)}"
    assert non_null[-1] > 20, f"trending series should have ADX > 20, got {non_null[-1]}"
    print(f"  [OK] ADX series: {len(non_null)} non-null values, trending ADX={non_null[-1]:.1f}")


def test_macd_and_bollinger():
    closes = [100.0 + 5 * ((i // 10) % 2) + i * 0.01 for i in range(60)]
    macd, sig, hist = _macd_series(closes)
    # Need at least 26 + 9 bars for all three to be non-None
    assert macd[-1] is not None and sig[-1] is not None and hist[-1] is not None
    upper, mid, lower = _bollinger_series(closes)
    # At the tail, upper > mid > lower
    assert upper[-1] > mid[-1] > lower[-1]
    print(f"  [OK] MACD/BB: macd={macd[-1]:.3f} sig={sig[-1]:.3f} hist={hist[-1]:.3f} | "
          f"BB upper={upper[-1]:.2f} mid={mid[-1]:.2f} lower={lower[-1]:.2f}")


def test_compute_dispatch():
    closes = [100.0 + i * 0.1 for i in range(60)]
    bars = [{"high": c + 0.5, "low": c - 0.5, "close": c} for c in closes]
    # Every supported indicator should return an array of the same length
    for ind in ("EMA9", "EMA21", "EMA50", "RSI14", "ATR14", "ADX14",
                "MACD", "MACD_SIGNAL", "MACD_HIST", "BB_UPPER", "BB_MID", "BB_LOWER"):
        out = _compute(ind, bars)
        assert len(out) == len(bars), f"{ind}: length mismatch"
    print(f"  [OK] _compute dispatches all 12 indicators correctly")


# ═════════════════════════════════════════════════════════════════════════════
# get_indicator_series — live DB test
# ═════════════════════════════════════════════════════════════════════════════

def test_live_indicator():
    """Fetch 1H bars for NATURALGAS and compute RSI14 + EMA50 tail."""
    bars = _fetch_bars("NATURALGAS", "HOUR", 100)
    assert len(bars) >= 60, f"expected >= 60 NG HOUR bars, got {len(bars)}"
    rsi = _compute("RSI14", bars)
    ema50 = _compute("EMA50", bars)
    # Last 5 bars should have real (non-None) values
    last5_rsi = [x for x in rsi[-5:] if x is not None]
    last5_ema = [x for x in ema50[-5:] if x is not None]
    assert len(last5_rsi) == 5, "last 5 RSI values should all be non-None"
    assert len(last5_ema) == 5, "last 5 EMA50 values should all be non-None"
    assert all(0 <= v <= 100 for v in last5_rsi), "RSI must be in [0,100]"
    print(f"  [OK] Live: NG 1H last 5 RSI={[round(v,1) for v in last5_rsi]} EMA50={[round(v,3) for v in last5_ema]}")


# ═════════════════════════════════════════════════════════════════════════════
# get_market_session — unit tests (pure, no clock needed)
# ═════════════════════════════════════════════════════════════════════════════

UTC = timezone.utc


def test_weekend():
    # Saturday always closed
    assert _weekend_close(datetime(2026, 4, 25, 12, 0, tzinfo=UTC)) is True  # Sat
    # Friday 21:59 UTC still open, 22:00+ closed
    assert _weekend_close(datetime(2026, 4, 24, 21, 59, tzinfo=UTC)) is False
    assert _weekend_close(datetime(2026, 4, 24, 22, 0, tzinfo=UTC)) is True
    # Sunday 21:59 UTC closed, 22:00+ open
    assert _weekend_close(datetime(2026, 4, 26, 21, 59, tzinfo=UTC)) is True
    assert _weekend_close(datetime(2026, 4, 26, 22, 0, tzinfo=UTC)) is False
    print(f"  [OK] Weekend boundaries: Fri22, Sat, Sun22")


def test_energy_break():
    # Mon-Thu 22:00-23:00 UTC → break
    tue_10 = datetime(2026, 4, 21, 10, 0, tzinfo=UTC)
    tue_22 = datetime(2026, 4, 21, 22, 30, tzinfo=UTC)
    assert _energy_daily_break(tue_10) is False
    assert _energy_daily_break(tue_22) is True
    # Non-energy is not affected by this helper (caller gates it)
    print(f"  [OK] Energy daily break: Tue 10:00=no, Tue 22:30=yes")


def test_session_phase():
    assert _session_phase(datetime(2026, 4, 22, 3, 0, tzinfo=UTC)) == "asian"
    assert _session_phase(datetime(2026, 4, 22, 9, 0, tzinfo=UTC)) == "london"
    assert _session_phase(datetime(2026, 4, 22, 14, 0, tzinfo=UTC)) == "london_ny_overlap"
    assert _session_phase(datetime(2026, 4, 22, 18, 0, tzinfo=UTC)) == "ny"
    assert _session_phase(datetime(2026, 4, 22, 23, 0, tzinfo=UTC)) == "after_hours"
    print(f"  [OK] Session phases: 03h=asian 09h=london 14h=overlap 18h=ny 23h=after")


def test_is_open():
    tue_10 = datetime(2026, 4, 21, 10, 0, tzinfo=UTC)
    tue_22 = datetime(2026, 4, 21, 22, 30, tzinfo=UTC)
    sat = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    # FX pair always open Mon-Thu daytime
    assert _is_open("EURUSD", tue_10) is True
    # Energy closed during daily break
    assert _is_open("NATURALGAS", tue_22) is False
    assert _is_open("EURUSD", tue_22) is True  # non-energy keeps running
    # Saturday closed for everyone
    assert _is_open("NATURALGAS", sat) is False
    assert _is_open("EURUSD", sat) is False
    print(f"  [OK] is_open: Tue 10:00 open, Tue 22:30 NG closed / EUR open, Sat closed")


def test_minutes_to_close():
    # Friday at 15:00 UTC → 7 hours to Fri 22:00 close = 420 min
    fri_15 = datetime(2026, 4, 24, 15, 0, tzinfo=UTC)
    mtc = _minutes_to_next_close("EURUSD", fri_15)
    assert 419 <= mtc <= 421, f"Fri 15:00 → expected ~420 min, got {mtc}"
    # Friday at 21:45 UTC → 15 min to close (is_near_close should trigger)
    fri_near = datetime(2026, 4, 24, 21, 45, tzinfo=UTC)
    mtc = _minutes_to_next_close("EURUSD", fri_near)
    assert 14 <= mtc <= 15
    print(f"  [OK] minutes_to_close: Fri 15:00={mtc} Fri 21:45={mtc}")


# ─── Runner ──────────────────────────────────────────────────────────────────

def main() -> int:
    ok = True
    unit_tests = [
        test_ema_series, test_rsi_series, test_atr_series, test_adx_series,
        test_macd_and_bollinger, test_compute_dispatch,
        test_weekend, test_energy_break, test_session_phase, test_is_open, test_minutes_to_close,
    ]

    print("== Unit tests ==")
    for fn in unit_tests:
        try:
            fn()
        except Exception:
            ok = False
            print(f"  [FAIL] {fn.__name__}")
            traceback.print_exc()

    print()
    print("== Live DB test ==")
    try:
        test_live_indicator()
    except Exception:
        ok = False
        print("  [FAIL] test_live_indicator")
        traceback.print_exc()

    print()
    print("== %s ==" % ("ALL OK" if ok else "FAILURES"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
