"""
Feature engineering for profit regression model
Predicts actual profit/loss amounts (not just win/loss)
"""
import pandas as pd
import numpy as np
import logging

logger = logging.getLogger(__name__)


def engineer_regression_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Create 36 features for profit regression

    Args:
        df: DataFrame with raw features from backtest_trades

    Returns:
        DataFrame with engineered features
    """
    logger.info("Engineering regression features...")

    # Make a copy
    df = df.copy()

    # Ensure entry_price exists (use entry_bb_middle as fallback)
    if 'entry_price' not in df.columns and 'entry_bb_middle' in df.columns:
        df['entry_price'] = df['entry_bb_middle']

    # 1-6: EMA Relationships (6 features)
    df['price_to_ema9'] = df['entry_price'] / df['entry_ema9']
    df['price_to_ema21'] = df['entry_price'] / df['entry_ema21']
    df['price_to_ema50'] = df['entry_price'] / df['entry_ema50']
    df['ema9_to_ema21'] = df['entry_ema9'] / df['entry_ema21']
    df['ema9_to_ema50'] = df['entry_ema9'] / df['entry_ema50']
    df['ema21_to_ema50'] = df['entry_ema21'] / df['entry_ema50']

    # 7-8: EMA Alignment (2 features)
    df['emas_bullish'] = ((df['entry_ema9'] > df['entry_ema21']) &
                          (df['entry_ema21'] > df['entry_ema50'])).astype(int)
    df['emas_bearish'] = ((df['entry_ema9'] < df['entry_ema21']) &
                          (df['entry_ema21'] < df['entry_ema50'])).astype(int)

    # 9-12: RSI Indicators (4 features)
    df['rsi_oversold'] = (df['entry_rsi'] < 30).astype(int)
    df['rsi_overbought'] = (df['entry_rsi'] > 70).astype(int)
    df['rsi_normalized'] = df['entry_rsi'] / 100.0
    df['rsi_midpoint_dist'] = abs(df['entry_rsi'] - 50) / 50.0

    # 13-14: Volatility (2 features)
    df['atr_pct'] = df['entry_atr'] / df['entry_price']
    df['bb_width_pct'] = (df['entry_bb_upper'] - df['entry_bb_lower']) / df['entry_bb_middle']

    # 15-16: Bollinger Band Position (2 features)
    df['price_to_bb_upper'] = df['entry_price'] / df['entry_bb_upper']
    df['price_to_bb_lower'] = df['entry_price'] / df['entry_bb_lower']

    # 17-18: MACD (2 features)
    df['macd_signal_diff'] = df['entry_macd'] - df['entry_macd_signal']
    df['macd_histogram_normalized'] = df['entry_macd_histogram'] / df['entry_price']

    # 19-20: Trend Strength (2 features)
    df['adx_normalized'] = df['entry_adx'] / 100.0
    df['adx_strong_trend'] = (df['entry_adx'] > 25).astype(int)

    # 21: Volume (1 feature)
    df['volume_normalized'] = np.log1p(df['entry_volume'])

    # 22: Direction (1 feature)
    df['direction_long'] = (df['direction'] == 'BUY').astype(int)

    # 23-28: Time-based features (6 features) - extract from entry_time
    df['entry_time'] = pd.to_datetime(df['entry_time'])
    df['hour'] = df['entry_time'].dt.hour
    df['day_of_week'] = df['entry_time'].dt.dayofweek
    df['month'] = df['entry_time'].dt.month
    df['is_market_hours'] = ((df['hour'] >= 9) & (df['hour'] <= 16)).astype(int)
    df['is_monday'] = (df['day_of_week'] == 0).astype(int)
    df['is_friday'] = (df['day_of_week'] == 4).astype(int)

    # 29-36: Entry reason one-hot encoding (8 features)
    entry_reasons = [
        'EMA9_BOUNCE_LONG', 'EMA9_REJECTION_SHORT',
        'EMA21_BOUNCE_LONG', 'EMA21_REJECTION_SHORT',
        'EMA50_BOUNCE_LONG', 'EMA50_REJECTION_SHORT',
        'RSI_OVERSOLD_LONG', 'RSI_OVERBOUGHT_SHORT'
    ]

    for reason in entry_reasons:
        df[f'reason_{reason}'] = (df['entry_reason'] == reason).astype(int)

    # Handle NaN and infinite values
    df = df.replace([np.inf, -np.inf], np.nan)
    df = df.fillna(0)

    logger.info(f"Features engineered. Shape: {df.shape}")
    return df


def get_regression_feature_columns():
    """
    Get list of feature column names for regression model

    Returns:
        List of 36 feature column names
    """
    return [
        # EMA relationships (6)
        'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
        'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',

        # EMA alignment (2)
        'emas_bullish', 'emas_bearish',

        # RSI (4)
        'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',

        # Volatility (2)
        'atr_pct', 'bb_width_pct',

        # BB position (2)
        'price_to_bb_upper', 'price_to_bb_lower',

        # MACD (2)
        'macd_signal_diff', 'macd_histogram_normalized',

        # Trend strength (2)
        'adx_normalized', 'adx_strong_trend',

        # Volume (1)
        'volume_normalized',

        # Direction (1)
        'direction_long',

        # Time features (6)
        'hour', 'day_of_week', 'month',
        'is_market_hours', 'is_monday', 'is_friday',

        # Entry reasons (8)
        'reason_EMA9_BOUNCE_LONG', 'reason_EMA9_REJECTION_SHORT',
        'reason_EMA21_BOUNCE_LONG', 'reason_EMA21_REJECTION_SHORT',
        'reason_EMA50_BOUNCE_LONG', 'reason_EMA50_REJECTION_SHORT',
        'reason_RSI_OVERSOLD_LONG', 'reason_RSI_OVERBOUGHT_SHORT'
    ]
