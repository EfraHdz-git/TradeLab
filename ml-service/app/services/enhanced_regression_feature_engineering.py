"""
Enhanced feature engineering for multi-output profit regression
Includes regime classification and advanced features
"""
import pandas as pd
import numpy as np
import logging

logger = logging.getLogger(__name__)


def engineer_enhanced_regression_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Create enhanced features including regime classification

    Args:
        df: DataFrame with raw features from backtest_trades

    Returns:
        DataFrame with engineered features including regime indicators
    """
    logger.info("Engineering enhanced regression features with regime classification...")

    # Make a copy
    df = df.copy()

    # Ensure entry_price exists
    if 'entry_price' not in df.columns and 'entry_bb_middle' in df.columns:
        df['entry_price'] = df['entry_bb_middle']

    # ========================================
    # ORIGINAL 36 FEATURES (baseline)
    # ========================================

    # 1-6: EMA Relationships
    df['price_to_ema9'] = df['entry_price'] / df['entry_ema9']
    df['price_to_ema21'] = df['entry_price'] / df['entry_ema21']
    df['price_to_ema50'] = df['entry_price'] / df['entry_ema50']
    df['ema9_to_ema21'] = df['entry_ema9'] / df['entry_ema21']
    df['ema9_to_ema50'] = df['entry_ema9'] / df['entry_ema50']
    df['ema21_to_ema50'] = df['entry_ema21'] / df['entry_ema50']

    # 7-8: EMA Alignment
    df['emas_bullish'] = ((df['entry_ema9'] > df['entry_ema21']) &
                          (df['entry_ema21'] > df['entry_ema50'])).astype(int)
    df['emas_bearish'] = ((df['entry_ema9'] < df['entry_ema21']) &
                          (df['entry_ema21'] < df['entry_ema50'])).astype(int)

    # 9-12: RSI
    df['rsi_oversold'] = (df['entry_rsi'] < 30).astype(int)
    df['rsi_overbought'] = (df['entry_rsi'] > 70).astype(int)
    df['rsi_normalized'] = df['entry_rsi'] / 100.0
    df['rsi_midpoint_dist'] = abs(df['entry_rsi'] - 50) / 50.0

    # 13-14: Volatility
    df['atr_pct'] = df['entry_atr'] / df['entry_price']
    df['bb_width_pct'] = (df['entry_bb_upper'] - df['entry_bb_lower']) / df['entry_bb_middle']

    # 15-16: Bollinger Bands
    df['price_to_bb_upper'] = df['entry_price'] / df['entry_bb_upper']
    df['price_to_bb_lower'] = df['entry_price'] / df['entry_bb_lower']

    # 17-18: MACD
    df['macd_signal_diff'] = df['entry_macd'] - df['entry_macd_signal']
    df['macd_histogram_normalized'] = df['entry_macd_histogram'] / df['entry_price']

    # 19-20: Trend Strength
    df['adx_normalized'] = df['entry_adx'] / 100.0
    df['adx_strong_trend'] = (df['entry_adx'] > 25).astype(int)

    # 21: Volume
    df['volume_normalized'] = np.log1p(df['entry_volume'])

    # 22: Direction
    df['direction_long'] = (df['direction'] == 'BUY').astype(int)

    # 23-28: Time features
    df['entry_time'] = pd.to_datetime(df['entry_time'])
    df['hour'] = df['entry_time'].dt.hour
    df['day_of_week'] = df['entry_time'].dt.dayofweek
    df['month'] = df['entry_time'].dt.month
    df['is_market_hours'] = ((df['hour'] >= 9) & (df['hour'] <= 16)).astype(int)
    df['is_monday'] = (df['day_of_week'] == 0).astype(int)
    df['is_friday'] = (df['day_of_week'] == 4).astype(int)

    # 29-36: Entry reasons
    entry_reasons = [
        'EMA9_BOUNCE_LONG', 'EMA9_REJECTION_SHORT',
        'EMA21_BOUNCE_LONG', 'EMA21_REJECTION_SHORT',
        'EMA50_BOUNCE_LONG', 'EMA50_REJECTION_SHORT',
        'RSI_OVERSOLD_LONG', 'RSI_OVERBOUGHT_SHORT'
    ]
    for reason in entry_reasons:
        df[f'reason_{reason}'] = (df['entry_reason'] == reason).astype(int)

    # ========================================
    # NEW FEATURES: REGIME CLASSIFICATION
    # ========================================

    # Calculate rolling ATR mean for regime detection
    df['atr_ma50'] = df['entry_atr'].rolling(window=50, min_periods=1).mean()

    # Feature 37: Volatility Regime (ATR relative to its MA)
    df['regime_volatility'] = df['entry_atr'] / df['atr_ma50']

    # Feature 38: Trend Regime (ADX strength)
    df['regime_trend'] = df['entry_adx']

    # Feature 39: High volatility regime flag (>75th percentile)
    atr_75th = df['entry_atr'].quantile(0.75)
    df['high_vol_regime'] = (df['entry_atr'] > atr_75th).astype(int)

    # Feature 40: Strong trend regime flag (ADX > 25)
    df['strong_trend_regime'] = (df['entry_adx'] > 25).astype(int)

    # Feature 41: Combined regime (high vol + strong trend = best for big winners)
    df['explosive_regime'] = ((df['high_vol_regime'] == 1) &
                              (df['strong_trend_regime'] == 1)).astype(int)

    # ========================================
    # NEW FEATURES: BIG WINNER SIGNATURES
    # ========================================

    # Feature 42: EMA separation (wide separation = strong trend)
    df['ema_separation'] = abs(df['entry_ema9'] - df['entry_ema50']) / df['entry_price']

    # Feature 43: RSI momentum zone (>55 for longs, <45 for shorts)
    df['rsi_momentum_zone'] = np.where(
        df['direction'] == 'BUY',
        (df['entry_rsi'] > 55).astype(int),
        (df['entry_rsi'] < 45).astype(int)
    )

    # Feature 44: MACD histogram alignment (same sign as direction)
    df['macd_aligned'] = np.where(
        df['direction'] == 'BUY',
        (df['entry_macd_histogram'] > 0).astype(int),
        (df['entry_macd_histogram'] < 0).astype(int)
    )

    # Feature 45: Price momentum (price distance from EMA50)
    df['price_momentum'] = (df['entry_price'] - df['entry_ema50']) / df['entry_ema50']

    # Feature 46: Volume expansion (if volume data available)
    if 'entry_volume_ratio' in df.columns:
        df['volume_expansion'] = (df['entry_volume_ratio'] > 1.5).astype(int)
    else:
        # Calculate volume ratio manually if not available
        df['volume_ma20'] = df['entry_volume'].rolling(window=20, min_periods=1).mean()
        df['volume_expansion'] = (df['entry_volume'] > 1.5 * df['volume_ma20']).astype(int)

    # ========================================
    # CLEANUP
    # ========================================

    # Handle NaN and infinite values
    df = df.replace([np.inf, -np.inf], np.nan)
    df = df.fillna(0)

    logger.info(f"Enhanced features engineered. Shape: {df.shape}")
    logger.info(f"Regime features: volatility regime, trend regime, explosive regime")
    logger.info(f"Big winner features: EMA separation, RSI momentum zone, MACD alignment, price momentum, volume expansion")

    return df


def get_enhanced_regression_feature_columns():
    """
    Get list of enhanced feature column names (46 features total)

    Returns:
        List of 46 feature column names
    """
    return [
        # Original 36 features
        'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
        'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',
        'emas_bullish', 'emas_bearish',
        'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',
        'atr_pct', 'bb_width_pct',
        'price_to_bb_upper', 'price_to_bb_lower',
        'macd_signal_diff', 'macd_histogram_normalized',
        'adx_normalized', 'adx_strong_trend',
        'volume_normalized',
        'direction_long',
        'hour', 'day_of_week', 'month',
        'is_market_hours', 'is_monday', 'is_friday',
        'reason_EMA9_BOUNCE_LONG', 'reason_EMA9_REJECTION_SHORT',
        'reason_EMA21_BOUNCE_LONG', 'reason_EMA21_REJECTION_SHORT',
        'reason_EMA50_BOUNCE_LONG', 'reason_EMA50_REJECTION_SHORT',
        'reason_RSI_OVERSOLD_LONG', 'reason_RSI_OVERBOUGHT_SHORT',

        # New regime features (5)
        'regime_volatility',
        'regime_trend',
        'high_vol_regime',
        'strong_trend_regime',
        'explosive_regime',

        # New big winner signature features (5)
        'ema_separation',
        'rsi_momentum_zone',
        'macd_aligned',
        'price_momentum',
        'volume_expansion'
    ]
