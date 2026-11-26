"""
MFE Binary Prediction Service (15-MINUTE)
Predicts probability that a trade will reach >= $50 MFE
Uses binary classifier trained on 2020-2023 data, validated on 2024-2025

USAGE:
1. Build base feature vector (technical indicators at entry)
2. Run TWO predictions: one for BUY (direction_encoded=1), one for SELL (direction_encoded=-1)
3. Choose direction with HIGHEST predicted probability
4. Only approve entry if best_prob >= 0.60 (optimal threshold from validation)
"""
import logging
import numpy as np
import pandas as pd
import joblib
from typing import Dict, Any
from tensorflow import keras

from app.config import Config

logger = logging.getLogger(__name__)


class MFEBinaryPredictionService15Min:
    """Service for predicting MFE binary classification (15-minute timeframe)"""

    def __init__(self):
        self.model = None
        self.scaler_X = None
        self.optimal_threshold = 0.60  # From out-of-sample validation
        self.mfe_threshold_dollars = 50.0
        self.feature_columns = None
        self._load_model()

    def _load_model(self):
        """Load MFE binary classifier model and scaler (15-MINUTE timeframe)"""
        try:
            model_dir = Config.MODEL_DIR
            model_suffix = 'mfe_binary_classifier_minute_15'

            logger.info(f"Loading MFE binary classifier (15-min) from: {model_dir}")

            # Load neural network model
            self.model = keras.models.load_model(
                f'{model_dir}/nn_model_{model_suffix}.h5',
                compile=False
            )

            # Load scaler
            self.scaler_X = joblib.load(f'{model_dir}/scaler_X_{model_suffix}.pkl')

            # Define feature columns (same order as training)
            self.feature_columns = [
                'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
                'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',
                'emas_bullish', 'emas_bearish',
                'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',
                'atr_pct', 'bb_width_pct', 'price_to_bb_upper', 'price_to_bb_lower',
                'macd_signal_diff', 'macd_histogram_normalized',
                'adx_normalized', 'adx_strong_trend', 'volume_normalized',
                'direction_encoded'  # BUY=1, SELL=-1
            ]

            logger.info(f"✓ MFE Binary Classifier (15-min) loaded successfully")
            logger.info(f"  - Features: {len(self.feature_columns)}")
            logger.info(f"  - Optimal threshold: {self.optimal_threshold:.2f}")
            logger.info(f"  - MFE threshold: ${self.mfe_threshold_dollars}")

        except Exception as e:
            logger.error(f"Failed to load MFE binary classifier: {e}", exc_info=True)
            raise

    def predict_entry_decision(
        self,
        current_price: float,
        technical_indicators: Dict[str, float]
    ) -> Dict[str, Any]:
        """
        Determine whether to enter a trade and in which direction (BUY or SELL)

        STRATEGY (Dual Binary Prediction):
        1. Build base feature vector from technical indicators
        2. Run prediction for BUY (direction_encoded=1)
        3. Run prediction for SELL (direction_encoded=-1)
        4. Choose direction with HIGHEST probability
        5. Only approve if best_prob >= 0.60

        Args:
            current_price: Current market price
            technical_indicators: Dict with all technical indicators:
                - entry_ema9, entry_ema21, entry_ema50
                - entry_rsi
                - entry_macd, entry_macd_signal, entry_macd_histogram
                - entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width
                - entry_adx, entry_atr
                - entry_volume, entry_volume_sma, entry_volume_ratio

        Returns:
            Dictionary with entry decision:
            {
                'should_enter': bool,              # True if should enter
                'direction': str,                  # "BUY" or "SELL" (best direction)
                'probability': float,              # Probability for chosen direction (0-1)
                'threshold': float,                # Threshold used (0.60)
                'confidence_score': float,         # How far above threshold (0-1)
                'both_predictions': {              # Both predictions for transparency
                    'buy': float,                   # Probability for BUY
                    'sell': float                   # Probability for SELL
                },
                'expected_mfe_threshold': float,   # $50 threshold
                'current_price': float,
                'technical_summary': dict          # Key technical indicators
            }
        """
        try:
            # Validate required indicators
            required = ['entry_ema9', 'entry_ema21', 'entry_ema50', 'entry_rsi',
                       'entry_macd', 'entry_macd_signal', 'entry_macd_histogram',
                       'entry_bb_upper', 'entry_bb_middle', 'entry_bb_lower', 'entry_bb_width',
                       'entry_adx', 'entry_atr']

            missing = [k for k in required if technical_indicators.get(k) is None]
            if missing:
                raise ValueError(f"Missing required technical indicators: {missing}")

            # ========================================
            # STEP 1: Engineer features from raw indicators
            # ========================================
            engineered_features = self._engineer_features(current_price, technical_indicators)

            # ========================================
            # STEP 2A: Predict for BUY direction
            # ========================================
            prob_buy = self._predict_single_direction(engineered_features, direction='BUY')

            # ========================================
            # STEP 2B: Predict for SELL direction
            # ========================================
            prob_sell = self._predict_single_direction(engineered_features, direction='SELL')

            logger.info(
                f"Dual MFE Binary Predictions (15-min) - "
                f"BUY: {prob_buy:.4f}, SELL: {prob_sell:.4f}"
            )

            # ========================================
            # STEP 3: Choose direction with HIGHEST probability
            # ========================================
            if prob_buy >= prob_sell:
                best_direction = "BUY"
                best_prob = prob_buy
            else:
                best_direction = "SELL"
                best_prob = prob_sell

            # ========================================
            # STEP 4: Apply threshold (0.60)
            # ========================================
            should_enter = best_prob >= self.optimal_threshold

            # Calculate confidence score (how far above threshold)
            if should_enter:
                confidence_score = min((best_prob - self.optimal_threshold) / (1.0 - self.optimal_threshold), 1.0)
            else:
                confidence_score = 0.0

            # Build technical summary
            technical_summary = {
                'price': current_price,
                'ema9': technical_indicators['entry_ema9'],
                'ema21': technical_indicators['entry_ema21'],
                'ema50': technical_indicators['entry_ema50'],
                'rsi': technical_indicators['entry_rsi'],
                'adx': technical_indicators['entry_adx'],
                'atr': technical_indicators['entry_atr'],
                'bb_width_pct': engineered_features['bb_width_pct'] * 100,
                'emas_aligned': bool(engineered_features.get('emas_bullish', 0) or engineered_features.get('emas_bearish', 0))
            }

            # Build result
            result = {
                'should_enter': bool(should_enter),
                'direction': best_direction,
                'probability': float(best_prob),
                'threshold': float(self.optimal_threshold),
                'confidence_score': float(confidence_score),
                'both_predictions': {
                    'buy': float(prob_buy),
                    'sell': float(prob_sell)
                },
                'expected_mfe_threshold': float(self.mfe_threshold_dollars),
                'current_price': float(current_price),
                'technical_summary': technical_summary,
                'model': 'mfe_binary_classifier_minute_15'
            }

            logger.info(
                f"DECISION (15-min): {best_direction} - "
                f"Probability: {best_prob:.4f}, "
                f"Threshold: {self.optimal_threshold:.2f}, "
                f"Enter: {should_enter}"
            )

            return result

        except Exception as e:
            logger.error(f"MFE binary prediction error (15-min): {e}", exc_info=True)
            raise

    def _engineer_features(
        self,
        current_price: float,
        indicators: Dict[str, float]
    ) -> Dict[str, float]:
        """Engineer features from raw technical indicators"""

        # EMA relationships
        price_to_ema9 = (current_price - indicators['entry_ema9']) / indicators['entry_ema9']
        price_to_ema21 = (current_price - indicators['entry_ema21']) / indicators['entry_ema21']
        price_to_ema50 = (current_price - indicators['entry_ema50']) / indicators['entry_ema50']
        ema9_to_ema21 = (indicators['entry_ema9'] - indicators['entry_ema21']) / indicators['entry_ema21']
        ema9_to_ema50 = (indicators['entry_ema9'] - indicators['entry_ema50']) / indicators['entry_ema50']
        ema21_to_ema50 = (indicators['entry_ema21'] - indicators['entry_ema50']) / indicators['entry_ema50']

        # EMA alignment
        emas_bullish = int((indicators['entry_ema9'] > indicators['entry_ema21']) and
                           (indicators['entry_ema21'] > indicators['entry_ema50']))
        emas_bearish = int((indicators['entry_ema9'] < indicators['entry_ema21']) and
                           (indicators['entry_ema21'] < indicators['entry_ema50']))

        # RSI features
        rsi = indicators['entry_rsi']
        rsi_oversold = int(rsi < 30)
        rsi_overbought = int(rsi > 70)
        rsi_normalized = rsi / 100.0
        rsi_midpoint_dist = abs(rsi - 50) / 50.0

        # Volatility
        atr_pct = indicators['entry_atr'] / current_price
        bb_width_pct = indicators['entry_bb_width'] / indicators['entry_bb_middle']
        price_to_bb_upper = (current_price - indicators['entry_bb_upper']) / indicators['entry_bb_upper']
        price_to_bb_lower = (current_price - indicators['entry_bb_lower']) / indicators['entry_bb_lower']

        # MACD
        macd_signal_diff = indicators['entry_macd'] - indicators['entry_macd_signal']
        macd_histogram_normalized = indicators['entry_macd_histogram'] / current_price

        # ADX
        adx_normalized = indicators['entry_adx'] / 100.0
        adx_strong_trend = int(indicators['entry_adx'] > 25)

        # Volume
        volume_normalized = indicators.get('entry_volume_ratio', 1.0)

        return {
            'price_to_ema9': price_to_ema9,
            'price_to_ema21': price_to_ema21,
            'price_to_ema50': price_to_ema50,
            'ema9_to_ema21': ema9_to_ema21,
            'ema9_to_ema50': ema9_to_ema50,
            'ema21_to_ema50': ema21_to_ema50,
            'emas_bullish': emas_bullish,
            'emas_bearish': emas_bearish,
            'rsi_oversold': rsi_oversold,
            'rsi_overbought': rsi_overbought,
            'rsi_normalized': rsi_normalized,
            'rsi_midpoint_dist': rsi_midpoint_dist,
            'atr_pct': atr_pct,
            'bb_width_pct': bb_width_pct,
            'price_to_bb_upper': price_to_bb_upper,
            'price_to_bb_lower': price_to_bb_lower,
            'macd_signal_diff': macd_signal_diff,
            'macd_histogram_normalized': macd_histogram_normalized,
            'adx_normalized': adx_normalized,
            'adx_strong_trend': adx_strong_trend,
            'volume_normalized': volume_normalized
        }

    def _predict_single_direction(
        self,
        features: Dict[str, float],
        direction: str
    ) -> float:
        """
        Run binary prediction for a single direction

        Args:
            features: Engineered features dict
            direction: 'BUY' or 'SELL'

        Returns:
            Probability that trade will reach >= $50 MFE (0-1)
        """
        # Add direction encoding
        direction_encoded = 1 if direction == 'BUY' else -1

        # Build feature vector in correct order
        feature_vector = []
        for col in self.feature_columns:
            if col == 'direction_encoded':
                feature_vector.append(direction_encoded)
            else:
                feature_vector.append(features.get(col, 0.0))

        # Convert to numpy array and reshape
        X = np.array([feature_vector])

        # Scale features
        X_scaled = self.scaler_X.transform(X)

        # Predict
        prob = self.model.predict(X_scaled, verbose=0).flatten()[0]

        return float(prob)
