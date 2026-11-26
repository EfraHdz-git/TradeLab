"""
Exit prediction feature engineering utilities
"""
import pandas as pd
import numpy as np
import logging

logger = logging.getLogger(__name__)


def engineer_exit_features_from_dict(features: dict) -> dict:
    """
    Engineer exit features from raw input dictionary (for single predictions)

    Args:
        features: Dictionary with raw feature values

    Returns:
        Dictionary with engineered features
    """
    # Convert to DataFrame for easier manipulation
    df = pd.DataFrame([features])

    # Apply feature engineering
    df = engineer_exit_features(df)

    # Get feature columns and return as dict
    feature_cols = get_exit_feature_columns()

    # Return first row as Python dict (not pandas Series)
    result_dict = {}
    for col in feature_cols:
        if col in df.columns:
            # Convert numpy types to Python native types
            value = df[col].iloc[0]
            if isinstance(value, (np.integer, np.floating)):
                result_dict[col] = float(value)
            else:
                result_dict[col] = value
        else:
            result_dict[col] = 0.0  # Default value for missing columns

    return result_dict


def engineer_exit_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Create features for exit prediction from current trade state

    UPDATED for snapshot-based training data from backtest_trade_snapshots table.
    Now supports multiple snapshots per trade at different P/L checkpoints.

    Args:
        df: DataFrame with raw exit state features (from snapshots or trade final state)

    Returns:
        DataFrame with engineered exit features
    """
    logger.info("Engineering exit features (snapshot-aware)...")

    # Make a copy to avoid modifying original
    df = df.copy()

    # ===========================
    # TRADE STATE FEATURES
    # ===========================

    # Loss intensity
    df['loss_per_hour'] = np.where(df['loss_duration_hours'] > 0,
                                   abs(df['current_pl_mxn']) / df['loss_duration_hours'],
                                   0)

    df['loss_velocity_category'] = pd.cut(df['loss_velocity'],
                                          bins=[-np.inf, 0.05, 0.20, 1, 5, np.inf],
                                          labels=['stabilized', 'slow', 'steady', 'rapid', 'flash'])

    # Loss depth relative to max
    df['current_vs_max_drawdown'] = np.where(df['max_drawdown'] != 0,
                                             df['current_pl_mxn'] / df['max_drawdown'],
                                             1.0)

    # Recovery potential (has it been worse before?)
    df['has_recovered_before'] = (df['max_profit_reached'] > 0).astype(int)
    df['recovery_amount'] = df['max_profit_reached']

    # ===========================
    # SNAPSHOT-SPECIFIC FEATURES
    # ===========================

    # Checkpoint depth (how far into the red)
    df['checkpoint_depth'] = abs(df['current_pl_mxn'])

    # Categorize loss depth for pattern recognition
    df['checkpoint_depth_category'] = pd.cut(
        df['checkpoint_depth'],
        bins=[0, 0.10, 0.30, 0.60, 1.20, np.inf],
        labels=['shallow', 'medium', 'deep', 'very_deep', 'extreme']
    )

    # Loss percentage relative to typical size (assuming ~$0.20 typical profit target)
    df['loss_relative_to_target'] = df['checkpoint_depth'] / 0.20

    # Is this an early-stage loss or late-stage?
    df['is_early_loss'] = (df['loss_duration_hours'] < 5).astype(int)
    df['is_extended_loss'] = (df['loss_duration_hours'] > 24).astype(int)

    # Normalized loss by time (helps compare short vs long duration losses)
    df['normalized_loss_depth'] = np.where(
        df['loss_duration_hours'] > 0,
        df['checkpoint_depth'] / np.sqrt(df['loss_duration_hours']),
        df['checkpoint_depth']
    )

    # ===========================
    # TECHNICAL ANALYSIS FEATURES
    # ===========================

    # Entry vs Exit RSI
    df['rsi_change'] = df['exit_rsi'] - df['entry_rsi']
    df['rsi_normalized_exit'] = df['exit_rsi'] / 100
    df['rsi_oversold_exit'] = (df['exit_rsi'] < 30).astype(int)
    df['rsi_overbought_exit'] = (df['exit_rsi'] > 70).astype(int)
    df['rsi_neutral_exit'] = ((df['exit_rsi'] >= 40) & (df['exit_rsi'] <= 60)).astype(int)

    # EMA relationships at exit
    df['exit_ema9_vs_ema21'] = df['exit_ema9'] / df['exit_ema21']
    df['exit_ema21_vs_ema50'] = df['exit_ema21'] / df['exit_ema50']
    df['price_vs_ema21_exit'] = df['exit_price'] / df['exit_ema21']
    df['price_vs_ema50_exit'] = df['exit_price'] / df['exit_ema50']

    # EMA alignment at exit (trending?)
    df['ema_aligned_bullish_exit'] = ((df['exit_ema9'] > df['exit_ema21']) &
                                      (df['exit_ema21'] > df['exit_ema50'])).astype(int)
    df['ema_aligned_bearish_exit'] = ((df['exit_ema9'] < df['exit_ema21']) &
                                      (df['exit_ema21'] < df['exit_ema50'])).astype(int)

    # Distance from key EMAs (support/resistance)
    df['distance_from_ema21_pct'] = ((df['exit_price'] - df['exit_ema21']) / df['exit_ema21']) * 100
    df['distance_from_ema50_pct'] = ((df['exit_price'] - df['exit_ema50']) / df['exit_ema50']) * 100

    # Near EMA support/resistance
    df['near_ema21'] = (abs(df['distance_from_ema21_pct']) < 1.0).astype(int)
    df['near_ema50'] = (abs(df['distance_from_ema50_pct']) < 1.5).astype(int)

    # ATR features (volatility at exit)
    if 'exit_atr' in df.columns and df['exit_atr'].notna().any():
        df['atr_normalized_exit'] = df['exit_atr'] / df['exit_price']
        median_atr = df['atr_normalized_exit'].median() if len(df) > 1 else df['atr_normalized_exit'].iloc[0]
        df['high_volatility_exit'] = (df['atr_normalized_exit'] > median_atr).astype(int)
    else:
        df['atr_normalized_exit'] = 0
        df['high_volatility_exit'] = 0

    # Bollinger Bands at exit
    if 'exit_bb_width' in df.columns and df['exit_bb_width'].notna().any():
        bb_range = df['exit_bb_upper'] - df['exit_bb_lower']
        df['bb_position_exit'] = np.where(bb_range > 0,
                                         (df['exit_price'] - df['exit_bb_lower']) / bb_range,
                                         0.5)
        df['near_bb_lower'] = (df['bb_position_exit'] < 0.2).astype(int)
        df['near_bb_upper'] = (df['bb_position_exit'] > 0.8).astype(int)
    else:
        df['bb_position_exit'] = 0.5
        df['near_bb_lower'] = 0
        df['near_bb_upper'] = 0

    # MACD features at exit
    if 'exit_macd_histogram' in df.columns and df['exit_macd_histogram'].notna().any():
        df['macd_bullish_exit'] = (df['exit_macd_histogram'] > 0).astype(int)
        df['macd_momentum_exit'] = df['exit_macd_histogram'] / df['exit_price']
    else:
        df['macd_bullish_exit'] = 0
        df['macd_momentum_exit'] = 0

    # ADX at exit (trend strength)
    if 'exit_adx' in df.columns and df['exit_adx'].notna().any():
        df['strong_trend_exit'] = (df['exit_adx'] > 25).astype(int)
        df['adx_normalized_exit'] = df['exit_adx'] / 100
    else:
        df['strong_trend_exit'] = 0
        df['adx_normalized_exit'] = 0

    # ===========================
    # ENTRY CONTEXT FEATURES
    # ===========================

    # Direction
    if 'direction' in df.columns:
        df['is_long'] = (df['direction'] == 'BUY').astype(int)
    else:
        df['is_long'] = 1

    # Entry reason one-hot encoding
    if 'entry_reason' in df.columns:
        entry_reasons = pd.get_dummies(df['entry_reason'], prefix='reason')
        df = pd.concat([df, entry_reasons], axis=1)

    # Add missing reason columns with 0s if they don't exist
    expected_reasons = [
        'reason_confirmed_bounce_long',
        'reason_confirmed_rejection_short',
        'reason_rsi_overbought_confirmed',
        'reason_rsi_oversold_confirmed'
    ]
    for reason in expected_reasons:
        if reason not in df.columns:
            df[reason] = 0

    # Entry RSI context
    df['entry_rsi_normalized'] = df['entry_rsi'] / 100
    df['entry_rsi_oversold'] = (df['entry_rsi'] < 30).astype(int)
    df['entry_rsi_overbought'] = (df['entry_rsi'] > 70).astype(int)

    # ===========================
    # COMPOSITE INDICATORS
    # ===========================

    # Technical alignment score (are technicals bullish/bearish?)
    df['technical_bullish_score'] = (
        df['rsi_oversold_exit'] +
        df['ema_aligned_bullish_exit'] +
        df['macd_bullish_exit'] +
        df['near_bb_lower']
    )

    df['technical_bearish_score'] = (
        df['rsi_overbought_exit'] +
        df['ema_aligned_bearish_exit'] +
        (1 - df['macd_bullish_exit']) +
        df['near_bb_upper']
    )

    # Fill NaN values with 0 (convert categorical columns to object first to avoid fillna error)
    for col in df.columns:
        if df[col].dtype.name == 'category':
            df[col] = df[col].astype('object')
    df = df.fillna(0)

    logger.info(f"Engineered exit features. Total columns: {len(df.columns)}")
    return df


def get_exit_feature_columns():
    """Define which columns to use as features for exit prediction (snapshot-aware)"""
    return [
        # Trade state
        'current_pl_mxn', 'loss_duration_hours', 'loss_per_hour', 'loss_velocity',
        'max_drawdown', 'max_profit_reached', 'current_vs_max_drawdown',
        'has_recovered_before', 'recovery_amount',

        # Snapshot-specific features
        'checkpoint_depth', 'loss_relative_to_target',
        'is_early_loss', 'is_extended_loss', 'normalized_loss_depth',

        # Exit technical state
        'exit_rsi', 'rsi_change', 'rsi_normalized_exit',
        'rsi_oversold_exit', 'rsi_overbought_exit', 'rsi_neutral_exit',
        'exit_ema9_vs_ema21', 'exit_ema21_vs_ema50',
        'price_vs_ema21_exit', 'price_vs_ema50_exit',
        'distance_from_ema21_pct', 'distance_from_ema50_pct',
        'near_ema21', 'near_ema50',
        'ema_aligned_bullish_exit', 'ema_aligned_bearish_exit',
        'atr_normalized_exit', 'high_volatility_exit',
        'bb_position_exit', 'near_bb_lower', 'near_bb_upper',
        'macd_bullish_exit', 'macd_momentum_exit',
        'strong_trend_exit', 'adx_normalized_exit',

        # Entry context
        'is_long', 'entry_rsi_normalized', 'entry_rsi_oversold', 'entry_rsi_overbought',
        'reason_confirmed_bounce_long', 'reason_confirmed_rejection_short',
        'reason_rsi_overbought_confirmed', 'reason_rsi_oversold_confirmed',

        # Composite indicators
        'technical_bullish_score', 'technical_bearish_score'
    ]
