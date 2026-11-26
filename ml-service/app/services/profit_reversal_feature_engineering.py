"""
Feature engineering for Profit Reversal ML Model

This module creates features to predict whether a profitable trade will reverse to a loss.
Target: Should we HOLD (1) or EXIT (0) a profitable position?
"""
import pandas as pd
import numpy as np
import logging

logger = logging.getLogger(__name__)


def engineer_profit_reversal_features_from_dict(features: dict) -> dict:
    """
    Engineer features from raw input dictionary (for single predictions)

    Args:
        features: Dictionary with peak profit indicators

    Returns:
        Dictionary with engineered features
    """
    df = pd.DataFrame([features])
    df = engineer_profit_reversal_features(df)

    feature_cols = get_profit_reversal_feature_columns()

    result_dict = {}
    for col in feature_cols:
        if col in df.columns:
            value = df[col].iloc[0]
            if isinstance(value, (np.integer, np.floating)):
                result_dict[col] = float(value)
            else:
                result_dict[col] = value
        else:
            result_dict[col] = 0.0

    return result_dict


def engineer_profit_reversal_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Create features for profit reversal prediction from snapshot data

    Features are calculated at the moment of each PROFITABLE SNAPSHOT to predict real-time reversal.
    This eliminates hindsight bias by using snapshots captured at every profitable candle.

    Args:
        df: DataFrame with snapshot indicators (snapshot_rsi, snapshot_ema9, etc.)

    Returns:
        DataFrame with engineered features
    """
    df = df.copy()

    # Map snapshot columns to feature columns for backwards compatibility
    # Snapshot columns: snapshot_price, snapshot_rsi, snapshot_ema9, etc.
    # Feature columns: peak_price, peak_rsi, peak_ema9, etc.
    column_mapping = {
        'snapshot_price': 'peak_price',
        'snapshot_rsi': 'peak_rsi',
        'snapshot_ema9': 'peak_ema9',
        'snapshot_ema21': 'peak_ema21',
        'snapshot_ema50': 'peak_ema50',
        'snapshot_atr': 'peak_atr',
        'snapshot_adx': 'peak_adx',
        'snapshot_macd': 'peak_macd',
        'snapshot_macd_signal': 'peak_macd_signal',
        'snapshot_bb_upper': 'peak_bb_upper',
        'snapshot_bb_middle': 'peak_bb_middle',
        'snapshot_bb_lower': 'peak_bb_lower',
        'snapshot_bb_width': 'peak_bb_width',
        'snapshot_profit_loss': 'max_profit_reached'
    }

    for snapshot_col, peak_col in column_mapping.items():
        if snapshot_col in df.columns:
            df[peak_col] = df[snapshot_col]

    # ===== CORE FEATURES (from snapshot indicators) =====

    # Price vs EMAs at snapshot (trend alignment)
    if 'peak_price' in df.columns and 'peak_ema9' in df.columns:
        df['price_vs_ema9_pct'] = ((df['peak_price'] - df['peak_ema9']) / df['peak_ema9']) * 100
    else:
        df['price_vs_ema9_pct'] = 0

    if 'peak_price' in df.columns and 'peak_ema21' in df.columns:
        df['price_vs_ema21_pct'] = ((df['peak_price'] - df['peak_ema21']) / df['peak_ema21']) * 100
    else:
        df['price_vs_ema21_pct'] = 0

    if 'peak_price' in df.columns and 'peak_ema50' in df.columns:
        df['price_vs_ema50_pct'] = ((df['peak_price'] - df['peak_ema50']) / df['peak_ema50']) * 100
    else:
        df['price_vs_ema50_pct'] = 0

    # EMA alignment at snapshot (trend strength)
    if 'peak_ema9' in df.columns and 'peak_ema21' in df.columns and 'peak_ema50' in df.columns:
        # For BUY: ema9 > ema21 > ema50 is bullish (1), else 0
        # For SELL: ema9 < ema21 < ema50 is bearish (1), else 0
        df['ema_aligned'] = np.where(
            df['direction'] == 'BUY',
            np.where((df['peak_ema9'] > df['peak_ema21']) & (df['peak_ema21'] > df['peak_ema50']), 1, 0),
            np.where((df['peak_ema9'] < df['peak_ema21']) & (df['peak_ema21'] < df['peak_ema50']), 1, 0)
        )
    else:
        df['ema_aligned'] = 0

    # RSI at snapshot (overbought/oversold warnings)
    if 'peak_rsi' in df.columns:
        df['rsi_overbought'] = np.where(df['peak_rsi'] > 70, 1, 0)
        df['rsi_oversold'] = np.where(df['peak_rsi'] < 30, 1, 0)
        df['rsi_extreme'] = np.where((df['peak_rsi'] > 75) | (df['peak_rsi'] < 25), 1, 0)
    else:
        df['rsi_overbought'] = 0
        df['rsi_oversold'] = 0
        df['rsi_extreme'] = 0

    # Bollinger Band position at snapshot (momentum exhaustion)
    if all(col in df.columns for col in ['peak_price', 'peak_bb_lower', 'peak_bb_upper']):
        df['bb_position'] = (df['peak_price'] - df['peak_bb_lower']) / (df['peak_bb_upper'] - df['peak_bb_lower'] + 0.0001)
        df['bb_at_upper'] = np.where(df['bb_position'] > 0.9, 1, 0)
        df['bb_at_lower'] = np.where(df['bb_position'] < 0.1, 1, 0)
    else:
        df['bb_position'] = 0.5
        df['bb_at_upper'] = 0
        df['bb_at_lower'] = 0

    # Bollinger Band width at snapshot (volatility)
    if 'peak_bb_width' in df.columns and 'peak_price' in df.columns:
        df['bb_width_pct'] = (df['peak_bb_width'] / df['peak_price']) * 100
    else:
        df['bb_width_pct'] = 0

    # MACD at snapshot (momentum direction)
    if 'peak_macd' in df.columns and 'peak_macd_signal' in df.columns:
        df['macd_diff'] = df['peak_macd'] - df['peak_macd_signal']
        df['macd_bullish'] = np.where(df['macd_diff'] > 0, 1, 0)
        df['macd_bearish'] = np.where(df['macd_diff'] < 0, 1, 0)
    else:
        df['macd_diff'] = 0
        df['macd_bullish'] = 0
        df['macd_bearish'] = 0

    # ADX at snapshot (trend strength)
    if 'peak_adx' in df.columns:
        df['adx_strong_trend'] = np.where(df['peak_adx'] > 25, 1, 0)
        df['adx_weak_trend'] = np.where(df['peak_adx'] < 20, 1, 0)
    else:
        df['adx_strong_trend'] = 0
        df['adx_weak_trend'] = 0

    # ===== PROFIT MAGNITUDE FEATURES =====

    # How much profit we have at snapshot
    if 'max_profit_reached' in df.columns:
        df['profit_at_peak'] = df['max_profit_reached']
    else:
        df['profit_at_peak'] = 0

    # Profit as percentage of ATR (normalized profit)
    if 'max_profit_reached' in df.columns and 'peak_atr' in df.columns:
        df['profit_vs_atr'] = df['max_profit_reached'] / (df['peak_atr'] * 18.5 + 0.0001)  # 18.5 is NG multiplier
    else:
        df['profit_vs_atr'] = 0

    # ===== DRAWDOWN FROM PEAK FEATURES (NOT APPLICABLE FOR SNAPSHOTS) =====
    # For snapshot-based approach, we don't have drawdown_from_peak
    # Set all drawdown features to 0 or neutral values
    df['drawdown_from_peak_pct'] = 0
    df['drawdown_moderate'] = 0
    df['drawdown_severe'] = 0
    df['drawdown_minimal'] = 1  # Always minimal for snapshots
    df['drawdown_abs'] = 0

    # ===== RISK INDICATORS =====

    # Divergence: price at snapshot vs entry (how far we've moved)
    if 'peak_price' in df.columns and 'entry_price' in df.columns:
        df['price_move_from_entry_pct'] = ((df['peak_price'] - df['entry_price']) / df['entry_price']) * 100
        df['price_move_abs'] = abs(df['price_move_from_entry_pct'])
    else:
        df['price_move_from_entry_pct'] = 0
        df['price_move_abs'] = 0

    # RSI change from entry - NOT AVAILABLE in snapshots, set to 0
    df['rsi_change'] = 0

    # ===== CONTEXTUAL FEATURES =====

    # Direction encoding
    if 'direction' in df.columns:
        df['is_buy'] = np.where(df['direction'] == 'BUY', 1, 0)
        df['is_sell'] = np.where(df['direction'] == 'SELL', 1, 0)
    else:
        df['is_buy'] = 0
        df['is_sell'] = 0

    # Timeframe encoding
    if 'timeframe' in df.columns:
        df['is_hour'] = np.where(df['timeframe'] == 'HOUR', 1, 0)
        df['is_15min'] = np.where(df['timeframe'] == 'MINUTE_15', 1, 0)
    else:
        df['is_hour'] = 0
        df['is_15min'] = 0

    # Entry reason encoding (categorical -> one-hot)
    if 'entry_reason' in df.columns:
        entry_reasons = ['tunnel_9_21', 'tunnel_21_50', 'ema_crossover', 'oversold_bounce', 'overbought_reversal']
        for reason in entry_reasons:
            df[f'entry_{reason}'] = np.where(df['entry_reason'].str.contains(reason, case=False, na=False), 1, 0)
    else:
        entry_reasons = ['tunnel_9_21', 'tunnel_21_50', 'ema_crossover', 'oversold_bounce', 'overbought_reversal']
        for reason in entry_reasons:
            df[f'entry_{reason}'] = 0

    # ===== INTERACTION FEATURES =====

    # Trend + momentum alignment
    df['bullish_alignment'] = df['ema_aligned'] * df['macd_bullish']
    df['bearish_alignment'] = df['ema_aligned'] * df['macd_bearish']

    # Reversal warning: overbought + bearish MACD
    df['reversal_warning'] = df['rsi_overbought'] * df['macd_bearish']

    # Strong trend with high profit
    df['strong_trend_profit'] = df['adx_strong_trend'] * np.where(df['profit_at_peak'] > 50, 1, 0)

    # ===== DRAWDOWN INTERACTION FEATURES =====

    # Severe drawdown + reversal warning (high risk)
    df['severe_drawdown_with_reversal'] = df['drawdown_severe'] * df['reversal_warning']

    # Drawdown with overbought/oversold
    df['drawdown_with_extreme_rsi'] = df['drawdown_moderate'] * df['rsi_extreme']

    # Log features for inspection
    logger.info(f"Engineered {len(df.columns)} profit reversal features")

    return df


def get_profit_reversal_feature_columns() -> list:
    """
    Get list of all engineered feature columns for profit reversal model

    Returns:
        List of feature column names
    """
    return [
        # Core technical features
        'price_vs_ema9_pct',
        'price_vs_ema21_pct',
        'price_vs_ema50_pct',
        'ema_aligned',

        # RSI features
        'peak_rsi',
        'rsi_overbought',
        'rsi_oversold',
        'rsi_extreme',
        'rsi_change',

        # Bollinger Bands
        'bb_position',
        'bb_at_upper',
        'bb_at_lower',
        'bb_width_pct',

        # MACD
        'macd_diff',
        'macd_bullish',
        'macd_bearish',

        # ADX
        'peak_adx',
        'adx_strong_trend',
        'adx_weak_trend',

        # Profit magnitude
        'profit_at_peak',
        'profit_vs_atr',

        # Drawdown features (CRITICAL)
        'drawdown_from_peak_pct',
        'drawdown_abs',
        'drawdown_moderate',
        'drawdown_severe',
        'drawdown_minimal',

        # Price movement
        'price_move_from_entry_pct',
        'price_move_abs',

        # Context
        'is_buy',
        'is_sell',
        'is_hour',
        'is_15min',

        # Entry reasons
        'entry_tunnel_9_21',
        'entry_tunnel_21_50',
        'entry_ema_crossover',
        'entry_oversold_bounce',
        'entry_overbought_reversal',

        # Interactions
        'bullish_alignment',
        'bearish_alignment',
        'reversal_warning',
        'strong_trend_profit',

        # Drawdown interactions
        'severe_drawdown_with_reversal',
        'drawdown_with_extreme_rsi'
    ]


def prepare_profit_reversal_training_data(df: pd.DataFrame) -> tuple:
    """
    Prepare training data for profit reversal model using snapshot-level data

    NEW APPROACH (No Hindsight Bias):
    - Uses snapshots captured at EVERY profitable candle (not just retrospective peaks)
    - Label: is_reversing_next_5 (forward-looking: does profit drop >15% in next 5 candles?)
    - HOLD (0): Snapshot where profit does NOT reverse in next 5 candles
    - EXIT (1): Snapshot where profit DOES reverse in next 5 candles

    This eliminates hindsight bias because we're predicting at every profitable moment,
    not just at retrospectively-identified peak moments.

    Args:
        df: DataFrame with profitable snapshots from backtest_trade_snapshots table

    Returns:
        Tuple of (X_features, y_labels, feature_names)
    """
    logger.info(f"Preparing profit reversal training data from {len(df)} snapshots")

    # Filter: Only profitable snapshots with valid reversal labels
    df_snapshots = df[
        (df['snapshot_type'] == 'profitable') &
        (df['is_reversing_next_5'].notna())
    ].copy()
    logger.info(f"Found {len(df_snapshots)} profitable snapshots with reversal labels")

    if len(df_snapshots) == 0:
        logger.error("No profitable snapshots found with reversal labels!")
        raise ValueError("No training data available. Run a backtest with Strategy 13 (NaturalGasTunnelDataCollectorStrategy) first.")

    # Create labels from forward-looking reversal indicator
    # is_reversing_next_5 is BIT (0 or 1) from SQL Server
    # Convert to binary: 1 = EXIT (reversing), 0 = HOLD (not reversing)
    df_snapshots['label'] = df_snapshots['is_reversing_next_5'].astype(int)

    hold_count = (df_snapshots['label'] == 0).sum()
    exit_count = (df_snapshots['label'] == 1).sum()
    logger.info(f"Labels: HOLD={hold_count} ({hold_count/len(df_snapshots)*100:.1f}%), EXIT={exit_count} ({exit_count/len(df_snapshots)*100:.1f}%)")

    # Log reversal statistics
    if 'profit_change_next_5_candles' in df_snapshots.columns:
        avg_profit_change = df_snapshots['profit_change_next_5_candles'].mean()
        logger.info(f"Average profit change in next 5 candles: ${avg_profit_change:.2f}")

    # Engineer features from snapshot indicators
    df_featured = engineer_profit_reversal_features(df_snapshots)

    # Get feature columns
    feature_cols = get_profit_reversal_feature_columns()

    # Extract features and labels
    X = df_featured[feature_cols].fillna(0)
    y = df_featured['label']

    logger.info(f"Training data prepared: X shape={X.shape}, y shape={y.shape}")
    logger.info(f"Feature columns: {len(feature_cols)}")

    return X, y, feature_cols
