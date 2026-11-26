"""
Event Entry Prediction Service
Inference engine for GASBERT (Natural Gas), USOII (US100), LOI (OIL_CRUDE),
GOI (GOLD), SILVIO (SILVER), RUS (EURUSD), QUINI (US500), LIBRA (GBPUSD),
COOP (COPPER), YENI (USDJPY), and DUS (AUDUSD) event-entry models.

GASBERT: Dual-event hybrid — MOMENTUM_EXPANSION (classifier) + SWEEP_RECLAIM (dual gate)
USOII:  Global event classifier — 8 event types, single XGBoost classifier
LOI:    Global event classifier with commodity features — 8 event types, single XGBoost classifier
QUINI:  Global event classifier — US500 index with index timing features
LIBRA:  Global event classifier — GBPUSD FX (reuses EURUSD FX features)
COOP:   Global event classifier — COPPER commodity with LME timing features
YENI:   Global event classifier — USDJPY FX (reuses EURUSD FX features)
DUS:    Global event classifier — AUDUSD FX (reuses EURUSD FX features)
"""
import os
import json
import logging
import time
import numpy as np
import pandas as pd
import pyodbc
import xgboost as xgb

import calendar

from app.config import Config

logger = logging.getLogger(__name__)

# ─── constants ───────────────────────────────────────────────────────────────
WARMUP = 50
CANDLE_FETCH_LIMIT = 200  # fetch last 200 H1 candles


# ═══════════════════════════════════════════════════════════════════════════════
# INDICATOR FUNCTIONS  (match IndicatorService.cs)
# ═══════════════════════════════════════════════════════════════════════════════

def ema(data, period):
    out = np.full(len(data), np.nan)
    k = 2.0 / (period + 1)
    out[period - 1] = np.mean(data[:period])
    for i in range(period, len(data)):
        out[i] = data[i] * k + out[i - 1] * (1 - k)
    return out


def rsi(close, period=14):
    out = np.full(len(close), np.nan)
    deltas = np.diff(close)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    if avg_loss == 0:
        out[period] = 100.0
    else:
        out[period] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period, len(deltas)):
        g = gains[i]
        l = losses[i]
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        if avg_loss == 0:
            out[i + 1] = 100.0
        else:
            out[i + 1] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def atr(high, low, close, period=14):
    out = np.full(len(close), np.nan)
    tr = np.zeros(len(close))
    tr[0] = high[0] - low[0]
    for i in range(1, len(close)):
        tr[i] = max(high[i] - low[i],
                     abs(high[i] - close[i - 1]),
                     abs(low[i] - close[i - 1]))
    out[period] = np.mean(tr[1:period + 1])
    for i in range(period + 1, len(close)):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def adx(high, low, close, period=14):
    n = len(close)
    out_adx = np.full(n, np.nan)
    out_plus_di = np.full(n, np.nan)
    out_minus_di = np.full(n, np.nan)
    tr = np.zeros(n)
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)
    for i in range(1, n):
        tr[i] = max(high[i] - low[i],
                     abs(high[i] - close[i - 1]),
                     abs(low[i] - close[i - 1]))
        up = high[i] - high[i - 1]
        down = low[i - 1] - low[i]
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0
    sm_tr = np.mean(tr[1:period + 1])
    sm_pdm = np.mean(plus_dm[1:period + 1])
    sm_mdm = np.mean(minus_dm[1:period + 1])
    dx_vals = []
    for i in range(period, n):
        if i > period:
            sm_tr = (sm_tr * (period - 1) + tr[i]) / period
            sm_pdm = (sm_pdm * (period - 1) + plus_dm[i]) / period
            sm_mdm = (sm_mdm * (period - 1) + minus_dm[i]) / period
        if sm_tr > 0:
            pdi = (sm_pdm / sm_tr) * 100
            mdi = (sm_mdm / sm_tr) * 100
        else:
            pdi = mdi = 0.0
        out_plus_di[i] = pdi
        out_minus_di[i] = mdi
        if (pdi + mdi) > 0:
            dx = abs(pdi - mdi) / (pdi + mdi) * 100
        else:
            dx = 0.0
        dx_vals.append(dx)
        if len(dx_vals) == period:
            out_adx[i] = np.mean(dx_vals)
        elif len(dx_vals) > period:
            out_adx[i] = (out_adx[i - 1] * (period - 1) + dx) / period
    return out_adx, out_plus_di, out_minus_di


def bollinger(close, period=20, mult=2.0):
    n = len(close)
    upper = np.full(n, np.nan)
    middle = np.full(n, np.nan)
    lower = np.full(n, np.nan)
    width = np.full(n, np.nan)
    for i in range(period - 1, n):
        window = close[i - period + 1:i + 1]
        sma = np.mean(window)
        std = np.std(window, ddof=0)
        middle[i] = sma
        upper[i] = sma + mult * std
        lower[i] = sma - mult * std
        width[i] = upper[i] - lower[i]
    return upper, middle, lower, width


def macd_calc(close, fast=12, slow=26, signal=9):
    ema_fast = ema(close, fast)
    ema_slow = ema(close, slow)
    macd_line = ema_fast - ema_slow
    start = slow - 1
    valid_macd = macd_line[start:]
    signal_line = np.full(len(valid_macd), np.nan)
    k = 2.0 / (signal + 1)
    signal_line[signal - 1] = np.mean(valid_macd[:signal])
    for i in range(signal, len(valid_macd)):
        if np.isnan(valid_macd[i]):
            continue
        signal_line[i] = valid_macd[i] * k + signal_line[i - 1] * (1 - k)
    out_macd = np.full(len(close), np.nan)
    out_signal = np.full(len(close), np.nan)
    out_hist = np.full(len(close), np.nan)
    out_macd[start:] = valid_macd
    out_signal[start:] = signal_line
    out_hist[start:] = valid_macd - signal_line
    return out_macd, out_signal, out_hist


def volume_sma(volume, period=20):
    out = np.full(len(volume), np.nan)
    for i in range(period - 1, len(volume)):
        out[i] = np.mean(volume[i - period + 1:i + 1])
    return out


# ═══════════════════════════════════════════════════════════════════════════════
# STRUCTURE COMPUTATION
# ═══════════════════════════════════════════════════════════════════════════════

def compute_structure(hi, lo, cl, op, ts_arr, N):
    """Compute swing highs/lows, range, BOS, sessions."""

    # --- Swing highs/lows (5-bar fractal, confirmed 2 bars after) ---
    last_swing_high_price = np.full(N, np.nan)
    last_swing_high_idx = np.full(N, -1, dtype=np.int64)
    prev_swing_high_price = np.full(N, np.nan)
    last_swing_low_price = np.full(N, np.nan)
    last_swing_low_idx = np.full(N, -1, dtype=np.int64)
    prev_swing_low_price = np.full(N, np.nan)

    cur_sh_price, cur_sh_idx, prev_sh_price = np.nan, -1, np.nan
    cur_sl_price, cur_sl_idx, prev_sl_price = np.nan, -1, np.nan

    for i in range(4, N):
        j = i - 2
        if (hi[j] > hi[j - 1] and hi[j] > hi[j - 2] and
                hi[j] > hi[j + 1] and hi[j] > hi[j + 2]):
            prev_sh_price = cur_sh_price
            cur_sh_price = hi[j]
            cur_sh_idx = j
        if (lo[j] < lo[j - 1] and lo[j] < lo[j - 2] and
                lo[j] < lo[j + 1] and lo[j] < lo[j + 2]):
            prev_sl_price = cur_sl_price
            cur_sl_price = lo[j]
            cur_sl_idx = j
        last_swing_high_price[i] = cur_sh_price
        last_swing_high_idx[i] = cur_sh_idx
        prev_swing_high_price[i] = prev_sh_price
        last_swing_low_price[i] = cur_sl_price
        last_swing_low_idx[i] = cur_sl_idx
        prev_swing_low_price[i] = prev_sl_price

    # --- Range detection ---
    in_range = np.zeros(N, dtype=bool)
    range_high = np.full(N, np.nan)
    range_low = np.full(N, np.nan)
    consec_in_range = 0
    for i in range(WARMUP, N):
        sh = last_swing_high_price[i]
        sl = last_swing_low_price[i]
        if np.isnan(sh) or np.isnan(sl) or sh <= sl:
            consec_in_range = 0
            continue
        if sl <= cl[i] <= sh:
            consec_in_range += 1
        else:
            consec_in_range = 0
        if consec_in_range >= 5:
            in_range[i] = True
            range_high[i] = sh
            range_low[i] = sl

    # --- BOS ---
    bos_long = np.zeros(N, dtype=bool)
    bos_short = np.zeros(N, dtype=bool)
    for i in range(WARMUP + 1, N):
        sh = last_swing_high_price[i]
        sl = last_swing_low_price[i]
        if not np.isnan(sh) and cl[i] > sh and cl[i - 1] <= sh:
            bos_long[i] = True
        if not np.isnan(sl) and cl[i] < sl and cl[i - 1] >= sl:
            bos_short[i] = True

    # --- Session tracking ---
    timestamps_pd = pd.to_datetime(ts_arr)
    hours = timestamps_pd.hour
    session_id = np.zeros(N, dtype=np.int8)
    for i in range(N):
        h = hours[i]
        if 0 <= h <= 7:
            session_id[i] = 0  # Asia
        elif 8 <= h <= 12:
            session_id[i] = 1  # London
        else:
            session_id[i] = 2  # NY

    session_open = np.full(N, np.nan)
    session_high = np.full(N, np.nan)
    session_low = np.full(N, np.nan)
    daily_open = np.full(N, np.nan)
    cur_sess = -1
    cur_sess_open, cur_sess_high, cur_sess_low = np.nan, -np.inf, np.inf
    cur_daily_open, cur_day = np.nan, -1

    for i in range(N):
        dt = pd.Timestamp(ts_arr[i])
        day = dt.day
        if day != cur_day:
            cur_day = day
            cur_daily_open = op[i]
        daily_open[i] = cur_daily_open
        sid = session_id[i]
        if sid != cur_sess:
            cur_sess = sid
            cur_sess_open = op[i]
            cur_sess_high = hi[i]
            cur_sess_low = lo[i]
        else:
            cur_sess_high = max(cur_sess_high, hi[i])
            cur_sess_low = min(cur_sess_low, lo[i])
        session_open[i] = cur_sess_open
        session_high[i] = cur_sess_high
        session_low[i] = cur_sess_low

    return {
        'last_swing_high_price': last_swing_high_price,
        'last_swing_high_idx': last_swing_high_idx,
        'prev_swing_high_price': prev_swing_high_price,
        'last_swing_low_price': last_swing_low_price,
        'last_swing_low_idx': last_swing_low_idx,
        'prev_swing_low_price': prev_swing_low_price,
        'in_range': in_range,
        'range_high': range_high,
        'range_low': range_low,
        'bos_long': bos_long,
        'bos_short': bos_short,
        'session_id': session_id,
        'session_open': session_open,
        'session_high': session_high,
        'session_low': session_low,
        'daily_open': daily_open,
        'hours': hours,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# COMMODITY-SPECIFIC PRE-COMPUTATION  (NG only)
# ═══════════════════════════════════════════════════════════════════════════════

def compute_commodity_features_ng(hi, lo, cl, ts_arr, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute NG-specific features: volatility regime, seasonality, etc."""

    # ATR expansion vs rolling 50-bar SMA
    atr_sma50 = np.full(N, np.nan)
    atr_percentile_50 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_sma50[i] = np.mean(valid)
            atr_percentile_50[i] = np.mean(valid <= atr14[i])

    # Volatility clustering
    vol_cluster_high = np.zeros(N, dtype=np.int32)
    vol_cluster_low = np.zeros(N, dtype=np.int32)
    for i in range(WARMUP, N):
        if np.isnan(atr14[i]) or atr14[i] <= 0:
            continue
        candle_r = hi[i] - lo[i]
        if candle_r > 1.2 * atr14[i]:
            vol_cluster_high[i] = vol_cluster_high[i - 1] + 1 if i > 0 else 1
        if candle_r < 0.6 * atr14[i]:
            vol_cluster_low[i] = vol_cluster_low[i - 1] + 1 if i > 0 else 1

    # BB squeeze
    bb_width_sma50 = np.full(N, np.nan)
    bb_squeeze = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_sma50[i] = np.mean(valid)
    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_sma50[i]) and bb_width_sma50[i] > 0:
            if bb_width[i] < 0.8 * bb_width_sma50[i]:
                bb_squeeze[i] = bb_squeeze[i - 1] + 1 if i > 0 else 1

    # Narrow range streaks
    narrow_range_streak = np.zeros(N, dtype=np.int32)
    for i in range(WARMUP + 20, N):
        median_range = np.median([hi[j] - lo[j] for j in range(i - 19, i + 1)])
        cur_range = hi[i] - lo[i]
        if median_range > 0 and cur_range < 0.7 * median_range:
            narrow_range_streak[i] = narrow_range_streak[i - 1] + 1 if i > 0 else 1

    # Trend persistence
    consec_up = np.zeros(N, dtype=np.int32)
    consec_down = np.zeros(N, dtype=np.int32)
    for i in range(1, N):
        if cl[i] > cl[i - 1]:
            consec_up[i] = consec_up[i - 1] + 1
        if cl[i] < cl[i - 1]:
            consec_down[i] = consec_down[i - 1] + 1

    # Linear regression slope (24h and 48h)
    lr_slope_24 = np.full(N, np.nan)
    lr_slope_48 = np.full(N, np.nan)
    for i in range(47, N):
        if i >= 23:
            y_24 = cl[i - 23:i + 1]
            x_24 = np.arange(24, dtype=np.float64)
            mx = x_24.mean()
            my = y_24.mean()
            denom = np.sum((x_24 - mx) ** 2)
            if denom > 0 and atr14[i] > 0 and not np.isnan(atr14[i]):
                lr_slope_24[i] = np.sum((x_24 - mx) * (y_24 - my)) / denom / atr14[i]
        y_48 = cl[i - 47:i + 1]
        x_48 = np.arange(48, dtype=np.float64)
        mx = x_48.mean()
        my = y_48.mean()
        denom = np.sum((x_48 - mx) ** 2)
        if denom > 0 and atr14[i] > 0 and not np.isnan(atr14[i]):
            lr_slope_48[i] = np.sum((x_48 - mx) * (y_48 - my)) / denom / atr14[i]

    # DI ratio
    di_ratio = np.full(N, np.nan)
    for i in range(WARMUP, N):
        if not np.isnan(plus_di14[i]) and not np.isnan(minus_di14[i]) and minus_di14[i] > 0:
            di_ratio[i] = plus_di14[i] / minus_di14[i]
        elif not np.isnan(plus_di14[i]) and not np.isnan(minus_di14[i]):
            di_ratio[i] = 2.0 if plus_di14[i] > 0 else 1.0

    # NG seasonality
    timestamps_pd = pd.to_datetime(ts_arr)
    months = timestamps_pd.month
    is_heating_season = np.isin(months, [10, 11, 12, 1, 2, 3]).astype(np.int32)
    day_of_weeks = timestamps_pd.dayofweek
    hours_arr = timestamps_pd.hour
    is_thursday = (day_of_weeks == 3).astype(np.int32)

    hours_since_report = np.full(N, np.nan)
    last_report_idx = -1
    for i in range(N):
        if day_of_weeks[i] == 3 and hours_arr[i] == 15:
            last_report_idx = i
        if last_report_idx >= 0:
            hours_since_report[i] = float(i - last_report_idx)

    is_report_window = np.zeros(N, dtype=np.int32)
    for i in range(N):
        if day_of_weeks[i] == 3 and 14 <= hours_arr[i] <= 17:
            is_report_window[i] = 1

    # Realized volatility
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = (cl[i] - cl[i - 1]) / cl[i - 1]
    realized_vol_20 = np.full(N, np.nan)
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])
    vol_of_vol_20 = np.full(N, np.nan)
    for i in range(39, N):
        window = realized_vol_20[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol_20[i] = np.std(valid)

    return {
        'atr_sma50': atr_sma50,
        'atr_percentile_50': atr_percentile_50,
        'vol_cluster_high': vol_cluster_high,
        'vol_cluster_low': vol_cluster_low,
        'bb_width_sma50': bb_width_sma50,
        'bb_squeeze': bb_squeeze,
        'narrow_range_streak': narrow_range_streak,
        'consec_up': consec_up,
        'consec_down': consec_down,
        'lr_slope_24': lr_slope_24,
        'lr_slope_48': lr_slope_48,
        'di_ratio': di_ratio,
        'is_heating_season': is_heating_season,
        'is_thursday': is_thursday,
        'hours_since_report': hours_since_report,
        'is_report_window': is_report_window,
        'realized_vol_20': realized_vol_20,
        'vol_of_vol_20': vol_of_vol_20,
    }


def compute_commodity_features_oil_crude(hi, lo, cl, ts_arr, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute OIL_CRUDE-specific commodity features for LOI model."""

    # --- Realized Volatility (5-bar and 20-bar) ---
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = np.log(cl[i] / cl[i - 1])

    realized_vol_5 = np.full(N, np.nan)
    realized_vol_20 = np.full(N, np.nan)
    for i in range(5, N):
        realized_vol_5[i] = np.std(returns[i - 4:i + 1])
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])

    # --- ATR Percentile (rank over last 50 candles) ---
    atr_percentile_50 = np.full(N, np.nan)
    atr_sma20 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_percentile_50[i] = np.mean(valid <= atr14[i])

    # --- ATR Expansion (ATR / 20-candle ATR SMA) ---
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            atr_sma20[i] = np.mean(valid)

    atr_expansion = np.full(N, np.nan)
    for i in range(N):
        if not np.isnan(atr14[i]) and not np.isnan(atr_sma20[i]) and atr_sma20[i] > 0:
            atr_expansion[i] = atr14[i] / atr_sma20[i]

    # --- Vol-of-Vol ---
    vol_of_vol = np.full(N, np.nan)
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol[i] = np.std(valid)

    # --- Squeeze Streak (BB width < 20th percentile) ---
    bb_width_pctl20 = np.full(N, np.nan)
    squeeze_streak = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_pctl20[i] = np.percentile(valid, 20)

    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_pctl20[i]):
            if bb_width[i] < bb_width_pctl20[i]:
                squeeze_streak[i] = squeeze_streak[i - 1] + 1 if i > 0 else 1

    # --- Volatility Regime ---
    vol_regime = np.zeros(N, dtype=np.int32)
    for i in range(N):
        pctl = atr_percentile_50[i]
        if np.isnan(pctl):
            vol_regime[i] = 1
        elif pctl < 0.25:
            vol_regime[i] = 0
        elif pctl < 0.75:
            vol_regime[i] = 1
        elif pctl < 0.95:
            vol_regime[i] = 2
        else:
            vol_regime[i] = 3

    # --- Prior Day High/Low/Range ---
    prior_day_high = np.full(N, np.nan)
    prior_day_low = np.full(N, np.nan)
    prior_day_range = np.full(N, np.nan)

    timestamps_pd = pd.to_datetime(ts_arr)
    cur_day = None
    cur_day_high = -np.inf
    cur_day_low = np.inf
    prev_day_high = np.nan
    prev_day_low = np.nan

    for i in range(N):
        day = timestamps_pd[i].date()
        if day != cur_day:
            if cur_day is not None:
                prev_day_high = cur_day_high
                prev_day_low = cur_day_low
            cur_day = day
            cur_day_high = hi[i]
            cur_day_low = lo[i]
        else:
            cur_day_high = max(cur_day_high, hi[i])
            cur_day_low = min(cur_day_low, lo[i])

        prior_day_high[i] = prev_day_high
        prior_day_low[i] = prev_day_low
        if not np.isnan(prev_day_high) and not np.isnan(prev_day_low) and cl[i] > 0:
            prior_day_range[i] = (prev_day_high - prev_day_low) / cl[i]

    # --- Opening Range (first 2 candles of session) ---
    opening_range_high = np.full(N, np.nan)
    opening_range_low = np.full(N, np.nan)

    for i in range(1, N):
        dt = timestamps_pd[i]
        dt_prev = timestamps_pd[i - 1]
        if dt.date() != dt_prev.date() or (dt - dt_prev) > pd.Timedelta(hours=2):
            opening_range_high[i] = hi[i]
            opening_range_low[i] = lo[i]
            if i + 1 < N:
                dt_next = timestamps_pd[i + 1]
                if dt_next.date() == dt.date():
                    opening_range_high[i + 1] = max(hi[i], hi[i + 1])
                    opening_range_low[i + 1] = min(lo[i], lo[i + 1])

    for i in range(2, N):
        if np.isnan(opening_range_high[i]) and not np.isnan(opening_range_high[i - 1]):
            dt = timestamps_pd[i]
            dt_prev = timestamps_pd[i - 1]
            if dt.date() == dt_prev.date():
                opening_range_high[i] = opening_range_high[i - 1]
                opening_range_low[i] = opening_range_low[i - 1]

    # --- Range Compression ---
    range_compression = np.full(N, np.nan)
    for i in range(WARMUP + 20, N):
        cur_range = hi[i] - lo[i]
        avg_range = np.mean([hi[j] - lo[j] for j in range(i - 19, i)])
        if avg_range > 0:
            range_compression[i] = cur_range / avg_range

    # --- EIA Crude Oil Inventory Report (Tue/Wed ~15:00 UTC) ---
    day_of_weeks = timestamps_pd.dayofweek
    hours_arr = timestamps_pd.hour

    hours_since_eia = np.full(N, np.nan)
    last_eia_idx = -1
    for i in range(N):
        if day_of_weeks[i] in (1, 2) and hours_arr[i] == 15:
            last_eia_idx = i
        if last_eia_idx >= 0:
            hours_since_eia[i] = float(i - last_eia_idx)

    # --- DI ratio ---
    di_ratio = np.full(N, np.nan)
    for i in range(WARMUP, N):
        if not np.isnan(plus_di14[i]) and not np.isnan(minus_di14[i]) and minus_di14[i] > 0:
            di_ratio[i] = plus_di14[i] / minus_di14[i]
        elif not np.isnan(plus_di14[i]) and not np.isnan(minus_di14[i]):
            di_ratio[i] = 2.0 if plus_di14[i] > 0 else 1.0

    return {
        'realized_vol_5': realized_vol_5,
        'realized_vol_20': realized_vol_20,
        'atr_percentile_50': atr_percentile_50,
        'atr_expansion': atr_expansion,
        'vol_of_vol': vol_of_vol,
        'squeeze_streak': squeeze_streak,
        'vol_regime': vol_regime,
        'prior_day_high': prior_day_high,
        'prior_day_low': prior_day_low,
        'prior_day_range': prior_day_range,
        'opening_range_high': opening_range_high,
        'opening_range_low': opening_range_low,
        'range_compression': range_compression,
        'hours_since_eia': hours_since_eia,
        'di_ratio': di_ratio,
    }

