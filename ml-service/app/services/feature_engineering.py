"""
Feature engineering utilities for ML predictions
"""
import pandas as pd
import numpy as np
import logging

logger = logging.getLogger(__name__)


def engineer_features_from_dict(features: dict) -> dict:
    """
    Engineer features from raw input dictionary (for single predictions)

    Args:
        features: Dictionary with raw feature values

    Returns:
        Dictionary with engineered features
    """
    # Convert to DataFrame for easier manipulation
    df = pd.DataFrame([features])

    # Apply feature engineering
    df = engineer_features(df)

    # Get feature columns and return as dict
    feature_cols = get_feature_columns()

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


def engineer_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Create advanced features from raw data

    Args:
        df: DataFrame with raw features

    Returns:
        DataFrame with engineered features
    """
    logger.info("Engineering features...")

    # Make a copy to avoid modifying original
    df = df.copy()

    # Ensure we have entry_price (use entry_bb_middle if not present)
    if 'entry_price' not in df.columns and 'entry_bb_middle' in df.columns:
        df['entry_price'] = df['entry_bb_middle']

    # EMA relationships
    df['ema9_vs_ema21'] = df['entry_ema9'] / df['entry_ema21']
    df['ema21_vs_ema50'] = df['entry_ema21'] / df['entry_ema50']
    df['ema9_vs_ema50'] = df['entry_ema9'] / df['entry_ema50']
    df['price_vs_ema9'] = df['entry_price'] / df['entry_ema9']
    df['price_vs_ema21'] = df['entry_price'] / df['entry_ema21']
    df['price_vs_ema50'] = df['entry_price'] / df['entry_ema50']

    # EMA alignment
    df['ema_aligned_bullish'] = ((df['entry_ema9'] > df['entry_ema21']) &
                                   (df['entry_ema21'] > df['entry_ema50'])).astype(int)
    df['ema_aligned_bearish'] = ((df['entry_ema9'] < df['entry_ema21']) &
                                   (df['entry_ema21'] < df['entry_ema50'])).astype(int)

    # RSI features
    df['rsi_normalized'] = df['entry_rsi'] / 100
    df['rsi_oversold'] = (df['entry_rsi'] < 30).astype(int)
    df['rsi_overbought'] = (df['entry_rsi'] > 70).astype(int)
    df['rsi_neutral'] = ((df['entry_rsi'] >= 40) & (df['entry_rsi'] <= 60)).astype(int)

    # ATR features (volatility)
    if 'entry_atr' in df.columns and df['entry_atr'].notna().any():
        df['atr_normalized'] = df['entry_atr'] / df['entry_price']
        median_atr = df['atr_normalized'].median() if len(df) > 1 else df['atr_normalized'].iloc[0]
        df['high_volatility'] = (df['atr_normalized'] > median_atr).astype(int)
    else:
        df['atr_normalized'] = 0
        df['high_volatility'] = 0

    # Bollinger Bands features
    if 'entry_bb_width' in df.columns and df['entry_bb_width'].notna().any():
        bb_range = df['entry_bb_upper'] - df['entry_bb_lower']
        df['bb_position'] = np.where(bb_range > 0,
                                     (df['entry_price'] - df['entry_bb_lower']) / bb_range,
                                     0.5)
        median_bb = df['entry_bb_width'].median() if len(df) > 1 else df['entry_bb_width'].iloc[0]
        df['bb_squeeze'] = (df['entry_bb_width'] < median_bb).astype(int)
    else:
        df['bb_position'] = 0.5
        df['bb_squeeze'] = 0

    # MACD features
    if 'entry_macd_histogram' in df.columns and df['entry_macd_histogram'].notna().any():
        df['macd_bullish'] = (df['entry_macd_histogram'] > 0).astype(int)
        df['macd_momentum'] = df['entry_macd_histogram'] / df['entry_price']
    else:
        df['macd_bullish'] = 0
        df['macd_momentum'] = 0

    # ADX features (trend strength)
    if 'entry_adx' in df.columns and df['entry_adx'].notna().any():
        df['strong_trend'] = (df['entry_adx'] > 25).astype(int)
        df['adx_normalized'] = df['entry_adx'] / 100
    else:
        df['strong_trend'] = 0
        df['adx_normalized'] = 0

    # Volume features
    if 'entry_volume_ratio' in df.columns and df['entry_volume_ratio'].notna().any():
        df['high_volume'] = (df['entry_volume_ratio'] > 1.5).astype(int)
    else:
        df['high_volume'] = 0

    # Direction features - if direction column exists
    if 'direction' in df.columns:
        df['is_long'] = (df['direction'] == 'BUY').astype(int)
    else:
        # Default to 1 (LONG) for predictions where direction isn't specified
        df['is_long'] = 1

    # Entry reason one-hot encoding - handle gracefully if not present
    if 'entry_reason' in df.columns:
        entry_reasons = pd.get_dummies(df['entry_reason'], prefix='reason')
        df = pd.concat([df, entry_reasons], axis=1)

    # Add missing reason columns with 0s if they don't exist
    expected_reasons = [
        'reason_confirmed_bounce_long',
        'reason_confirmed_rejection_short',
        'reason_rsi_overbought_confirmed',
        'reason_rsi_oversold_confirmed',
        'reason_ema9_bounce_long',
        'reason_ema9_rejection_short',
        'reason_ema50_bounce_long',
        'reason_ema50_rejection_short',
        'reason_ema9_bounce_long',
        'reason_ema9_rejection_short',
        'reason_ema50_bounce_long',
        'reason_ema50_rejection_short',
    ]
    for reason in expected_reasons:
        if reason not in df.columns:
            df[reason] = 0

    # Time features
    df['is_market_open'] = ((df['hour_of_day'] >= 9) & (df['hour_of_day'] <= 15)).astype(int)
    df['is_morning'] = ((df['hour_of_day'] >= 9) & (df['hour_of_day'] <= 12)).astype(int)
    df['is_afternoon'] = ((df['hour_of_day'] >= 12) & (df['hour_of_day'] <= 15)).astype(int)
    df['is_weekday'] = (df['day_of_week'].isin([2, 3, 4, 5, 6])).astype(int)

    # Fill NaN values with 0
    df = df.fillna(0)

    logger.info(f"Engineered features. Total columns: {len(df.columns)}")
    return df


def get_feature_columns():
    """Define which columns to use as features for the HOUR model"""
    return [
        # EMA relationships
        'ema9_vs_ema21', 'ema21_vs_ema50', 'ema9_vs_ema50',
        'price_vs_ema9', 'price_vs_ema21', 'price_vs_ema50',
        'ema_aligned_bullish', 'ema_aligned_bearish',

        # RSI features
        'rsi_normalized', 'rsi_oversold', 'rsi_overbought', 'rsi_neutral',

        # ATR (volatility)
        'atr_normalized', 'high_volatility',

        # Bollinger Bands
        'bb_position', 'bb_squeeze',

        # MACD
        'macd_bullish', 'macd_momentum',

        # ADX (trend strength)
        'strong_trend', 'adx_normalized',

        # Volume
        'high_volume',

        # Direction
        'is_long',

        # Time features
        'hour_of_day', 'day_of_week',
        'is_market_open', 'is_morning', 'is_afternoon', 'is_weekday',

        # Entry reasons
        'reason_confirmed_bounce_long',
        'reason_confirmed_rejection_short',
        'reason_rsi_overbought_confirmed',
        'reason_rsi_oversold_confirmed',
        'reason_ema9_bounce_long',
        'reason_ema9_rejection_short',
        'reason_ema50_bounce_long',
        'reason_ema50_rejection_short',
    ]
