"""
MFE Prediction Service
Predicts expected Maximum Favorable Excursion (MFE) for trade entry decisions
HOUR timeframe only

CORRECT APPROACH:
1. Build base feature vector (technical indicators)
2. Run TWO predictions: one for LONG (direction_long=1), one for SHORT (direction_long=0)
3. Choose direction with HIGHEST predicted MFE
4. Only approve entry if best_pred >= threshold (4.0)
"""
import logging
import numpy as np
import pandas as pd
import joblib
import json
from typing import Dict, Any
from tensorflow import keras

from app.config import Config
from app.services.enhanced_regression_feature_engineering import (
    engineer_enhanced_regression_features,
    get_enhanced_regression_feature_columns
)

logger = logging.getLogger(__name__)


class MFEPredictionService:
    """Service for predicting MFE (Maximum Favorable Excursion) for trade entries"""

    def __init__(self):
        self.model = None
        self.scaler_X = None
        self.scaler_y = None
        self.optimal_threshold = None
        self.metadata = None
        self.feature_columns = None
        self._load_models()

    def _load_models(self):
        """Load MFE regression model and scalers (HOUR timeframe only)"""
        try:
            model_dir = Config.MODEL_DIR
            model_prefix = 'mfe_regression_hour'

            logger.info(f"Loading MFE regression model from: {model_dir}")

            # Load neural network model
            self.model = keras.models.load_model(
                f'{model_dir}/nn_model_{model_prefix}.h5',
                compile=False
            )

            # Load scalers
            self.scaler_X = joblib.load(f'{model_dir}/scaler_X_{model_prefix}.pkl')
            self.scaler_y = joblib.load(f'{model_dir}/scaler_y_{model_prefix}.pkl')

            # Load optimal threshold
            with open(f'{model_dir}/optimal_threshold_{model_prefix}.json', 'r') as f:
                threshold_config = json.load(f)
                self.optimal_threshold = threshold_config['optimal_threshold_log']

            # Load metadata
            with open(f'{model_dir}/metadata_{model_prefix}.json', 'r') as f:
                self.metadata = json.load(f)

            # Get feature columns
            self.feature_columns = get_enhanced_regression_feature_columns()

            logger.info(f"✓ MFE model loaded successfully")
            logger.info(f"  - Features: {len(self.feature_columns)}")
            logger.info(f"  - Optimal threshold (log): {self.optimal_threshold:.2f}")
            logger.info(f"  - Model version: {self.metadata.get('version', 'unknown')}")

        except Exception as e:
            logger.error(f"Failed to load MFE model: {e}", exc_info=True)
            raise

    def predict_entry_decision(
        self,
        current_price: float,
        technical_indicators: Dict[str, float]
    ) -> Dict[str, Any]:
        """
        Determine whether to enter a trade and in which direction (BUY or SELL)

        CORRECT STRATEGY (Dual Prediction):
        1. Build base feature vector from technical indicators
        2. Run prediction for LONG (direction_long=1)
        3. Run prediction for SHORT (direction_long=0)
        4. Choose direction with HIGHEST predicted MFE
        5. Only approve if best_pred >= threshold (4.0)

        Args:
            current_price: Current market price
            technical_indicators: Dict with all technical indicators:
                - entry_ema9, entry_ema21, entry_ema50
                - entry_rsi
                - entry_macd, entry_macd_signal, entry_macd_histogram
                - entry_bb_upper, entry_bb_middle, entry_bb_lower
                - entry_adx, entry_atr
                - entry_volume

        Returns:
            Dictionary with entry decision:
            {
                'should_enter': bool,              # True if should enter
                'direction': str,                  # "BUY" or "SELL" (best direction)
                'predicted_log_mfe': float,        # Predicted log-MFE for chosen direction
                'expected_mfe_dollars': float,     # Expected MFE in dollars
                'expected_mfe_ticks': float,       # Expected MFE in ticks (dollars * 10)
                'threshold_log': float,            # Threshold used (4.0)
                'confidence_score': float,         # 0-1 confidence
                'both_predictions': {              # Both predictions for transparency
                    'long': {'log_mfe': float, 'mfe_dollars': float, 'mfe_ticks': float},
                    'short': {'log_mfe': float, 'mfe_dollars': float, 'mfe_ticks': float}
                }
            }
        """
        try:
            # Validate required indicators
            required = ['entry_ema9', 'entry_ema21', 'entry_ema50', 'entry_rsi',
                       'entry_macd', 'entry_macd_signal', 'entry_macd_histogram',
                       'entry_bb_upper', 'entry_bb_middle', 'entry_bb_lower',
                       'entry_adx', 'entry_atr']

            missing = [k for k in required if technical_indicators.get(k) is None]
            if missing:
                raise ValueError(f"Missing required technical indicators: {missing}")

            # ========================================
            # STEP 1: Build base feature dict
            # ========================================
            base_features = {
                'entry_price': current_price,
                'entry_ema9': technical_indicators['entry_ema9'],
                'entry_ema21': technical_indicators['entry_ema21'],
                'entry_ema50': technical_indicators['entry_ema50'],
                'entry_rsi': technical_indicators['entry_rsi'],
                'entry_macd': technical_indicators['entry_macd'],
                'entry_macd_signal': technical_indicators['entry_macd_signal'],
                'entry_macd_histogram': technical_indicators['entry_macd_histogram'],
                'entry_bb_upper': technical_indicators['entry_bb_upper'],
                'entry_bb_middle': technical_indicators['entry_bb_middle'],
                'entry_bb_lower': technical_indicators['entry_bb_lower'],
                'entry_adx': technical_indicators['entry_adx'],
                'entry_atr': technical_indicators['entry_atr'],
                'entry_volume': technical_indicators.get('entry_volume', 0),
                'entry_reason': 'ML_ENTRY',  # Default reason for ML-only entries
                'entry_time': pd.Timestamp.now()  # For time features
            }

            # ========================================
            # STEP 2A: Predict for LONG direction
            # ========================================
            features_long = base_features.copy()
            features_long['direction'] = 'BUY'

            pred_long_log, pred_long_dollars = self._predict_single_direction(features_long)
            pred_long_ticks = pred_long_dollars * 10  # Natural gas: $1 = 10 ticks

            # ========================================
            # STEP 2B: Predict for SHORT direction
            # ========================================
            features_short = base_features.copy()
            features_short['direction'] = 'SELL'

            pred_short_log, pred_short_dollars = self._predict_single_direction(features_short)
            pred_short_ticks = pred_short_dollars * 10

            logger.info(
                f"Dual MFE Predictions - "
                f"LONG: {pred_long_log:.2f} (${pred_long_dollars:.2f}), "
                f"SHORT: {pred_short_log:.2f} (${pred_short_dollars:.2f})"
            )

            # ========================================
            # STEP 3: Choose direction with HIGHEST predicted MFE
            # ========================================
            if pred_long_log >= pred_short_log:
                best_direction = "BUY"
                best_pred_log = pred_long_log
                best_pred_dollars = pred_long_dollars
                best_pred_ticks = pred_long_ticks
            else:
                best_direction = "SELL"
                best_pred_log = pred_short_log
                best_pred_dollars = pred_short_dollars
                best_pred_ticks = pred_short_ticks

            # ========================================
            # STEP 4: Apply threshold (4.0)
            # ========================================
            should_enter = best_pred_log >= self.optimal_threshold

            # Calculate confidence score
            confidence_score = self._calculate_confidence(
                best_pred_log - self.optimal_threshold
            )

            # Build result
            result = {
                'should_enter': bool(should_enter),
                'direction': best_direction,
                'predicted_log_mfe': float(best_pred_log),
                'expected_mfe_dollars': float(best_pred_dollars),
                'expected_mfe_ticks': float(best_pred_ticks),
                'threshold_log': float(self.optimal_threshold),
                'confidence_score': float(confidence_score),
                'both_predictions': {
                    'long': {
                        'log_mfe': float(pred_long_log),
                        'mfe_dollars': float(pred_long_dollars),
                        'mfe_ticks': float(pred_long_ticks)
                    },
                    'short': {
                        'log_mfe': float(pred_short_log),
                        'mfe_dollars': float(pred_short_dollars),
                        'mfe_ticks': float(pred_short_ticks)
                    }
                },
                'current_price': float(current_price),
                'model_version': self.metadata.get('version', 'unknown')
            }

            logger.info(
                f"DECISION: {best_direction} - "
                f"MFE: {best_pred_log:.2f} (${best_pred_dollars:.2f}), "
                f"Threshold: {self.optimal_threshold:.2f}, "
                f"Enter: {should_enter}"
            )

            return result

        except Exception as e:
            logger.error(f"MFE prediction error: {e}", exc_info=True)
            raise

    def _predict_single_direction(
        self,
        features: Dict[str, Any]
    ) -> tuple[float, float]:
        """
        Run prediction for a single direction

        Args:
            features: Feature dict with 'direction' set to 'BUY' or 'SELL'

        Returns:
            Tuple of (predicted_log_mfe, predicted_mfe_dollars)
        """
        # Create DataFrame for feature engineering
        df = pd.DataFrame([features])

        # Engineer 46 features (includes direction_long indicator)
        df_engineered = engineer_enhanced_regression_features(df)

        # Extract feature array
        X = df_engineered[self.feature_columns].values

        # Scale features
        X_scaled = self.scaler_X.transform(X)

        # Predict log-transformed MFE
        y_pred_scaled = self.model.predict(X_scaled, verbose=0).flatten()
        predicted_log_mfe = self.scaler_y.inverse_transform(
            y_pred_scaled.reshape(-1, 1)
        ).flatten()[0]

        # Convert to dollars (inverse log transform)
        predicted_mfe_dollars = self._inverse_log_transform(predicted_log_mfe)

        return predicted_log_mfe, predicted_mfe_dollars

    def _inverse_log_transform(self, y_log: float) -> float:
        """
        Inverse log transformation
        y = sign(y_log) * (exp(abs(y_log)) - 1)
        """
        return np.sign(y_log) * (np.exp(np.abs(y_log)) - 1)

    def _calculate_confidence(self, distance: float) -> float:
        """
        Calculate confidence score from distance to threshold

        Args:
            distance: predicted_mfe_log - threshold

        Returns:
            Confidence score 0-1:
            - 0.5 = exactly at threshold
            - 1.0 = far above threshold (distance >= 2.0)
            - 0.0 = far below threshold (distance <= -2.0)
        """
        # Normalize distance to 0-1 range
        # distance of +/- 2.0 in log-space is very significant
        normalized = (distance + 2.0) / 4.0  # Map [-2, 2] to [0, 1]
        return float(np.clip(normalized, 0.0, 1.0))

    def get_model_info(self) -> Dict[str, Any]:
        """
        Get information about the loaded MFE model

        Returns:
            Dictionary with model metadata
        """
        return {
            'model_type': 'mfe_regression',
            'timeframe': 'HOUR',
            'version': self.metadata.get('version', 'unknown'),
            'target': self.metadata.get('target', 'max_profit_reached'),
            'transformation': self.metadata.get('transformation', 'log_transform'),
            'num_features': len(self.feature_columns),
            'optimal_threshold_log': float(self.optimal_threshold),
            'training_backtest_id': self.metadata.get('training_backtest_id'),
            'trained_at': self.metadata.get('trained_at'),
            'metrics': {
                'log_transformed': self.metadata.get('log_transformed_metrics', {}),
                'raw_scale': self.metadata.get('raw_scale_metrics', {})
            },
            'why_this_works': self.metadata.get('why_this_works', []),
            'approach': 'Dual prediction: predicts MFE for both LONG and SHORT, chooses best direction'
        }

    def reload_model(self):
        """Reload model from disk (useful after retraining)"""
        logger.info("Reloading MFE regression model...")
        self._load_models()
        logger.info("MFE model reloaded successfully")