def compute_commodity_features_gold(hi, lo, cl, ts_arr, vol, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute GOLD-specific features: shared commodity base + gold timing."""

    # --- Shared commodity features (same as OIL_CRUDE) ---
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = np.log(cl[i] / cl[i - 1])

    realized_vol_5 = np.full(N, np.nan)
    realized_vol_20 = np.full(N, np.nan)
    for i in range(5, N):
        realized_vol_5[i] = np.std(returns[i - 4:i + 1])
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])

    atr_percentile_50 = np.full(N, np.nan)
    atr_sma20 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_percentile_50[i] = np.mean(valid <= atr14[i])
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            atr_sma20[i] = np.mean(valid)

    atr_expansion = np.full(N, np.nan)
    for i in range(N):
        if not np.isnan(atr14[i]) and not np.isnan(atr_sma20[i]) and atr_sma20[i] > 0:
            atr_expansion[i] = atr14[i] / atr_sma20[i]

    vol_of_vol = np.full(N, np.nan)
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol[i] = np.std(valid)

    bb_width_pctl20 = np.full(N, np.nan)
    squeeze_streak = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_pctl20[i] = np.percentile(valid, 20)
    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_pctl20[i]):
            if bb_width[i] < bb_width_pctl20[i]:
                squeeze_streak[i] = squeeze_streak[i - 1] + 1 if i > 0 else 1

    vol_regime = np.ones(N, dtype=np.int32)
    for i in range(N):
        pctl = atr_percentile_50[i]
        if not np.isnan(pctl):
            if pctl < 0.25: vol_regime[i] = 0
            elif pctl < 0.75: vol_regime[i] = 1
            elif pctl < 0.95: vol_regime[i] = 2
            else: vol_regime[i] = 3

    timestamps_pd = pd.to_datetime(ts_arr)
    prior_day_high = np.full(N, np.nan)
    prior_day_low = np.full(N, np.nan)
    prior_day_range = np.full(N, np.nan)
    cur_day = None; cur_day_high = -np.inf; cur_day_low = np.inf
    prev_day_high = np.nan; prev_day_low = np.nan
    for i in range(N):
        day = timestamps_pd[i].date()
        if day != cur_day:
            if cur_day is not None:
                prev_day_high = cur_day_high; prev_day_low = cur_day_low
            cur_day = day; cur_day_high = hi[i]; cur_day_low = lo[i]
        else:
            cur_day_high = max(cur_day_high, hi[i]); cur_day_low = min(cur_day_low, lo[i])
        prior_day_high[i] = prev_day_high; prior_day_low[i] = prev_day_low
        if not np.isnan(prev_day_high) and not np.isnan(prev_day_low) and cl[i] > 0:
            prior_day_range[i] = (prev_day_high - prev_day_low) / cl[i]

    opening_range_high = np.full(N, np.nan); opening_range_low = np.full(N, np.nan)
    for i in range(1, N):
        dt = timestamps_pd[i]; dt_prev = timestamps_pd[i - 1]
        if dt.date() != dt_prev.date() or (dt - dt_prev) > pd.Timedelta(hours=2):
            opening_range_high[i] = hi[i]; opening_range_low[i] = lo[i]
            if i + 1 < N:
                dt_next = timestamps_pd[i + 1]
                if dt_next.date() == dt.date():
                    opening_range_high[i + 1] = max(hi[i], hi[i + 1])
                    opening_range_low[i + 1] = min(lo[i], lo[i + 1])
    for i in range(2, N):
        if np.isnan(opening_range_high[i]) and not np.isnan(opening_range_high[i - 1]):
            if timestamps_pd[i].date() == timestamps_pd[i - 1].date():
                opening_range_high[i] = opening_range_high[i - 1]
                opening_range_low[i] = opening_range_low[i - 1]

    range_compression = np.full(N, np.nan)
    for i in range(WARMUP + 20, N):
        cur_range = hi[i] - lo[i]
        avg_range = np.mean([hi[j] - lo[j] for j in range(i - 19, i)])
        if avg_range > 0: range_compression[i] = cur_range / avg_range

    # --- GOLD-SPECIFIC: London AM fix (10:30 UTC), PM fix (15:00 UTC), COMEX open (13:20 UTC) ---
    hours_since_london_am_fix = np.full(N, 168.0)
    hours_since_london_pm_fix = np.full(N, 168.0)
    hours_since_comex_open = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                fix_am = check_date.replace(hour=10, minute=30, second=0, microsecond=0)
                if fix_am <= dt:
                    hours_since_london_am_fix[i] = (dt - fix_am).total_seconds() / 3600.0
                    break
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                fix_pm = check_date.replace(hour=15, minute=0, second=0, microsecond=0)
                if fix_pm <= dt:
                    hours_since_london_pm_fix[i] = (dt - fix_pm).total_seconds() / 3600.0
                    break
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                open_time = check_date.replace(hour=13, minute=20, second=0, microsecond=0)
                if open_time <= dt:
                    hours_since_comex_open[i] = (dt - open_time).total_seconds() / 3600.0
                    break

    # --- GOLD-SPECIFIC: NFP week ---
    is_nfp_week = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        first_day = dt.replace(day=1)
        days_until_friday = (4 - first_day.dayofweek) % 7
        first_friday_day = 1 + days_until_friday
        first_friday = dt.replace(day=first_friday_day, hour=0, minute=0, second=0, microsecond=0)
        delta_days = abs((dt - first_friday).total_seconds()) / 86400.0
        if delta_days <= 2.0: is_nfp_week[i] = 1

    # --- GOLD-SPECIFIC: Daily VWAP dist ---
    daily_vwap = np.full(N, np.nan)
    cum_tp_vol = 0.0; cum_vol = 0.0; vwap_day_num = -1
    for i in range(N):
        dt = timestamps_pd[i]
        day_num = dt.dayofyear + dt.year * 366
        if day_num != vwap_day_num:
            vwap_day_num = day_num; cum_tp_vol = 0.0; cum_vol = 0.0
        tp = (hi[i] + lo[i] + cl[i]) / 3.0
        cum_tp_vol += tp * vol[i]; cum_vol += vol[i]
        daily_vwap[i] = cum_tp_vol / cum_vol if cum_vol > 0 else cl[i]
    daily_vwap_dist = np.full(N, 0.0)
    for i in range(N):
        if not np.isnan(daily_vwap[i]) and not np.isnan(atr14[i]) and atr14[i] > 0 and vol[i] > 0:
            daily_vwap_dist[i] = (cl[i] - daily_vwap[i]) / atr14[i]

    return {
        'realized_vol_5': realized_vol_5, 'realized_vol_20': realized_vol_20,
        'atr_percentile_50': atr_percentile_50, 'atr_expansion': atr_expansion,
        'vol_of_vol': vol_of_vol, 'squeeze_streak': squeeze_streak, 'vol_regime': vol_regime,
        'prior_day_high': prior_day_high, 'prior_day_low': prior_day_low,
        'prior_day_range': prior_day_range,
        'opening_range_high': opening_range_high, 'opening_range_low': opening_range_low,
        'range_compression': range_compression,
        'hours_since_london_am_fix': hours_since_london_am_fix,
        'hours_since_london_pm_fix': hours_since_london_pm_fix,
        'hours_since_comex_open': hours_since_comex_open,
        'is_nfp_week': is_nfp_week, 'daily_vwap_dist': daily_vwap_dist,
        '_type': 'GOLD',
    }



def compute_commodity_features_silver(hi, lo, cl, ts_arr, vol, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute SILVER-specific features: shared commodity base + silver timing."""

    # --- Shared commodity features (same as OIL_CRUDE) ---
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = np.log(cl[i] / cl[i - 1])

    realized_vol_5 = np.full(N, np.nan)
    realized_vol_20 = np.full(N, np.nan)
    for i in range(5, N):
        realized_vol_5[i] = np.std(returns[i - 4:i + 1])
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])

    atr_percentile_50 = np.full(N, np.nan)
    atr_sma20 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_percentile_50[i] = np.mean(valid <= atr14[i])
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            atr_sma20[i] = np.mean(valid)

    atr_expansion = np.full(N, np.nan)
    for i in range(N):
        if not np.isnan(atr14[i]) and not np.isnan(atr_sma20[i]) and atr_sma20[i] > 0:
            atr_expansion[i] = atr14[i] / atr_sma20[i]

    vol_of_vol = np.full(N, np.nan)
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol[i] = np.std(valid)

    bb_width_pctl20 = np.full(N, np.nan)
    squeeze_streak = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_pctl20[i] = np.percentile(valid, 20)
    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_pctl20[i]):
            if bb_width[i] < bb_width_pctl20[i]:
                squeeze_streak[i] = squeeze_streak[i - 1] + 1 if i > 0 else 1

    vol_regime = np.ones(N, dtype=np.int32)
    for i in range(N):
        pctl = atr_percentile_50[i]
        if not np.isnan(pctl):
            if pctl < 0.25: vol_regime[i] = 0
            elif pctl < 0.75: vol_regime[i] = 1
            elif pctl < 0.95: vol_regime[i] = 2
            else: vol_regime[i] = 3

    timestamps_pd = pd.to_datetime(ts_arr)
    prior_day_high = np.full(N, np.nan)
    prior_day_low = np.full(N, np.nan)
    prior_day_range = np.full(N, np.nan)
    cur_day = None; cur_day_high = -np.inf; cur_day_low = np.inf
    prev_day_high = np.nan; prev_day_low = np.nan
    for i in range(N):
        day = timestamps_pd[i].date()
        if day != cur_day:
            if cur_day is not None:
                prev_day_high = cur_day_high; prev_day_low = cur_day_low
            cur_day = day; cur_day_high = hi[i]; cur_day_low = lo[i]
        else:
            cur_day_high = max(cur_day_high, hi[i]); cur_day_low = min(cur_day_low, lo[i])
        prior_day_high[i] = prev_day_high; prior_day_low[i] = prev_day_low
        if not np.isnan(prev_day_high) and not np.isnan(prev_day_low) and cl[i] > 0:
            prior_day_range[i] = (prev_day_high - prev_day_low) / cl[i]

    opening_range_high = np.full(N, np.nan); opening_range_low = np.full(N, np.nan)
    for i in range(1, N):
        dt = timestamps_pd[i]; dt_prev = timestamps_pd[i - 1]
        if dt.date() != dt_prev.date() or (dt - dt_prev) > pd.Timedelta(hours=2):
            opening_range_high[i] = hi[i]; opening_range_low[i] = lo[i]
            if i + 1 < N:
                dt_next = timestamps_pd[i + 1]
                if dt_next.date() == dt.date():
                    opening_range_high[i + 1] = max(hi[i], hi[i + 1])
                    opening_range_low[i + 1] = min(lo[i], lo[i + 1])
    for i in range(2, N):
        if np.isnan(opening_range_high[i]) and not np.isnan(opening_range_high[i - 1]):
            if timestamps_pd[i].date() == timestamps_pd[i - 1].date():
                opening_range_high[i] = opening_range_high[i - 1]
                opening_range_low[i] = opening_range_low[i - 1]

    range_compression = np.full(N, np.nan)
    for i in range(WARMUP + 20, N):
        cur_range = hi[i] - lo[i]
        avg_range = np.mean([hi[j] - lo[j] for j in range(i - 19, i)])
        if avg_range > 0: range_compression[i] = cur_range / avg_range

    # --- SILVER-SPECIFIC: London Silver Fix (12:00 UTC) ---
    hours_since_london_silver_fix = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                fix_time = check_date.replace(hour=12, minute=0, second=0, microsecond=0)
                if fix_time <= dt:
                    hours_since_london_silver_fix[i] = (dt - fix_time).total_seconds() / 3600.0
                    break

    # --- SILVER-SPECIFIC: COMEX open (13:20 UTC) ---
    hours_since_comex_open = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                open_time = check_date.replace(hour=13, minute=20, second=0, microsecond=0)
                if open_time <= dt:
                    hours_since_comex_open[i] = (dt - open_time).total_seconds() / 3600.0
                    break

    # --- SILVER-SPECIFIC: NFP week ---
    is_nfp_week = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        first_day = dt.replace(day=1)
        days_until_friday = (4 - first_day.dayofweek) % 7
        first_friday_day = 1 + days_until_friday
        first_friday = dt.replace(day=first_friday_day, hour=0, minute=0, second=0, microsecond=0)
        delta_days = abs((dt - first_friday).total_seconds()) / 86400.0
        if delta_days <= 2.0: is_nfp_week[i] = 1

    # --- SILVER-SPECIFIC: Daily VWAP dist ---
    daily_vwap = np.full(N, np.nan)
    cum_tp_vol = 0.0; cum_vol = 0.0; vwap_day_num = -1
    for i in range(N):
        dt = timestamps_pd[i]
        day_num = dt.dayofyear + dt.year * 366
        if day_num != vwap_day_num:
            vwap_day_num = day_num; cum_tp_vol = 0.0; cum_vol = 0.0
        tp = (hi[i] + lo[i] + cl[i]) / 3.0
        cum_tp_vol += tp * vol[i]; cum_vol += vol[i]
        daily_vwap[i] = cum_tp_vol / cum_vol if cum_vol > 0 else cl[i]
    daily_vwap_dist = np.full(N, 0.0)
    for i in range(N):
        if not np.isnan(daily_vwap[i]) and not np.isnan(atr14[i]) and atr14[i] > 0 and vol[i] > 0:
            daily_vwap_dist[i] = (cl[i] - daily_vwap[i]) / atr14[i]

    return {
        'realized_vol_5': realized_vol_5, 'realized_vol_20': realized_vol_20,
        'atr_percentile_50': atr_percentile_50, 'atr_expansion': atr_expansion,
        'vol_of_vol': vol_of_vol, 'squeeze_streak': squeeze_streak, 'vol_regime': vol_regime,
        'prior_day_high': prior_day_high, 'prior_day_low': prior_day_low,
        'prior_day_range': prior_day_range,
        'opening_range_high': opening_range_high, 'opening_range_low': opening_range_low,
        'range_compression': range_compression,
        'hours_since_london_silver_fix': hours_since_london_silver_fix,
        'hours_since_comex_open': hours_since_comex_open,
        'is_nfp_week': is_nfp_week, 'daily_vwap_dist': daily_vwap_dist,
        '_type': 'SILVER',
    }



def compute_fx_features_eurusd(hi, lo, cl, ts_arr, vol, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute EURUSD FX-specific features: shared commodity base + FX timing."""

    # --- Shared commodity features (same as OIL_CRUDE) ---
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = np.log(cl[i] / cl[i - 1])

    realized_vol_5 = np.full(N, np.nan)
    realized_vol_20 = np.full(N, np.nan)
    for i in range(5, N):
        realized_vol_5[i] = np.std(returns[i - 4:i + 1])
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])

    atr_percentile_50 = np.full(N, np.nan)
    atr_sma20 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_percentile_50[i] = np.mean(valid <= atr14[i])
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            atr_sma20[i] = np.mean(valid)

    atr_expansion = np.full(N, np.nan)
    for i in range(N):
        if not np.isnan(atr14[i]) and not np.isnan(atr_sma20[i]) and atr_sma20[i] > 0:
            atr_expansion[i] = atr14[i] / atr_sma20[i]

    vol_of_vol = np.full(N, np.nan)
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol[i] = np.std(valid)

    bb_width_pctl20 = np.full(N, np.nan)
    squeeze_streak = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_pctl20[i] = np.percentile(valid, 20)
    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_pctl20[i]):
            if bb_width[i] < bb_width_pctl20[i]:
                squeeze_streak[i] = squeeze_streak[i - 1] + 1 if i > 0 else 1

    vol_regime = np.ones(N, dtype=np.int32)
    for i in range(N):
        pctl = atr_percentile_50[i]
        if not np.isnan(pctl):
            if pctl < 0.25: vol_regime[i] = 0
            elif pctl < 0.75: vol_regime[i] = 1
            elif pctl < 0.95: vol_regime[i] = 2
            else: vol_regime[i] = 3

    timestamps_pd = pd.to_datetime(ts_arr)
    prior_day_high = np.full(N, np.nan)
    prior_day_low = np.full(N, np.nan)
    prior_day_range = np.full(N, np.nan)
    prior_day_close = np.full(N, np.nan)
    cur_day = None; cur_day_high = -np.inf; cur_day_low = np.inf; cur_day_close = np.nan
    prev_day_high = np.nan; prev_day_low = np.nan; prev_day_cl = np.nan
    for i in range(N):
        day = timestamps_pd[i].date()
        if day != cur_day:
            if cur_day is not None:
                prev_day_high = cur_day_high; prev_day_low = cur_day_low; prev_day_cl = cur_day_close
            cur_day = day; cur_day_high = hi[i]; cur_day_low = lo[i]
        else:
            cur_day_high = max(cur_day_high, hi[i]); cur_day_low = min(cur_day_low, lo[i])
        cur_day_close = cl[i]
        prior_day_high[i] = prev_day_high; prior_day_low[i] = prev_day_low
        prior_day_close[i] = prev_day_cl
        if not np.isnan(prev_day_high) and not np.isnan(prev_day_low) and cl[i] > 0:
            prior_day_range[i] = (prev_day_high - prev_day_low) / cl[i]

    opening_range_high = np.full(N, np.nan); opening_range_low = np.full(N, np.nan)
    for i in range(1, N):
        dt = timestamps_pd[i]; dt_prev = timestamps_pd[i - 1]
        if dt.date() != dt_prev.date() or (dt - dt_prev) > pd.Timedelta(hours=2):
            opening_range_high[i] = hi[i]; opening_range_low[i] = lo[i]
            if i + 1 < N:
                dt_next = timestamps_pd[i + 1]
                if dt_next.date() == dt.date():
                    opening_range_high[i + 1] = max(hi[i], hi[i + 1])
                    opening_range_low[i + 1] = min(lo[i], lo[i + 1])
    for i in range(2, N):
        if np.isnan(opening_range_high[i]) and not np.isnan(opening_range_high[i - 1]):
            if timestamps_pd[i].date() == timestamps_pd[i - 1].date():
                opening_range_high[i] = opening_range_high[i - 1]
                opening_range_low[i] = opening_range_low[i - 1]

    range_compression = np.full(N, np.nan)
    for i in range(WARMUP + 20, N):
        cur_range = hi[i] - lo[i]
        avg_range = np.mean([hi[j] - lo[j] for j in range(i - 19, i)])
        if avg_range > 0: range_compression[i] = cur_range / avg_range

    # --- FX-SPECIFIC: Hours since London open (08:00 UTC) ---
    hours_since_london_open = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                open_time = check_date.replace(hour=8, minute=0, second=0, microsecond=0)
                if open_time <= dt:
                    hours_since_london_open[i] = (dt - open_time).total_seconds() / 3600.0
                    break

    # --- FX-SPECIFIC: Hours since NY open (13:00 UTC) ---
    hours_since_ny_open = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                open_time = check_date.replace(hour=13, minute=0, second=0, microsecond=0)
                if open_time <= dt:
                    hours_since_ny_open[i] = (dt - open_time).total_seconds() / 3600.0
                    break

    # --- FX-SPECIFIC: London-NY overlap (13:00-17:00 UTC) ---
    hours_arr = timestamps_pd.hour
    is_london_ny_overlap = np.zeros(N, dtype=np.int32)
    for i in range(N):
        if 13 <= hours_arr[i] < 17:
            is_london_ny_overlap[i] = 1

    # --- FX-SPECIFIC: NFP week ---
    is_nfp_week = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        first_day = dt.replace(day=1)
        days_until_friday = (4 - first_day.dayofweek) % 7
        first_friday_day = 1 + days_until_friday
        first_friday = dt.replace(day=first_friday_day, hour=0, minute=0, second=0, microsecond=0)
        delta_days = abs((dt - first_friday).total_seconds()) / 86400.0
        if delta_days <= 2.0: is_nfp_week[i] = 1

    # --- FX-SPECIFIC: Daily VWAP dist ---
    daily_vwap = np.full(N, np.nan)
    cum_tp_vol = 0.0; cum_vol = 0.0; vwap_day_num = -1
    for i in range(N):
        dt = timestamps_pd[i]
        day_num = dt.dayofyear + dt.year * 366
        if day_num != vwap_day_num:
            vwap_day_num = day_num; cum_tp_vol = 0.0; cum_vol = 0.0
        tp = (hi[i] + lo[i] + cl[i]) / 3.0
        cum_tp_vol += tp * vol[i]; cum_vol += vol[i]
        daily_vwap[i] = cum_tp_vol / cum_vol if cum_vol > 0 else cl[i]
    daily_vwap_dist = np.full(N, 0.0)
    for i in range(N):
        if not np.isnan(daily_vwap[i]) and not np.isnan(atr14[i]) and atr14[i] > 0 and vol[i] > 0:
            daily_vwap_dist[i] = (cl[i] - daily_vwap[i]) / atr14[i]

    # --- FX-SPECIFIC: Month-end and quarter-end ---
    is_month_end = np.zeros(N, dtype=np.int32)
    is_quarter_end = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        last_day = calendar.monthrange(dt.year, dt.month)[1]
        if dt.day >= last_day - 1:
            is_month_end[i] = 1
            if dt.month in (3, 6, 9, 12):
                is_quarter_end[i] = 1

    # --- FX-SPECIFIC: London close window (15:00-17:00 UTC) ---
    is_london_close_window = np.zeros(N, dtype=np.int32)
    for i in range(N):
        if 15 <= hours_arr[i] < 17:
            is_london_close_window[i] = 1

    return {
        'realized_vol_5': realized_vol_5, 'realized_vol_20': realized_vol_20,
        'atr_percentile_50': atr_percentile_50, 'atr_expansion': atr_expansion,
        'vol_of_vol': vol_of_vol, 'squeeze_streak': squeeze_streak, 'vol_regime': vol_regime,
        'prior_day_high': prior_day_high, 'prior_day_low': prior_day_low,
        'prior_day_range': prior_day_range, 'prior_day_close': prior_day_close,
        'opening_range_high': opening_range_high, 'opening_range_low': opening_range_low,
        'range_compression': range_compression,
        'hours_since_london_open': hours_since_london_open,
        'hours_since_ny_open': hours_since_ny_open,
        'is_london_ny_overlap': is_london_ny_overlap,
        'is_nfp_week': is_nfp_week, 'daily_vwap_dist': daily_vwap_dist,
        'is_month_end': is_month_end, 'is_quarter_end': is_quarter_end,
        'is_london_close_window': is_london_close_window,
        '_type': 'EURUSD',
    }


def compute_index_features_us500(hi, lo, cl, ts_arr, vol, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute US500-specific features: shared commodity base + index timing."""

    # --- Shared commodity features (same as GOLD/OIL_CRUDE) ---
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = np.log(cl[i] / cl[i - 1])

    realized_vol_5 = np.full(N, np.nan)
    realized_vol_20 = np.full(N, np.nan)
    for i in range(5, N):
        realized_vol_5[i] = np.std(returns[i - 4:i + 1])
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])

    atr_percentile_50 = np.full(N, np.nan)
    atr_sma20 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_percentile_50[i] = np.mean(valid <= atr14[i])
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            atr_sma20[i] = np.mean(valid)

    atr_expansion = np.full(N, np.nan)
    for i in range(N):
        if not np.isnan(atr14[i]) and not np.isnan(atr_sma20[i]) and atr_sma20[i] > 0:
            atr_expansion[i] = atr14[i] / atr_sma20[i]

    vol_of_vol = np.full(N, np.nan)
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol[i] = np.std(valid)

    bb_width_pctl20 = np.full(N, np.nan)
    squeeze_streak = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_pctl20[i] = np.percentile(valid, 20)
    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_pctl20[i]):
            if bb_width[i] < bb_width_pctl20[i]:
                squeeze_streak[i] = squeeze_streak[i - 1] + 1 if i > 0 else 1

    vol_regime = np.ones(N, dtype=np.int32)
    for i in range(N):
        pctl = atr_percentile_50[i]
        if not np.isnan(pctl):
            if pctl < 0.25: vol_regime[i] = 0
            elif pctl < 0.75: vol_regime[i] = 1
            elif pctl < 0.95: vol_regime[i] = 2
            else: vol_regime[i] = 3

    timestamps_pd = pd.to_datetime(ts_arr)
    prior_day_high = np.full(N, np.nan)
    prior_day_low = np.full(N, np.nan)
    prior_day_range = np.full(N, np.nan)
    prior_day_close = np.full(N, np.nan)
    cur_day = None; cur_day_high = -np.inf; cur_day_low = np.inf; cur_day_close = np.nan
    prev_day_high = np.nan; prev_day_low = np.nan; prev_day_cl = np.nan
    for i in range(N):
        day = timestamps_pd[i].date()
        if day != cur_day:
            if cur_day is not None:
                prev_day_high = cur_day_high; prev_day_low = cur_day_low; prev_day_cl = cur_day_close
            cur_day = day; cur_day_high = hi[i]; cur_day_low = lo[i]
        else:
            cur_day_high = max(cur_day_high, hi[i]); cur_day_low = min(cur_day_low, lo[i])
        cur_day_close = cl[i]
        prior_day_high[i] = prev_day_high; prior_day_low[i] = prev_day_low
        prior_day_close[i] = prev_day_cl
        if not np.isnan(prev_day_high) and not np.isnan(prev_day_low) and cl[i] > 0:
            prior_day_range[i] = (prev_day_high - prev_day_low) / cl[i]

    opening_range_high = np.full(N, np.nan); opening_range_low = np.full(N, np.nan)
    for i in range(1, N):
        dt = timestamps_pd[i]; dt_prev = timestamps_pd[i - 1]
        if dt.date() != dt_prev.date() or (dt - dt_prev) > pd.Timedelta(hours=2):
            opening_range_high[i] = hi[i]; opening_range_low[i] = lo[i]
            if i + 1 < N:
                dt_next = timestamps_pd[i + 1]
                if dt_next.date() == dt.date():
                    opening_range_high[i + 1] = max(hi[i], hi[i + 1])
                    opening_range_low[i + 1] = min(lo[i], lo[i + 1])
    for i in range(2, N):
        if np.isnan(opening_range_high[i]) and not np.isnan(opening_range_high[i - 1]):
            if timestamps_pd[i].date() == timestamps_pd[i - 1].date():
                opening_range_high[i] = opening_range_high[i - 1]
                opening_range_low[i] = opening_range_low[i - 1]

    range_compression = np.full(N, np.nan)
    for i in range(WARMUP + 20, N):
        cur_range = hi[i] - lo[i]
        avg_range = np.mean([hi[j] - lo[j] for j in range(i - 19, i)])
        if avg_range > 0: range_compression[i] = cur_range / avg_range

    # --- US500-SPECIFIC: Hours since US open (13:30 UTC / NYSE open) ---
    hours_since_us_open = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                open_time = check_date.replace(hour=13, minute=30, second=0, microsecond=0)
                if open_time <= dt:
                    hours_since_us_open[i] = (dt - open_time).total_seconds() / 3600.0
                    break

    # --- US500-SPECIFIC: Hours since US close (20:00 UTC / NYSE close) ---
    hours_since_us_close = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                close_time = check_date.replace(hour=20, minute=0, second=0, microsecond=0)
                if close_time <= dt:
                    hours_since_us_close[i] = (dt - close_time).total_seconds() / 3600.0
                    break

    # --- US500-SPECIFIC: Is US market hours (13:00-19:59 UTC) ---
    hours_arr = timestamps_pd.hour
    is_us_market_hours = np.zeros(N, dtype=np.int32)
    for i in range(N):
        if 13 <= hours_arr[i] <= 19:
            is_us_market_hours[i] = 1

    # --- US500-SPECIFIC: NFP week ---
    is_nfp_week = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        first_day = dt.replace(day=1)
        days_until_friday = (4 - first_day.dayofweek) % 7
        first_friday_day = 1 + days_until_friday
        first_friday = dt.replace(day=first_friday_day, hour=0, minute=0, second=0, microsecond=0)
        delta_days = abs((dt - first_friday).total_seconds()) / 86400.0
        if delta_days <= 2.0: is_nfp_week[i] = 1

    # --- US500-SPECIFIC: Daily VWAP dist ---
    daily_vwap = np.full(N, np.nan)
    cum_tp_vol = 0.0; cum_vol = 0.0; vwap_day_num = -1
    for i in range(N):
        dt = timestamps_pd[i]
        day_num = dt.dayofyear + dt.year * 366
        if day_num != vwap_day_num:
            vwap_day_num = day_num; cum_tp_vol = 0.0; cum_vol = 0.0
        tp = (hi[i] + lo[i] + cl[i]) / 3.0
        cum_tp_vol += tp * vol[i]; cum_vol += vol[i]
        daily_vwap[i] = cum_tp_vol / cum_vol if cum_vol > 0 else cl[i]
    daily_vwap_dist = np.full(N, 0.0)
    for i in range(N):
        if not np.isnan(daily_vwap[i]) and not np.isnan(atr14[i]) and atr14[i] > 0 and vol[i] > 0:
            daily_vwap_dist[i] = (cl[i] - daily_vwap[i]) / atr14[i]

    # --- US500-SPECIFIC: Month-end and quarter-end ---
    is_month_end = np.zeros(N, dtype=np.int32)
    is_quarter_end = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        last_day = calendar.monthrange(dt.year, dt.month)[1]
        if dt.day >= last_day - 1:
            is_month_end[i] = 1
            if dt.month in (3, 6, 9, 12):
                is_quarter_end[i] = 1

    # --- US500-SPECIFIC: DI ratio ---
    di_ratio = np.full(N, 1.0)
    for i in range(N):
        if not np.isnan(plus_di14[i]) and not np.isnan(minus_di14[i]) and minus_di14[i] > 0:
            di_ratio[i] = plus_di14[i] / minus_di14[i]

    return {
        'realized_vol_5': realized_vol_5, 'realized_vol_20': realized_vol_20,
        'atr_percentile_50': atr_percentile_50, 'atr_expansion': atr_expansion,
        'vol_of_vol': vol_of_vol, 'squeeze_streak': squeeze_streak, 'vol_regime': vol_regime,
        'prior_day_high': prior_day_high, 'prior_day_low': prior_day_low,
        'prior_day_range': prior_day_range, 'prior_day_close': prior_day_close,
        'opening_range_high': opening_range_high, 'opening_range_low': opening_range_low,
        'range_compression': range_compression,
        'hours_since_us_open': hours_since_us_open,
        'hours_since_us_close': hours_since_us_close,
        'is_us_market_hours': is_us_market_hours,
        'is_nfp_week': is_nfp_week, 'daily_vwap_dist': daily_vwap_dist,
        'is_month_end': is_month_end, 'is_quarter_end': is_quarter_end,
        'di_ratio': di_ratio,
        '_type': 'US500',
    }


def compute_commodity_features_copper(hi, lo, cl, ts_arr, vol, atr14, bb_width, plus_di14, minus_di14, N):
    """Compute COPPER-specific features: shared commodity base + LME timing."""

    # --- Shared commodity features (same as GOLD/OIL_CRUDE) ---
    returns = np.zeros(N)
    for i in range(1, N):
        if cl[i - 1] > 0:
            returns[i] = np.log(cl[i] / cl[i - 1])

    realized_vol_5 = np.full(N, np.nan)
    realized_vol_20 = np.full(N, np.nan)
    for i in range(5, N):
        realized_vol_5[i] = np.std(returns[i - 4:i + 1])
    for i in range(20, N):
        realized_vol_20[i] = np.std(returns[i - 19:i + 1])

    atr_percentile_50 = np.full(N, np.nan)
    atr_sma20 = np.full(N, np.nan)
    for i in range(63, N):
        window = atr14[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            atr_percentile_50[i] = np.mean(valid <= atr14[i])
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            atr_sma20[i] = np.mean(valid)

    atr_expansion = np.full(N, np.nan)
    for i in range(N):
        if not np.isnan(atr14[i]) and not np.isnan(atr_sma20[i]) and atr_sma20[i] > 0:
            atr_expansion[i] = atr14[i] / atr_sma20[i]

    vol_of_vol = np.full(N, np.nan)
    for i in range(33, N):
        window = atr14[i - 19:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 10:
            vol_of_vol[i] = np.std(valid)

    bb_width_pctl20 = np.full(N, np.nan)
    squeeze_streak = np.zeros(N, dtype=np.int32)
    for i in range(69, N):
        window = bb_width[i - 49:i + 1]
        valid = window[~np.isnan(window)]
        if len(valid) >= 20:
            bb_width_pctl20[i] = np.percentile(valid, 20)
    for i in range(WARMUP, N):
        if not np.isnan(bb_width[i]) and not np.isnan(bb_width_pctl20[i]):
            if bb_width[i] < bb_width_pctl20[i]:
                squeeze_streak[i] = squeeze_streak[i - 1] + 1 if i > 0 else 1

    vol_regime = np.ones(N, dtype=np.int32)
    for i in range(N):
        pctl = atr_percentile_50[i]
        if not np.isnan(pctl):
            if pctl < 0.25: vol_regime[i] = 0
            elif pctl < 0.75: vol_regime[i] = 1
            elif pctl < 0.95: vol_regime[i] = 2
            else: vol_regime[i] = 3

    timestamps_pd = pd.to_datetime(ts_arr)
    prior_day_high = np.full(N, np.nan)
    prior_day_low = np.full(N, np.nan)
    prior_day_range = np.full(N, np.nan)
    cur_day = None; cur_day_high = -np.inf; cur_day_low = np.inf
    prev_day_high = np.nan; prev_day_low = np.nan
    for i in range(N):
        day = timestamps_pd[i].date()
        if day != cur_day:
            if cur_day is not None:
                prev_day_high = cur_day_high; prev_day_low = cur_day_low
            cur_day = day; cur_day_high = hi[i]; cur_day_low = lo[i]
        else:
            cur_day_high = max(cur_day_high, hi[i]); cur_day_low = min(cur_day_low, lo[i])
        prior_day_high[i] = prev_day_high; prior_day_low[i] = prev_day_low
        if not np.isnan(prev_day_high) and not np.isnan(prev_day_low) and cl[i] > 0:
            prior_day_range[i] = (prev_day_high - prev_day_low) / cl[i]

    opening_range_high = np.full(N, np.nan); opening_range_low = np.full(N, np.nan)
    for i in range(1, N):
        dt = timestamps_pd[i]; dt_prev = timestamps_pd[i - 1]
        if dt.date() != dt_prev.date() or (dt - dt_prev) > pd.Timedelta(hours=2):
            opening_range_high[i] = hi[i]; opening_range_low[i] = lo[i]
            if i + 1 < N:
                dt_next = timestamps_pd[i + 1]
                if dt_next.date() == dt.date():
                    opening_range_high[i + 1] = max(hi[i], hi[i + 1])
                    opening_range_low[i + 1] = min(lo[i], lo[i + 1])
    for i in range(2, N):
        if np.isnan(opening_range_high[i]) and not np.isnan(opening_range_high[i - 1]):
            if timestamps_pd[i].date() == timestamps_pd[i - 1].date():
                opening_range_high[i] = opening_range_high[i - 1]
                opening_range_low[i] = opening_range_low[i - 1]

    range_compression = np.full(N, np.nan)
    for i in range(WARMUP + 20, N):
        cur_range = hi[i] - lo[i]
        avg_range = np.mean([hi[j] - lo[j] for j in range(i - 19, i)])
        if avg_range > 0: range_compression[i] = cur_range / avg_range

    # --- COPPER-SPECIFIC: LME Official (12:30 UTC) ---
    hours_since_lme_official = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                fix_time = check_date.replace(hour=12, minute=30, second=0, microsecond=0)
                if fix_time <= dt:
                    hours_since_lme_official[i] = (dt - fix_time).total_seconds() / 3600.0
                    break

    # --- COPPER-SPECIFIC: LME Kerb Close (16:15 UTC) ---
    hours_since_lme_kerb_close = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                fix_time = check_date.replace(hour=16, minute=15, second=0, microsecond=0)
                if fix_time <= dt:
                    hours_since_lme_kerb_close[i] = (dt - fix_time).total_seconds() / 3600.0
                    break

    # --- COPPER-SPECIFIC: COMEX open (13:20 UTC) ---
    hours_since_comex_open = np.full(N, 168.0)
    for i in range(N):
        dt = timestamps_pd[i]
        for d in range(7):
            check_date = dt - pd.Timedelta(days=d)
            if check_date.dayofweek < 5:
                open_time = check_date.replace(hour=13, minute=20, second=0, microsecond=0)
                if open_time <= dt:
                    hours_since_comex_open[i] = (dt - open_time).total_seconds() / 3600.0
                    break

    # --- COPPER-SPECIFIC: NFP week ---
    is_nfp_week = np.zeros(N, dtype=np.int32)
    for i in range(N):
        dt = timestamps_pd[i]
        first_day = dt.replace(day=1)
        days_until_friday = (4 - first_day.dayofweek) % 7
        first_friday_day = 1 + days_until_friday
        first_friday = dt.replace(day=first_friday_day, hour=0, minute=0, second=0, microsecond=0)
        delta_days = abs((dt - first_friday).total_seconds()) / 86400.0
        if delta_days <= 2.0: is_nfp_week[i] = 1

    # --- COPPER-SPECIFIC: Daily VWAP dist ---
    daily_vwap = np.full(N, np.nan)
    cum_tp_vol = 0.0; cum_vol = 0.0; vwap_day_num = -1
    for i in range(N):
        dt = timestamps_pd[i]
        day_num = dt.dayofyear + dt.year * 366
        if day_num != vwap_day_num:
            vwap_day_num = day_num; cum_tp_vol = 0.0; cum_vol = 0.0
        tp = (hi[i] + lo[i] + cl[i]) / 3.0
        cum_tp_vol += tp * vol[i]; cum_vol += vol[i]
        daily_vwap[i] = cum_tp_vol / cum_vol if cum_vol > 0 else cl[i]
    daily_vwap_dist = np.full(N, 0.0)
    for i in range(N):
        if not np.isnan(daily_vwap[i]) and not np.isnan(atr14[i]) and atr14[i] > 0 and vol[i] > 0:
            daily_vwap_dist[i] = (cl[i] - daily_vwap[i]) / atr14[i]

    return {
        'realized_vol_5': realized_vol_5, 'realized_vol_20': realized_vol_20,
        'atr_percentile_50': atr_percentile_50, 'atr_expansion': atr_expansion,
        'vol_of_vol': vol_of_vol, 'squeeze_streak': squeeze_streak, 'vol_regime': vol_regime,
        'prior_day_high': prior_day_high, 'prior_day_low': prior_day_low,
        'prior_day_range': prior_day_range,
        'opening_range_high': opening_range_high, 'opening_range_low': opening_range_low,
        'range_compression': range_compression,
        'hours_since_lme_official': hours_since_lme_official,
        'hours_since_lme_kerb_close': hours_since_lme_kerb_close,
        'hours_since_comex_open': hours_since_comex_open,
        'is_nfp_week': is_nfp_week, 'daily_vwap_dist': daily_vwap_dist,
        '_type': 'COPPER',
    }


# ═══════════════════════════════════════════════════════════════════════════════
# EVENT DETECTION  (latest candle only)
# ═══════════════════════════════════════════════════════════════════════════════

def detect_events_on_candle(i, hi, lo, cl, op, atr14, rsi14, ema9, ema21, ema50,
                            adx14, struct, event_types_allowed=None):
    """
    Detect events on candle index `i`.
    Returns list of (event_type, direction, meta) tuples.
    """
    events = []

    cur_atr = atr14[i]
    if np.isnan(cur_atr) or cur_atr <= 0:
        return events
    if np.isnan(rsi14[i]) or np.isnan(ema9[i]) or np.isnan(ema21[i]) or np.isnan(ema50[i]):
        return events

    candle_range = hi[i] - lo[i]
    body = abs(cl[i] - op[i])

    sh = struct['last_swing_high_price'][i]
    sl = struct['last_swing_low_price'][i]
    has_struct = not np.isnan(sh) and not np.isnan(sl)

    # --- MOMENTUM_EXPANSION ---
    if event_types_allowed is None or 'MOMENTUM_EXPANSION' in event_types_allowed:
        if candle_range >= 1.5 * cur_atr and candle_range > 0 and body / candle_range >= 0.6:
            direction = 'long' if cl[i] > op[i] else 'short'
            events.append(('MOMENTUM_EXPANSION', direction, {
                'expansion_ratio': candle_range / cur_atr,
                'body_ratio': body / candle_range,
            }))

    # --- SWEEP_RECLAIM ---
    if event_types_allowed is None or 'SWEEP_RECLAIM' in event_types_allowed:
        if has_struct:
            if hi[i] > sh and cl[i] < sh:
                events.append(('SWEEP_RECLAIM', 'short', {
                    'sweep_depth': (hi[i] - sh) / cur_atr,
                }))
            if lo[i] < sl and cl[i] > sl:
                events.append(('SWEEP_RECLAIM', 'long', {
                    'sweep_depth': (sl - lo[i]) / cur_atr,
                }))

    # --- EMA BOUNCE (9, 21, 50) ---
    if event_types_allowed is None or 'EMA_BOUNCE' in event_types_allowed:
        if i > 0 and candle_range > 0:
            body_mid = (op[i] + cl[i]) / 2.0
            for ema_name, ema_vals in [('EMA9', ema9), ('EMA21', ema21), ('EMA50', ema50)]:
                ev = ema_vals[i]
                ev_prev = ema_vals[i - 1]
                if np.isnan(ev) or np.isnan(ev_prev):
                    continue
                ema_slope = ev - ev_prev
                dist_to_ema = abs(cl[i] - ev) / cur_atr
                # Bullish
                if lo[i] <= ev and cl[i] > ev and dist_to_ema < 0.5:
                    if ema_slope > 0 and cl[i] >= (lo[i] + candle_range * 0.5):
                        events.append((f'{ema_name}_BOUNCE', 'long', {
                            'touch_depth': (ev - lo[i]) / cur_atr,
                            'ema_slope_atr': ema_slope / cur_atr,
                        }))
                # Bearish
                if hi[i] >= ev and cl[i] < ev and dist_to_ema < 0.5:
                    if ema_slope < 0 and cl[i] <= (lo[i] + candle_range * 0.5):
                        events.append((f'{ema_name}_BOUNCE', 'short', {
                            'touch_depth': (hi[i] - ev) / cur_atr,
                            'ema_slope_atr': ema_slope / cur_atr,
                        }))

    # --- BOS BREAKOUT ---
    if event_types_allowed is None or 'BOS_BREAKOUT' in event_types_allowed:
        if has_struct and i > 0:
            if not np.isnan(sh) and cl[i] > sh and cl[i - 1] <= sh:
                events.append(('BOS_BREAKOUT', 'long', {
                    'breakout_dist': (cl[i] - sh) / cur_atr,
                }))
            if not np.isnan(sl) and cl[i] < sl and cl[i - 1] >= sl:
                events.append(('BOS_BREAKOUT', 'short', {
                    'breakout_dist': (sl - cl[i]) / cur_atr,
                }))

    # --- RANGE BREAKOUT ---
    if event_types_allowed is None or 'RANGE_BREAKOUT' in event_types_allowed:
        if i > 0 and struct['in_range'][i - 1]:
            rh = struct['range_high'][i - 1]
            rl = struct['range_low'][i - 1]
            if not np.isnan(rh) and not np.isnan(rl):
                if cl[i] > rh and cl[i - 1] <= rh:
                    events.append(('RANGE_BREAKOUT', 'long', {
                        'breakout_dist': (cl[i] - rh) / cur_atr,
                        'range_width': (rh - rl) / cur_atr,
                    }))
                if cl[i] < rl and cl[i - 1] >= rl:
                    events.append(('RANGE_BREAKOUT', 'short', {
                        'breakout_dist': (rl - cl[i]) / cur_atr,
                        'range_width': (rh - rl) / cur_atr,
                    }))

    # --- SESSION IMPULSE ---
    if event_types_allowed is None or 'SESSION_IMPULSE' in event_types_allowed:
        h = struct['hours'][i]
        if h in (8, 13):
            if candle_range >= 0.8 * cur_atr and candle_range > 0 and body / candle_range >= 0.5:
                direction = 'long' if cl[i] > op[i] else 'short'
                events.append(('SESSION_IMPULSE', direction, {
                    'session': 'london' if h == 8 else 'ny',
                    'impulse_ratio': candle_range / cur_atr,
                }))

    # --- RSI REVERSAL ---
    if event_types_allowed is None or 'RSI_REVERSAL' in event_types_allowed:
        if i >= 2 and candle_range > 0 and body / candle_range >= 0.5:
            r_cur = rsi14[i]
            r_prev = rsi14[i - 1]
            r_prev2 = rsi14[i - 2]
            if not np.isnan(r_cur) and not np.isnan(r_prev) and not np.isnan(r_prev2):
                if r_prev2 > 70 and r_prev > 70 and r_cur < r_prev and cl[i] < op[i]:
                    events.append(('RSI_REVERSAL', 'short', {
                        'rsi_peak': r_prev, 'rsi_delta': r_cur - r_prev,
                    }))
                if r_prev2 < 30 and r_prev < 30 and r_cur > r_prev and cl[i] > op[i]:
                    events.append(('RSI_REVERSAL', 'long', {
                        'rsi_trough': r_prev, 'rsi_delta': r_cur - r_prev,
                    }))

    # --- EMA CROSSOVER ---
    if event_types_allowed is None or 'EMA_CROSSOVER' in event_types_allowed:
        cur_adx_val = adx14[i]
        if i > 0 and not np.isnan(cur_adx_val) and cur_adx_val >= 15:
            # EMA9 x EMA21
            if not np.isnan(ema9[i]) and not np.isnan(ema9[i - 1]):
                if ema9[i - 1] <= ema21[i - 1] and ema9[i] > ema21[i]:
                    sep = abs(ema9[i] - ema21[i])
                    if sep > 0.05 * cur_atr:
                        events.append(('EMA_CROSSOVER', 'long', {
                            'cross_pair': '9_21', 'ema_separation': sep / cur_atr,
                        }))
                if ema9[i - 1] >= ema21[i - 1] and ema9[i] < ema21[i]:
                    sep = abs(ema9[i] - ema21[i])
                    if sep > 0.05 * cur_atr:
                        events.append(('EMA_CROSSOVER', 'short', {
                            'cross_pair': '9_21', 'ema_separation': sep / cur_atr,
                        }))
            # EMA21 x EMA50
            if not np.isnan(ema21[i]) and not np.isnan(ema21[i - 1]):
                if ema21[i - 1] <= ema50[i - 1] and ema21[i] > ema50[i]:
                    sep = abs(ema21[i] - ema50[i])
                    if sep > 0.05 * cur_atr:
                        events.append(('EMA_CROSSOVER', 'long', {
                            'cross_pair': '21_50', 'ema_separation': sep / cur_atr,
                        }))
                if ema21[i - 1] >= ema50[i - 1] and ema21[i] < ema50[i]:
                    sep = abs(ema21[i] - ema50[i])
                    if sep > 0.05 * cur_atr:
                        events.append(('EMA_CROSSOVER', 'short', {
                            'cross_pair': '21_50', 'ema_separation': sep / cur_atr,
                        }))

    return events


# ═══════════════════════════════════════════════════════════════════════════════
# FEATURE EXTRACTION
# ═══════════════════════════════════════════════════════════════════════════════

def extract_features(i, event_type, direction, meta, hi, lo, cl, op, vol,
                     ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                     adx14_arr, plus_di14_arr, minus_di14_arr,
                     bb_upper, bb_middle, bb_lower, bb_width_arr,
                     macd_line_arr, macd_signal_arr, macd_hist_arr,
                     vol_sma20, struct, ts_arr, commodity=None):
    """
    Extract feature vector for a single event on candle i.
    Returns dict of feature_name -> value.
    """
    entry_price = cl[i]
    cur_atr = atr14_arr[i]
    candle_range = hi[i] - lo[i]

    row = {}

    # --- Trend ---
    row['price_to_ema9'] = entry_price / ema9_arr[i] if ema9_arr[i] != 0 else 1.0
    row['price_to_ema21'] = entry_price / ema21_arr[i] if ema21_arr[i] != 0 else 1.0
    row['price_to_ema50'] = entry_price / ema50_arr[i] if ema50_arr[i] != 0 else 1.0
    row['ema9_to_ema21'] = ema9_arr[i] / ema21_arr[i] if ema21_arr[i] != 0 else 1.0
    row['ema9_to_ema50'] = ema9_arr[i] / ema50_arr[i] if ema50_arr[i] != 0 else 1.0
    row['ema21_to_ema50'] = ema21_arr[i] / ema50_arr[i] if ema50_arr[i] != 0 else 1.0
    row['ema_fan_width'] = abs(ema9_arr[i] - ema50_arr[i]) / entry_price if entry_price > 0 else 0.0
    row['emas_bullish_aligned'] = int(ema9_arr[i] > ema21_arr[i] > ema50_arr[i])
    row['emas_bearish_aligned'] = int(ema9_arr[i] < ema21_arr[i] < ema50_arr[i])
    row['ema9_slope_atr'] = (ema9_arr[i] - ema9_arr[i - 1]) / cur_atr if i > 0 else 0.0
    row['ema21_slope_atr'] = (ema21_arr[i] - ema21_arr[i - 1]) / cur_atr if i > 0 else 0.0
    row['price_momentum'] = (entry_price - ema50_arr[i]) / ema50_arr[i] if ema50_arr[i] != 0 else 0.0

    # --- Momentum ---
    row['rsi'] = rsi14_arr[i]
    row['rsi_normalized'] = rsi14_arr[i] / 100.0
    row['rsi_midpoint_dist'] = abs(rsi14_arr[i] - 50) / 50.0
    row['rsi_oversold'] = int(rsi14_arr[i] < 30)
    row['rsi_overbought'] = int(rsi14_arr[i] > 70)
    row['rsi_delta_1'] = rsi14_arr[i] - rsi14_arr[i - 1] if i > 0 and not np.isnan(rsi14_arr[i - 1]) else 0.0
    row['rsi_delta_3'] = (rsi14_arr[i] - rsi14_arr[i - 3]) / 3.0 if i >= 3 and not np.isnan(rsi14_arr[i - 3]) else 0.0
    row['macd_histogram'] = macd_hist_arr[i] if not np.isnan(macd_hist_arr[i]) else 0.0
    row['macd_hist_normalized'] = macd_hist_arr[i] / entry_price if not np.isnan(macd_hist_arr[i]) and entry_price > 0 else 0.0
    row['macd_signal_diff'] = (macd_line_arr[i] - macd_signal_arr[i]) if not np.isnan(macd_line_arr[i]) and not np.isnan(macd_signal_arr[i]) else 0.0
    row['adx'] = adx14_arr[i] if not np.isnan(adx14_arr[i]) else 0.0
    row['adx_normalized'] = adx14_arr[i] / 100.0 if not np.isnan(adx14_arr[i]) else 0.0
    row['adx_strong_trend'] = int(adx14_arr[i] > 25) if not np.isnan(adx14_arr[i]) else 0
    row['adx_delta_3'] = (adx14_arr[i] - adx14_arr[i - 3]) if i >= 3 and not np.isnan(adx14_arr[i]) and not np.isnan(adx14_arr[i - 3]) else 0.0

    # --- Volatility ---
    row['atr_normalized'] = cur_atr / entry_price if entry_price > 0 else 0.0
    row['bb_width_pct'] = bb_width_arr[i] / bb_middle[i] if not np.isnan(bb_width_arr[i]) and not np.isnan(bb_middle[i]) and bb_middle[i] > 0 else 0.0
    bb_range = bb_upper[i] - bb_lower[i]
    row['bb_position'] = (entry_price - bb_lower[i]) / bb_range if not np.isnan(bb_range) and bb_range > 0 else 0.5
    row['price_to_bb_upper'] = entry_price / bb_upper[i] if not np.isnan(bb_upper[i]) and bb_upper[i] > 0 else 1.0
    row['price_to_bb_lower'] = entry_price / bb_lower[i] if not np.isnan(bb_lower[i]) and bb_lower[i] > 0 else 1.0
    row['candle_range_atr'] = candle_range / cur_atr if cur_atr > 0 else 0.0
    row['candle_body_ratio'] = abs(cl[i] - op[i]) / candle_range if candle_range > 0 else 0.0
    row['upper_wick_ratio'] = (hi[i] - max(cl[i], op[i])) / candle_range if candle_range > 0 else 0.0
    row['lower_wick_ratio'] = (min(cl[i], op[i]) - lo[i]) / candle_range if candle_range > 0 else 0.0

    # --- Structure ---
    sh = struct['last_swing_high_price'][i]
    sl_price = struct['last_swing_low_price'][i]
    row['dist_to_swing_high'] = (sh - entry_price) / cur_atr if not np.isnan(sh) else 0.0
    row['dist_to_swing_low'] = (entry_price - sl_price) / cur_atr if not np.isnan(sl_price) else 0.0
    row['swing_range_atr'] = (sh - sl_price) / cur_atr if not np.isnan(sh) and not np.isnan(sl_price) else 0.0
    row['in_range'] = int(struct['in_range'][i])
    row['bars_since_swing_high'] = min(i - struct['last_swing_high_idx'][i], 100) if struct['last_swing_high_idx'][i] >= 0 else 100
    row['bars_since_swing_low'] = min(i - struct['last_swing_low_idx'][i], 100) if struct['last_swing_low_idx'][i] >= 0 else 100
    row['higher_highs'] = int(sh > struct['prev_swing_high_price'][i]) if not np.isnan(sh) and not np.isnan(struct['prev_swing_high_price'][i]) else 0
    row['lower_lows'] = int(sl_price < struct['prev_swing_low_price'][i]) if not np.isnan(sl_price) and not np.isnan(struct['prev_swing_low_price'][i]) else 0

    # --- Location ---
    sess_open = struct['session_open'][i]
    sess_high = struct['session_high'][i]
    sess_low = struct['session_low'][i]
    daily_o = struct['daily_open'][i]
    row['dist_from_session_open'] = (entry_price - sess_open) / cur_atr if not np.isnan(sess_open) else 0.0
    sess_range = sess_high - sess_low if not np.isnan(sess_high) and not np.isnan(sess_low) else 0
    row['session_range_position'] = (entry_price - sess_low) / sess_range if sess_range > 0 else 0.5
    row['dist_from_daily_open'] = (entry_price - daily_o) / cur_atr if not np.isnan(daily_o) else 0.0

    # --- Timing ---
    ts_pd = pd.Timestamp(ts_arr[i])
    row['hour'] = struct['hours'][i]
    row['day_of_week'] = ts_pd.dayofweek
    row['month'] = ts_pd.month
    row['is_london'] = int(struct['session_id'][i] == 1)
    row['is_ny'] = int(struct['session_id'][i] == 2)
    row['is_asia'] = int(struct['session_id'][i] == 0)

    # --- Volume ---
    row['volume_ratio'] = vol[i] / vol_sma20[i] if not np.isnan(vol_sma20[i]) and vol_sma20[i] > 0 else 1.0
    row['volume_normalized'] = np.log1p(vol[i])
    row['volume_expansion'] = int(vol[i] > 1.5 * vol_sma20[i]) if not np.isnan(vol_sma20[i]) and vol_sma20[i] > 0 else 0

    # --- Event metadata ---
    row['is_ema_bounce'] = int('BOUNCE' in event_type)
    row['is_bos_breakout'] = int(event_type == 'BOS_BREAKOUT')
    row['is_range_breakout'] = int(event_type == 'RANGE_BREAKOUT')
    row['is_sweep_reclaim'] = int(event_type == 'SWEEP_RECLAIM')
    row['is_momentum_expansion'] = int(event_type == 'MOMENTUM_EXPANSION')
    row['is_session_impulse'] = int(event_type == 'SESSION_IMPULSE')
    row['is_rsi_reversal'] = int(event_type == 'RSI_REVERSAL')
    row['is_ema_crossover'] = int(event_type == 'EMA_CROSSOVER')
    row['is_long'] = int(direction == 'long')

    # --- Event-specific ---
    row['evt_touch_depth'] = meta.get('touch_depth', 0.0)
    row['evt_breakout_dist'] = meta.get('breakout_dist', 0.0)
    row['evt_sweep_depth'] = meta.get('sweep_depth', 0.0)
    row['evt_expansion_ratio'] = meta.get('expansion_ratio', 0.0)
    row['evt_impulse_ratio'] = meta.get('impulse_ratio', 0.0)
    row['evt_ema_separation'] = meta.get('ema_separation', 0.0)
    row['evt_range_width'] = meta.get('range_width', 0.0)
    row['evt_ema_slope'] = meta.get('ema_slope_atr', 0.0)
    row['evt_rsi_delta'] = meta.get('rsi_delta', 0.0)

    # --- Trailing features ---
    if i >= 20:
        atr_window = atr14_arr[i - 19:i + 1]
        atr_window = atr_window[~np.isnan(atr_window)]
        row['atr_ratio_20'] = cur_atr / np.mean(atr_window) if len(atr_window) > 0 else 1.0
    else:
        row['atr_ratio_20'] = 1.0

    if i >= 20:
        vol_window = vol[i - 19:i + 1]
        row['volume_rank_20'] = float(np.mean(vol_window <= vol[i]))
    else:
        row['volume_rank_20'] = 0.5

    if i > 0 and vol[i - 1] > 0:
        row['volume_delta'] = vol[i] / vol[i - 1]
    else:
        row['volume_delta'] = 1.0

    # --- Commodity-specific (NG only) ---
    if commodity is not None and commodity.get("atr_sma50") is not None:
        c = commodity
        row['atr_expansion_50'] = cur_atr / c['atr_sma50'][i] if not np.isnan(c['atr_sma50'][i]) and c['atr_sma50'][i] > 0 else 1.0
        row['atr_percentile_rank'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['vol_cluster_high'] = min(c['vol_cluster_high'][i], 10)
        row['vol_cluster_low'] = min(c['vol_cluster_low'][i], 10)
        row['realized_vol'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['vol_of_vol'] = c['vol_of_vol_20'][i] if not np.isnan(c['vol_of_vol_20'][i]) else 0.0
        row['bb_squeeze_streak'] = min(c['bb_squeeze'][i], 15)
        row['narrow_range_streak'] = min(c['narrow_range_streak'][i], 10)
        row['bb_width_vs_avg'] = bb_width_arr[i] / c['bb_width_sma50'][i] if not np.isnan(bb_width_arr[i]) and not np.isnan(c['bb_width_sma50'][i]) and c['bb_width_sma50'][i] > 0 else 1.0
        row['consec_up_closes'] = min(c['consec_up'][i], 10)
        row['consec_down_closes'] = min(c['consec_down'][i], 10)
        row['lr_slope_24h'] = c['lr_slope_24'][i] if not np.isnan(c['lr_slope_24'][i]) else 0.0
        row['lr_slope_48h'] = c['lr_slope_48'][i] if not np.isnan(c['lr_slope_48'][i]) else 0.0
        row['di_ratio'] = c['di_ratio'][i] if not np.isnan(c['di_ratio'][i]) else 1.0
        row['is_heating_season'] = c['is_heating_season'][i]
        row['is_thursday'] = c['is_thursday'][i]
        row['hours_since_report'] = min(c['hours_since_report'][i], 168) / 168.0 if not np.isnan(c['hours_since_report'][i]) else 0.5
        row['is_report_window'] = c['is_report_window'][i]


    # --- Commodity-specific (OIL_CRUDE) ---
    if commodity is not None and commodity.get('realized_vol_5') is not None and commodity.get('_type') is None:
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_eia'] = min(c['hours_since_eia'][i], 168) / 168.0 if not np.isnan(c['hours_since_eia'][i]) else 0.5
        row['di_ratio'] = c['di_ratio'][i] if not np.isnan(c['di_ratio'][i]) else 1.0


    # --- Commodity-specific (GOLD — GOI model) ---
    if commodity is not None and commodity.get('_type') == 'GOLD':
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_london_am_fix'] = c['hours_since_london_am_fix'][i]
        row['hours_since_london_pm_fix'] = c['hours_since_london_pm_fix'][i]
        row['hours_since_comex_open'] = c['hours_since_comex_open'][i]
        row['is_nfp_week'] = c['is_nfp_week'][i]
        row['daily_vwap_dist'] = c['daily_vwap_dist'][i]

    # --- Commodity-specific (SILVER — SILVIO model) ---
    if commodity is not None and commodity.get('_type') == 'SILVER':
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_london_silver_fix'] = c['hours_since_london_silver_fix'][i]
        row['hours_since_comex_open'] = c['hours_since_comex_open'][i]
        row['is_nfp_week'] = c['is_nfp_week'][i]
        row['daily_vwap_dist'] = c['daily_vwap_dist'][i]

    # --- FX-specific (EURUSD — RUS model) ---
    if commodity is not None and commodity.get('_type') == 'EURUSD':
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_london_open'] = c['hours_since_london_open'][i]
        row['hours_since_ny_open'] = c['hours_since_ny_open'][i]
        row['is_london_ny_overlap'] = c['is_london_ny_overlap'][i]
        row['is_nfp_week'] = c['is_nfp_week'][i]
        row['daily_vwap_dist'] = c['daily_vwap_dist'][i]
        row['is_month_end'] = c['is_month_end'][i]
        row['is_quarter_end'] = c['is_quarter_end'][i]
        row['prior_day_close_dist'] = (cl[i] - c['prior_day_close'][i]) / cur_atr_val if not np.isnan(c['prior_day_close'][i]) and cur_atr_val > 0 else 0.0
        row['is_london_close_window'] = c['is_london_close_window'][i]

    # --- Index-specific (US500 — QUINI model) ---
    if commodity is not None and commodity.get('_type') == 'US500':
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_us_open'] = c['hours_since_us_open'][i]
        row['hours_since_us_close'] = c['hours_since_us_close'][i]
        row['is_us_market_hours'] = c['is_us_market_hours'][i]
        row['is_nfp_week'] = c['is_nfp_week'][i]
        row['daily_vwap_dist'] = c['daily_vwap_dist'][i]
        row['is_month_end'] = c['is_month_end'][i]
        row['is_quarter_end'] = c['is_quarter_end'][i]
        row['di_ratio'] = c['di_ratio'][i] if not np.isnan(c['di_ratio'][i]) else 1.0
        row['prior_day_close_dist'] = (cl[i] - c['prior_day_close'][i]) / cur_atr_val if not np.isnan(c['prior_day_close'][i]) and cur_atr_val > 0 else 0.0

    # --- Commodity-specific (COPPER — COOP model) ---
    if commodity is not None and commodity.get('_type') == 'COPPER':
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_lme_official'] = c['hours_since_lme_official'][i]
        row['hours_since_lme_kerb_close'] = c['hours_since_lme_kerb_close'][i]
        row['hours_since_comex_open'] = c['hours_since_comex_open'][i]
        row['is_nfp_week'] = c['is_nfp_week'][i]
        row['daily_vwap_dist'] = c['daily_vwap_dist'][i]

    # --- FX-specific (GBPUSD — LIBRA / USDJPY — YENI / AUDUSD — DUS models, same features as EURUSD) ---
    if commodity is not None and commodity.get('_type') in ('GBPUSD', 'USDJPY', 'AUDUSD'):
        c = commodity
        cur_atr_val = atr14_arr[i]
        row['realized_vol_5'] = c['realized_vol_5'][i] if not np.isnan(c['realized_vol_5'][i]) else 0.0
        row['realized_vol_20'] = c['realized_vol_20'][i] if not np.isnan(c['realized_vol_20'][i]) else 0.0
        row['atr_percentile_50'] = c['atr_percentile_50'][i] if not np.isnan(c['atr_percentile_50'][i]) else 0.5
        row['atr_expansion'] = c['atr_expansion'][i] if not np.isnan(c['atr_expansion'][i]) else 1.0
        row['vol_of_vol'] = c['vol_of_vol'][i] if not np.isnan(c['vol_of_vol'][i]) else 0.0
        row['squeeze_streak'] = min(c['squeeze_streak'][i], 20)
        row['vol_regime'] = c['vol_regime'][i]
        row['prior_day_high_dist'] = (cl[i] - c['prior_day_high'][i]) / cur_atr_val if not np.isnan(c['prior_day_high'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_low_dist'] = (cl[i] - c['prior_day_low'][i]) / cur_atr_val if not np.isnan(c['prior_day_low'][i]) and cur_atr_val > 0 else 0.0
        row['prior_day_range_pct'] = c['prior_day_range'][i] if not np.isnan(c['prior_day_range'][i]) else 0.0
        row['opening_range_pct'] = (c['opening_range_high'][i] - c['opening_range_low'][i]) / cur_atr_val if not np.isnan(c['opening_range_high'][i]) and not np.isnan(c['opening_range_low'][i]) and cur_atr_val > 0 else 0.0
        row['range_compression'] = c['range_compression'][i] if not np.isnan(c['range_compression'][i]) else 1.0
        row['hours_since_london_open'] = c['hours_since_london_open'][i]
        row['hours_since_ny_open'] = c['hours_since_ny_open'][i]
        row['is_london_ny_overlap'] = c['is_london_ny_overlap'][i]
        row['is_nfp_week'] = c['is_nfp_week'][i]
        row['daily_vwap_dist'] = c['daily_vwap_dist'][i]
        row['is_month_end'] = c['is_month_end'][i]
        row['is_quarter_end'] = c['is_quarter_end'][i]
        row['prior_day_close_dist'] = (cl[i] - c['prior_day_close'][i]) / cur_atr_val if not np.isnan(c['prior_day_close'][i]) and cur_atr_val > 0 else 0.0
        row['is_london_close_window'] = c['is_london_close_window'][i]

    # --- year (included in NG model feature set) ---
    if commodity is not None:
        row['year'] = pd.Timestamp(ts_arr[i]).year

    return row


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN SERVICE CLASS
# ═══════════════════════════════════════════════════════════════════════════════

class EventEntryPredictionService:
    """
    Loads GASBERT + USOII + LOI + GOI + SILVIO + RUS + DUS models at init, provides predict(instrument) method.
    """

    def __init__(self):
        self.models = {}
        self.metadata = {}
        self._load_models()

    def _load_models(self):
        """Load all XGBoost models from /var/ml-models/ at startup."""
        model_dir = Config.MODEL_DIR

        # --- GASBERT (Natural Gas) ---
        ng_meta_path = os.path.join(model_dir, 'metadata_final_naturalgas.json')
        if os.path.exists(ng_meta_path):
            with open(ng_meta_path) as f:
                self.metadata['NATURALGAS'] = json.load(f)

            # MOMENTUM_EXPANSION classifier
            me_cls_path = os.path.join(model_dir, 'final_naturalgas_momentum_expansion_cls.json')
            me_cls = xgb.Booster()
            me_cls.load_model(me_cls_path)
            # SWEEP_RECLAIM classifier
            sr_cls_path = os.path.join(model_dir, 'final_naturalgas_sweep_reclaim_cls.json')
            sr_cls = xgb.Booster()
            sr_cls.load_model(sr_cls_path)
            # SWEEP_RECLAIM regressor
            sr_reg_path = os.path.join(model_dir, 'final_naturalgas_sweep_reclaim_reg.json')
            sr_reg = xgb.Booster()
            sr_reg.load_model(sr_reg_path)

            self.models['NATURALGAS'] = {
                'MOMENTUM_EXPANSION': {'cls': me_cls},
                'SWEEP_RECLAIM': {'cls': sr_cls, 'reg': sr_reg},
            }
            logger.info(f"GASBERT models loaded: ME cls, SR cls+reg ({len(self.metadata['NATURALGAS']['features'])} features)")
        else:
            logger.warning(f"GASBERT metadata not found at {ng_meta_path}")

        # --- USOII (US100) ---
        us_meta_path = os.path.join(model_dir, 'metadata_event_entry_us100.json')
        if os.path.exists(us_meta_path):
            with open(us_meta_path) as f:
                self.metadata['US100'] = json.load(f)

            us_model_path = os.path.join(model_dir, 'xgb_event_entry_us100.json')
            us_cls = xgb.Booster()
            us_cls.load_model(us_model_path)

            self.models['US100'] = {'classifier': us_cls}
            logger.info(f"USOII model loaded: classifier ({len(self.metadata['US100']['feature_names'])} features)")
        else:
            logger.warning(f"USOII metadata not found at {us_meta_path}")

        # --- LOI (OIL_CRUDE) ---
        oc_meta_path = os.path.join(model_dir, 'metadata_event_entry_oil_crude.json')
        if os.path.exists(oc_meta_path):
            with open(oc_meta_path) as f:
                self.metadata['OIL_CRUDE'] = json.load(f)

            oc_model_path = os.path.join(model_dir, 'xgb_event_entry_oil_crude.json')
            oc_cls = xgb.Booster()
            oc_cls.load_model(oc_model_path)

            self.models['OIL_CRUDE'] = {'classifier': oc_cls}
            logger.info(f"LOI model loaded: classifier ({len(self.metadata['OIL_CRUDE']['feature_names'])} features)")
        else:
            logger.warning(f"LOI metadata not found at {oc_meta_path}")

        # --- GOI (GOLD) ---
        gold_meta_path = os.path.join(model_dir, 'metadata_event_entry_gold.json')
        if os.path.exists(gold_meta_path):
            with open(gold_meta_path) as f:
                self.metadata['GOLD'] = json.load(f)
            gold_model_path = os.path.join(model_dir, 'xgb_event_entry_gold.json')
            gold_cls = xgb.Booster()
            gold_cls.load_model(gold_model_path)
            self.models['GOLD'] = {'classifier': gold_cls}
            logger.info(f"GOI model loaded: classifier ({len(self.metadata['GOLD']['feature_names'])} features)")
        else:
            logger.warning(f"GOI metadata not found at {gold_meta_path}")

        # --- SILVIO (SILVER) ---
        silver_meta_path = os.path.join(model_dir, 'metadata_event_entry_silver.json')
        if os.path.exists(silver_meta_path):
            with open(silver_meta_path) as f:
                self.metadata['SILVER'] = json.load(f)
            silver_model_path = os.path.join(model_dir, 'xgb_event_entry_silver.json')
            silver_cls = xgb.Booster()
            silver_cls.load_model(silver_model_path)
            self.models['SILVER'] = {'classifier': silver_cls}
            logger.info(f"SILVIO model loaded: classifier ({len(self.metadata['SILVER']['feature_names'])} features)")
        else:
            logger.warning(f"SILVIO metadata not found at {silver_meta_path}")

        # --- RUS (EURUSD) ---
        eur_meta_path = os.path.join(model_dir, 'metadata_event_entry_eurusd.json')
        if os.path.exists(eur_meta_path):
            with open(eur_meta_path) as f:
                self.metadata['EURUSD'] = json.load(f)
            eur_model_path = os.path.join(model_dir, 'xgb_event_entry_eurusd.json')
            eur_cls = xgb.Booster()
            eur_cls.load_model(eur_model_path)
            self.models['EURUSD'] = {'classifier': eur_cls}
            logger.info(f"RUS model loaded: classifier ({len(self.metadata['EURUSD']['feature_names'])} features)")
        else:
            logger.warning(f"RUS metadata not found at {eur_meta_path}")

        # --- QUINI (US500) ---
        us500_meta_path = os.path.join(model_dir, 'metadata_event_entry_us500.json')
        if os.path.exists(us500_meta_path):
            with open(us500_meta_path) as f:
                self.metadata['US500'] = json.load(f)
            us500_model_path = os.path.join(model_dir, 'xgb_event_entry_us500.json')
            us500_cls = xgb.Booster()
            us500_cls.load_model(us500_model_path)
            self.models['US500'] = {'classifier': us500_cls}
            logger.info(f"QUINI model loaded: classifier ({len(self.metadata['US500']['feature_names'])} features)")
        else:
            logger.warning(f"QUINI metadata not found at {us500_meta_path}")

        # --- LIBRA (GBPUSD) ---
        gbpusd_meta_path = os.path.join(model_dir, 'metadata_event_entry_gbpusd.json')
        if os.path.exists(gbpusd_meta_path):
            with open(gbpusd_meta_path) as f:
                self.metadata['GBPUSD'] = json.load(f)
            gbpusd_model_path = os.path.join(model_dir, 'xgb_event_entry_gbpusd.json')
            gbpusd_cls = xgb.Booster()
            gbpusd_cls.load_model(gbpusd_model_path)
            self.models['GBPUSD'] = {'classifier': gbpusd_cls}
            logger.info(f"LIBRA model loaded: classifier ({len(self.metadata['GBPUSD']['feature_names'])} features)")
        else:
            logger.warning(f"LIBRA metadata not found at {gbpusd_meta_path}")

        # --- COOP (COPPER) ---
        copper_meta_path = os.path.join(model_dir, 'metadata_event_entry_copper.json')
        if os.path.exists(copper_meta_path):
            with open(copper_meta_path) as f:
                self.metadata['COPPER'] = json.load(f)
            copper_model_path = os.path.join(model_dir, 'xgb_event_entry_copper.json')
            copper_cls = xgb.Booster()
            copper_cls.load_model(copper_model_path)
            self.models['COPPER'] = {'classifier': copper_cls}
            logger.info(f"COOP model loaded: classifier ({len(self.metadata['COPPER']['feature_names'])} features)")
        else:
            logger.warning(f"COOP metadata not found at {copper_meta_path}")

        # --- YENI (USDJPY) ---
        usdjpy_meta_path = os.path.join(model_dir, 'metadata_event_entry_usdjpy.json')
        if os.path.exists(usdjpy_meta_path):
            with open(usdjpy_meta_path) as f:
                self.metadata['USDJPY'] = json.load(f)
            usdjpy_model_path = os.path.join(model_dir, 'xgb_event_entry_usdjpy.json')
            usdjpy_cls = xgb.Booster()
            usdjpy_cls.load_model(usdjpy_model_path)
            self.models['USDJPY'] = {'classifier': usdjpy_cls}
            logger.info(f"YENI model loaded: classifier ({len(self.metadata['USDJPY']['feature_names'])} features)")
        else:
            logger.warning(f"YENI metadata not found at {usdjpy_meta_path}")

        # --- DUS (AUDUSD) ---
        audusd_meta_path = os.path.join(model_dir, 'metadata_event_entry_audusd.json')
        if os.path.exists(audusd_meta_path):
            with open(audusd_meta_path) as f:
                self.metadata['AUDUSD'] = json.load(f)
            audusd_model_path = os.path.join(model_dir, 'xgb_event_entry_audusd.json')
            audusd_cls = xgb.Booster()
            audusd_cls.load_model(audusd_model_path)
            self.models['AUDUSD'] = {'classifier': audusd_cls}
            logger.info(f"DUS model loaded: classifier ({len(self.metadata['AUDUSD']['feature_names'])} features)")
        else:
            logger.warning(f"DUS metadata not found at {audusd_meta_path}")


    def _fetch_candles(self, instrument, limit=CANDLE_FETCH_LIMIT):
        """Fetch last N H1 candles from database."""
        conn = pyodbc.connect(Config.DB_CONNECTION_STRING)
        query = f"""
            SELECT TOP {limit}
                timestamp, open_price, high_price, low_price, close_price, volume
            FROM historical_candles
            WHERE epic = ? AND resolution = 'HOUR'
            ORDER BY timestamp DESC
        """
        df = pd.read_sql(query, conn, params=[instrument])
        conn.close()
        if len(df) == 0:
            raise ValueError(f"No candles found for {instrument}")
        df = df.sort_values('timestamp').reset_index(drop=True)
        return df

    def predict(self, instrument):
        """
        Main prediction entry point.
        Returns rich response dict.
        """
        t0 = time.time()

        if instrument not in self.models:
            return {
                'success': False,
                'instrument': instrument,
                'reason': f'No models loaded for {instrument}',
            }

        # 1. Fetch candles
        try:
            df = self._fetch_candles(instrument)
        except Exception as e:
            logger.error(f"Failed to fetch candles for {instrument}: {e}")
            return {
                'success': False,
                'instrument': instrument,
                'reason': f'Candle fetch failed: {str(e)}',
            }

        N = len(df)
        if N < WARMUP + 20:
            return {
                'success': False,
                'instrument': instrument,
                'reason': f'Not enough candles: {N} (need {WARMUP + 20})',
            }

        ts_arr = df['timestamp'].values
        op = df['open_price'].values.astype(np.float64)
        hi = df['high_price'].values.astype(np.float64)
        lo = df['low_price'].values.astype(np.float64)
        cl = df['close_price'].values.astype(np.float64)
        vol = df['volume'].values.astype(np.float64)

        # 2. Compute indicators
        ema9_arr = ema(cl, 9)
        ema21_arr = ema(cl, 21)
        ema50_arr = ema(cl, 50)
        rsi14_arr = rsi(cl, 14)
        atr14_arr = atr(hi, lo, cl, 14)
        adx14_arr, plus_di14_arr, minus_di14_arr = adx(hi, lo, cl, 14)
        bb_upper, bb_mid, bb_lower, bb_w = bollinger(cl, 20, 2.0)
        macd_l, macd_s, macd_h = macd_calc(cl, 12, 26, 9)
        vol_sma20 = volume_sma(vol, 20)

        # 3. Compute structure
        struct = compute_structure(hi, lo, cl, op, ts_arr, N)

        # 4. Commodity features (NG and OIL_CRUDE)
        commodity = None
        if instrument == 'NATURALGAS':
            commodity = compute_commodity_features_ng(
                hi, lo, cl, ts_arr, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument == 'OIL_CRUDE':
            commodity = compute_commodity_features_oil_crude(
                hi, lo, cl, ts_arr, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument == 'GOLD':
            commodity = compute_commodity_features_gold(
                hi, lo, cl, ts_arr, vol, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument == 'SILVER':
            commodity = compute_commodity_features_silver(
                hi, lo, cl, ts_arr, vol, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument == 'EURUSD':
            commodity = compute_fx_features_eurusd(
                hi, lo, cl, ts_arr, vol, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument == 'US500':
            commodity = compute_index_features_us500(
                hi, lo, cl, ts_arr, vol, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument == 'COPPER':
            commodity = compute_commodity_features_copper(
                hi, lo, cl, ts_arr, vol, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
        elif instrument in ('GBPUSD', 'USDJPY', 'AUDUSD'):
            commodity = compute_fx_features_eurusd(
                hi, lo, cl, ts_arr, vol, atr14_arr, bb_w, plus_di14_arr, minus_di14_arr, N
            )
            commodity['_type'] = instrument

        # 5. Detect events on LATEST candle
        last_idx = N - 1
        entry_price = float(cl[last_idx])
        latest_candle_time = str(pd.Timestamp(ts_arr[last_idx]))

        if instrument == 'NATURALGAS':
            allowed_events = {'MOMENTUM_EXPANSION', 'SWEEP_RECLAIM'}
        elif instrument == 'OIL_CRUDE':
            # LOI: skip BOS_BREAKOUT and RANGE_BREAKOUT (PF < 1.05 on test)
            allowed_events = {
                'MOMENTUM_EXPANSION', 'SESSION_IMPULSE',
                'EMA9_BOUNCE', 'EMA21_BOUNCE', 'EMA50_BOUNCE',
                'SWEEP_RECLAIM', 'EMA_CROSSOVER', 'RSI_REVERSAL',
            }
        elif instrument == 'GOLD':
            allowed_events = None  # all 10 events for GOI
        elif instrument == 'SILVER':
            allowed_events = {
                'MOMENTUM_EXPANSION', 'SWEEP_RECLAIM',
                'EMA9_BOUNCE', 'EMA21_BOUNCE', 'EMA50_BOUNCE',
                'BOS_BREAKOUT', 'RANGE_BREAKOUT', 'EMA_CROSSOVER',
            }
        elif instrument == 'EURUSD':
            allowed_events = None  # all 10 events for RUS
        elif instrument == 'US500':
            allowed_events = None  # all 10 events for QUINI
        elif instrument == 'GBPUSD':
            allowed_events = None  # all 10 events for LIBRA
        elif instrument == 'COPPER':
            allowed_events = None  # all 10 events for COOP
        elif instrument == 'USDJPY':
            allowed_events = None  # all 10 events for YENI
        elif instrument == 'AUDUSD':
            allowed_events = None  # all 10 events for DUS
        else:
            allowed_events = None  # all 8 for US100

        raw_events = detect_events_on_candle(
            last_idx, hi, lo, cl, op, atr14_arr, rsi14_arr,
            ema9_arr, ema21_arr, ema50_arr, adx14_arr, struct,
            event_types_allowed=allowed_events,
        )

        detected_event_names = [e[0] for e in raw_events]

        if not raw_events:
            elapsed = time.time() - t0
            logger.info(f"[{instrument}] No events detected on latest candle ({elapsed:.2f}s)")
            return {
                'success': True,
                'instrument': instrument,
                'model': self._model_name(instrument),
                'should_enter': False,
                'direction': None,
                'event_type': None,
                'score': None,
                'threshold_used': None,
                'regression_value': None,
                'entry_price': entry_price,
                'latest_candle_time': latest_candle_time,
                'reason': 'No events detected on latest candle',
                'detected_events': [],
            }

        # 6. Extract features and score each event
        if instrument == 'NATURALGAS':
            result = self._score_gasbert(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr, commodity,
                entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'OIL_CRUDE':
            result = self._score_loi(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'GOLD':
            result = self._score_goi(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'SILVER':
            result = self._score_silvio(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'EURUSD':
            result = self._score_rus(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'US500':
            result = self._score_quini(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'GBPUSD':
            result = self._score_libra(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'COPPER':
            result = self._score_coop(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'USDJPY':
            result = self._score_yeni(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        elif instrument == 'AUDUSD':
            result = self._score_dus(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity, entry_price, latest_candle_time, detected_event_names,
            )
        else:
            result = self._score_usoii(
                raw_events, last_idx, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                entry_price, latest_candle_time, detected_event_names,
            )

        elapsed = time.time() - t0
        logger.info(
            f"[{instrument}] Prediction complete in {elapsed:.2f}s: "
            f"enter={result['should_enter']}, events={detected_event_names}"
        )
        return result

    def _score_gasbert(self, raw_events, i, hi, lo, cl, op, vol,
                       ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                       adx14_arr, plus_di14_arr, minus_di14_arr,
                       bb_upper, bb_mid, bb_lower, bb_w,
                       macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                       commodity, entry_price, latest_candle_time,
                       detected_event_names):
        """Score events using GASBERT dual-model hybrid."""

        feature_names = self.metadata['NATURALGAS']['features']
        best_result = None

        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )

            # Build DMatrix with correct feature order
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)

            group_models = self.models['NATURALGAS'].get(event_type)
            if group_models is None:
                continue

            if event_type == 'MOMENTUM_EXPANSION':
                # Pure classifier gate: cls > 0.55
                cls_score = float(group_models['cls'].predict(dmat)[0])
                threshold = 0.55
                passed = cls_score > threshold

                if passed and (best_result is None or cls_score > best_result.get('score', 0)):
                    best_result = {
                        'success': True,
                        'instrument': 'NATURALGAS',
                        'model': 'GASBERT_DualEvent_Hybrid_v0',
                        'should_enter': True,
                        'direction': 'BUY' if direction == 'long' else 'SELL',
                        'event_type': event_type,
                        'score': round(cls_score, 4),
                        'threshold_used': threshold,
                        'regression_value': None,
                        'entry_price': entry_price,
                        'latest_candle_time': latest_candle_time,
                        'reason': f'MOMENTUM_EXPANSION classifier passed ({cls_score:.4f} > {threshold})',
                        'detected_events': detected_event_names,
                    }
                elif not passed:
                    logger.info(f"  MOMENTUM_EXPANSION cls={cls_score:.4f} < {threshold} — rejected")

            elif event_type == 'SWEEP_RECLAIM':
                # Dual gate: regressor MFE > 0.943 AND classifier > 0.52
                cls_score = float(group_models['cls'].predict(dmat)[0])
                reg_value = float(group_models['reg'].predict(dmat)[0])
                cls_threshold = 0.52
                reg_threshold = self.metadata['NATURALGAS']['groups']['SWEEP_RECLAIM']['reg_threshold']  # 0.942926

                passed = reg_value > reg_threshold and cls_score > cls_threshold

                if passed and (best_result is None or cls_score > best_result.get('score', 0)):
                    best_result = {
                        'success': True,
                        'instrument': 'NATURALGAS',
                        'model': 'GASBERT_DualEvent_Hybrid_v0',
                        'should_enter': True,
                        'direction': 'BUY' if direction == 'long' else 'SELL',
                        'event_type': event_type,
                        'score': round(cls_score, 4),
                        'threshold_used': cls_threshold,
                        'regression_value': round(reg_value, 4),
                        'entry_price': entry_price,
                        'latest_candle_time': latest_candle_time,
                        'reason': f'SWEEP_RECLAIM passed dual gate (cls={cls_score:.4f} > {cls_threshold}, reg={reg_value:.4f} > {reg_threshold:.4f})',
                        'detected_events': detected_event_names,
                    }
                elif not passed:
                    logger.info(f"  SWEEP_RECLAIM cls={cls_score:.4f}, reg={reg_value:.4f} — rejected (need cls>{cls_threshold}, reg>{reg_threshold:.4f})")

        if best_result is not None:
            return best_result

        # No event passed thresholds
        return {
            'success': True,
            'instrument': 'NATURALGAS',
            'model': 'GASBERT_DualEvent_Hybrid_v0',
            'should_enter': False,
            'direction': None,
            'event_type': None,
            'score': None,
            'threshold_used': None,
            'regression_value': None,
            'entry_price': entry_price,
            'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none passed threshold gates: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_usoii(self, raw_events, i, hi, lo, cl, op, vol,
                     ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                     adx14_arr, plus_di14_arr, minus_di14_arr,
                     bb_upper, bb_mid, bb_lower, bb_w,
                     macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                     entry_price, latest_candle_time, detected_event_names):
        """Score events using USOII single classifier."""

        feature_names = self.metadata['US100']['feature_names']
        threshold = 0.50
        classifier = self.models['US100']['classifier']

        best_score = -1
        best_result = None

        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=None,
            )

            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])

            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True,
                    'instrument': 'US100',
                    'model': 'USOII_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4),
                    'threshold_used': threshold,
                    'regression_value': None,
                    'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }

        if best_result is not None:
            return best_result

        # No event passed threshold
        return {
            'success': True,
            'instrument': 'US100',
            'model': 'USOII_GlobalEvent_Classifier_v0',
            'should_enter': False,
            'direction': None,
            'event_type': None,
            'score': None,
            'threshold_used': None,
            'regression_value': None,
            'entry_price': entry_price,
            'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }


    # LOI event-specific thresholds (from per-event-type analysis)
    LOI_EVENT_THRESHOLDS = {
        'MOMENTUM_EXPANSION': 0.60,  # PF 1.38 @0.60 (50 trades test)
        'SESSION_IMPULSE':    0.55,  # Momentum group PF 1.32 @0.55
        'EMA21_BOUNCE':       0.45,  # PF 1.30 @0.45 (686 trades test)
        'EMA9_BOUNCE':        0.45,  # PF 1.19 @0.45 (1189 trades test)
        'EMA50_BOUNCE':       0.50,  # PF 1.16 @0.50 (227 trades test)
        'SWEEP_RECLAIM':      0.55,  # PF 1.13 @0.55 (356 trades test)
        'EMA_CROSSOVER':      0.55,  # Limited data, conservative threshold
        'RSI_REVERSAL':       0.55,  # Weakest event type, conservative threshold
    }
    # BOS_BREAKOUT: SKIPPED (PF 0.92 — losing)
    # RANGE_BREAKOUT: SKIPPED (PF 1.04 — marginal, structural group PF 0.98)

    def _score_loi(self, raw_events, i, hi, lo, cl, op, vol,
                   ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                   adx14_arr, plus_di14_arr, minus_di14_arr,
                   bb_upper, bb_mid, bb_lower, bb_w,
                   macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                   commodity, entry_price, latest_candle_time,
                   detected_event_names):
        """Score events using LOI global classifier with event-specific thresholds."""

        feature_names = self.metadata['OIL_CRUDE']['feature_names']
        classifier = self.models['OIL_CRUDE']['classifier']

        best_score = -1
        best_result = None

        for event_type, direction, meta in raw_events:
            # Get event-specific threshold (skip if not in threshold map)
            threshold = self.LOI_EVENT_THRESHOLDS.get(event_type)
            if threshold is None:
                logger.debug(f"  LOI: skipping {event_type} (not in threshold map)")
                continue

            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )

            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])

            logger.info(f"  LOI: {event_type} {direction} score={score:.4f} threshold={threshold}")

            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True,
                    'instrument': 'OIL_CRUDE',
                    'model': 'LOI_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4),
                    'threshold_used': threshold,
                    'regression_value': None,
                    'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} passed event-specific gate ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }

        if best_result is not None:
            return best_result

        # No event passed threshold
        return {
            'success': True,
            'instrument': 'OIL_CRUDE',
            'model': 'LOI_GlobalEvent_Classifier_v0',
            'should_enter': False,
            'direction': None,
            'event_type': None,
            'score': None,
            'threshold_used': None,
            'regression_value': None,
            'entry_price': entry_price,
            'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none passed event-specific thresholds: {detected_event_names}',
            'detected_events': detected_event_names,
        }


    def _score_goi(self, raw_events, i, hi, lo, cl, op, vol,
                   ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                   adx14_arr, plus_di14_arr, minus_di14_arr,
                   bb_upper, bb_mid, bb_lower, bb_w,
                   macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                   commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using GOI single classifier."""
        feature_names = self.metadata['GOLD']['feature_names']
        threshold = self.metadata['GOLD'].get('selected_threshold', 0.45)
        classifier = self.models['GOLD']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  GOI: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'GOLD',
                    'model': 'GOI_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'GOLD',
            'model': 'GOI_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_silvio(self, raw_events, i, hi, lo, cl, op, vol,
                      ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                      adx14_arr, plus_di14_arr, minus_di14_arr,
                      bb_upper, bb_mid, bb_lower, bb_w,
                      macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                      commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using SILVIO single classifier."""
        feature_names = self.metadata['SILVER']['feature_names']
        threshold = self.metadata['SILVER'].get('selected_threshold', 0.50)
        classifier = self.models['SILVER']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  SILVIO: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'SILVER',
                    'model': 'SILVIO_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'SILVER',
            'model': 'SILVIO_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_rus(self, raw_events, i, hi, lo, cl, op, vol,
                   ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                   adx14_arr, plus_di14_arr, minus_di14_arr,
                   bb_upper, bb_mid, bb_lower, bb_w,
                   macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                   commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using RUS single classifier."""
        feature_names = self.metadata['EURUSD']['feature_names']
        threshold = self.metadata['EURUSD'].get('selected_threshold', 0.55)
        classifier = self.models['EURUSD']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  RUS: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'EURUSD',
                    'model': 'RUS_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'EURUSD',
            'model': 'RUS_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_quini(self, raw_events, i, hi, lo, cl, op, vol,
                     ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                     adx14_arr, plus_di14_arr, minus_di14_arr,
                     bb_upper, bb_mid, bb_lower, bb_w,
                     macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                     commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using QUINI single classifier."""
        feature_names = self.metadata['US500']['feature_names']
        threshold = self.metadata['US500'].get('selected_threshold', 0.55)
        classifier = self.models['US500']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  QUINI: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'US500',
                    'model': 'QUINI_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'US500',
            'model': 'QUINI_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_libra(self, raw_events, i, hi, lo, cl, op, vol,
                     ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                     adx14_arr, plus_di14_arr, minus_di14_arr,
                     bb_upper, bb_mid, bb_lower, bb_w,
                     macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                     commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using LIBRA single classifier."""
        feature_names = self.metadata['GBPUSD']['feature_names']
        threshold = self.metadata['GBPUSD'].get('selected_threshold', 0.55)
        classifier = self.models['GBPUSD']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  LIBRA: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'GBPUSD',
                    'model': 'LIBRA_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'GBPUSD',
            'model': 'LIBRA_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_coop(self, raw_events, i, hi, lo, cl, op, vol,
                    ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                    adx14_arr, plus_di14_arr, minus_di14_arr,
                    bb_upper, bb_mid, bb_lower, bb_w,
                    macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                    commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using COOP single classifier."""
        feature_names = self.metadata['COPPER']['feature_names']
        threshold = self.metadata['COPPER'].get('selected_threshold', 0.60)
        classifier = self.models['COPPER']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  COOP: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'COPPER',
                    'model': 'COOP_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'COPPER',
            'model': 'COOP_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_yeni(self, raw_events, i, hi, lo, cl, op, vol,
                    ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                    adx14_arr, plus_di14_arr, minus_di14_arr,
                    bb_upper, bb_mid, bb_lower, bb_w,
                    macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                    commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using YENI single classifier."""
        feature_names = self.metadata['USDJPY']['feature_names']
        threshold = self.metadata['USDJPY'].get('selected_threshold', 0.50)
        classifier = self.models['USDJPY']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  YENI: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'USDJPY',
                    'model': 'YENI_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'USDJPY',
            'model': 'YENI_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _score_dus(self, raw_events, i, hi, lo, cl, op, vol,
                    ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                    adx14_arr, plus_di14_arr, minus_di14_arr,
                    bb_upper, bb_mid, bb_lower, bb_w,
                    macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                    commodity, entry_price, latest_candle_time, detected_event_names):
        """Score events using DUS single classifier."""
        feature_names = self.metadata['AUDUSD']['feature_names']
        threshold = self.metadata['AUDUSD'].get('selected_threshold', 0.50)
        classifier = self.models['AUDUSD']['classifier']
        best_score = -1
        best_result = None
        for event_type, direction, meta in raw_events:
            features = extract_features(
                i, event_type, direction, meta, hi, lo, cl, op, vol,
                ema9_arr, ema21_arr, ema50_arr, rsi14_arr, atr14_arr,
                adx14_arr, plus_di14_arr, minus_di14_arr,
                bb_upper, bb_mid, bb_lower, bb_w,
                macd_l, macd_s, macd_h, vol_sma20, struct, ts_arr,
                commodity=commodity,
            )
            feat_values = [features.get(f, 0.0) for f in feature_names]
            dmat = xgb.DMatrix(np.array([feat_values]), feature_names=feature_names)
            score = float(classifier.predict(dmat)[0])
            logger.info(f"  DUS: {event_type} {direction} score={score:.4f} threshold={threshold}")
            if score > threshold and score > best_score:
                best_score = score
                best_result = {
                    'success': True, 'instrument': 'AUDUSD',
                    'model': 'DUS_GlobalEvent_Classifier_v0',
                    'should_enter': True,
                    'direction': 'BUY' if direction == 'long' else 'SELL',
                    'event_type': event_type,
                    'score': round(score, 4), 'threshold_used': threshold,
                    'regression_value': None, 'entry_price': entry_price,
                    'latest_candle_time': latest_candle_time,
                    'reason': f'{event_type} classifier passed ({score:.4f} > {threshold})',
                    'detected_events': detected_event_names,
                }
        if best_result is not None:
            return best_result
        return {
            'success': True, 'instrument': 'AUDUSD',
            'model': 'DUS_GlobalEvent_Classifier_v0',
            'should_enter': False, 'direction': None, 'event_type': None,
            'score': None, 'threshold_used': None, 'regression_value': None,
            'entry_price': entry_price, 'latest_candle_time': latest_candle_time,
            'reason': f'Events detected but none above threshold {threshold}: {detected_event_names}',
            'detected_events': detected_event_names,
        }

    def _model_name(self, instrument):
        if instrument == 'NATURALGAS':
            return 'GASBERT_DualEvent_Hybrid_v0'
        elif instrument == 'US100':
            return 'USOII_GlobalEvent_Classifier_v0'
        elif instrument == 'OIL_CRUDE':
            return 'LOI_GlobalEvent_Classifier_v0'
        elif instrument == 'GOLD':
            return 'GOI_GlobalEvent_Classifier_v0'
        elif instrument == 'SILVER':
            return 'SILVIO_GlobalEvent_Classifier_v0'
        elif instrument == 'EURUSD':
            return 'RUS_GlobalEvent_Classifier_v0'
        elif instrument == 'US500':
            return 'QUINI_GlobalEvent_Classifier_v0'
        elif instrument == 'GBPUSD':
            return 'LIBRA_GlobalEvent_Classifier_v0'
        elif instrument == 'COPPER':
            return 'COOP_GlobalEvent_Classifier_v0'
        elif instrument == 'USDJPY':
            return 'YENI_GlobalEvent_Classifier_v0'
        elif instrument == 'AUDUSD':
            return 'DUS_GlobalEvent_Classifier_v0'
        return 'unknown'

    def get_model_info(self):
        """Return info about loaded models."""
        info = {}
        for instrument, meta in self.metadata.items():
            if instrument == 'NATURALGAS':
                info['NATURALGAS'] = {
                    'model': 'GASBERT_DualEvent_Hybrid_v0',
                    'event_types': meta.get('event_types', []),
                    'feature_count': meta.get('feature_count', 0),
                    'architecture': meta.get('architecture', ''),
                    'combined_test': meta.get('combined_test', {}),
                }
            elif instrument == 'US100':
                info['US100'] = {
                    'model': 'USOII_GlobalEvent_Classifier_v0',
                    'feature_count': meta.get('feature_count', 0),
                    'auc': meta.get('auc', {}),
                    'threshold': meta.get('thresholds', {}).get('reject_below', 0.5),
                }
            elif instrument == 'OIL_CRUDE':
                info['OIL_CRUDE'] = {
                    'architecture': 'global_classifier_event_thresholds',
                    'event_thresholds': self.LOI_EVENT_THRESHOLDS,
                    'skipped_events': ['BOS_BREAKOUT', 'RANGE_BREAKOUT'],
                    'model': 'LOI_GlobalEvent_Classifier_v0',
                    'feature_count': meta.get('feature_count', 0),
                    'auc': meta.get('auc', {}),
                    'threshold': meta.get('thresholds', {}).get('reject_below', 0.5),
                }
        return info
