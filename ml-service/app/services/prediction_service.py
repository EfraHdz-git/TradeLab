"""
Prediction service for ensemble ML models
"""
import logging
import numpy as np
from typing import Dict, Any, List

from app.config import Config
from app.models.model_manager import ModelManager
from app.services.feature_engineering import engineer_features_from_dict, get_feature_columns
from app.services.exit_feature_engineering import engineer_exit_features_from_dict, get_exit_feature_columns
from app.services.profit_reversal_feature_engineering import engineer_profit_reversal_features_from_dict, get_profit_reversal_feature_columns
import pandas as pd

logger = logging.getLogger(__name__)


class PredictionService:
    """Service for making predictions using ensemble ML models"""

    def __init__(self):
        self.model_manager = ModelManager()
        self.loaded_models = {}  # Cache loaded models by timeframe

    def predict(
        self,
        timeframe: str,
        features: Dict[str, float]
    ) -> Dict[str, Any]:
        """
        Make a single prediction using the ensemble model

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)
            features: Dictionary of feature values

        Returns:
            Dictionary with prediction results
        """
        # Validate timeframe
        if timeframe not in Config.TIMEFRAMES:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        # Load models if not cached
        if timeframe not in self.loaded_models:
            logger.info(f"Loading models for timeframe: {timeframe}")
            self.loaded_models[timeframe] = self.model_manager.load_models(timeframe)

        models = self.loaded_models[timeframe]

        # Prepare feature array (with feature engineering for HOUR)
        feature_array = self._prepare_feature_array(features, timeframe)

        # Scale features
        feature_scaled = models['scaler'].transform(feature_array)

        # Get predictions from each model
        rf_proba = models['rf'].predict_proba(feature_array)[0, 1]
        xgb_proba = models['xgb'].predict_proba(feature_array)[0, 1]
        nn_proba = models['nn'].predict(feature_scaled)[0, 0]

        # Majority voting: at least 2 out of 3 must approve
        rf_vote = rf_proba >= 0.5
        xgb_vote = xgb_proba >= 0.5
        nn_vote = nn_proba >= 0.5
        votes = sum([rf_vote, xgb_vote, nn_vote])
        ensemble_approved = bool(votes >= 2)

        # Calculate average probability for reporting
        ensemble_proba = float((rf_proba + xgb_proba + nn_proba) / 3)

        logger.info(f"Prediction for {timeframe} - Votes: {votes}/3, Avg Prob: {ensemble_proba:.4f}, Approved: {ensemble_approved}")

        return {
            'approved': ensemble_approved,
            'ensemble_probability': ensemble_proba,
            'individual_probabilities': {
                'random_forest': float(rf_proba),
                'xgboost': float(xgb_proba),
                'neural_network': float(nn_proba)
            },
            'timeframe': timeframe
        }

    def predict_batch(
        self,
        timeframe: str,
        features_list: List[Dict[str, float]]
    ) -> List[Dict[str, Any]]:
        """
        Make predictions for multiple trades

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)
            features_list: List of feature dictionaries

        Returns:
            List of prediction results
        """
        # Validate timeframe
        if timeframe not in Config.TIMEFRAMES:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        # Load models if not cached
        if timeframe not in self.loaded_models:
            logger.info(f"Loading models for timeframe: {timeframe}")
            self.loaded_models[timeframe] = self.model_manager.load_models(timeframe)

        models = self.loaded_models[timeframe]

        # Prepare feature arrays (with feature engineering for HOUR)
        feature_arrays = np.array([
            self._prepare_feature_array(features, timeframe).flatten()
            for features in features_list
        ])

        # Scale features
        features_scaled = models['scaler'].transform(feature_arrays)

        # Get predictions from each model
        rf_probas = models['rf'].predict_proba(feature_arrays)[:, 1]
        xgb_probas = models['xgb'].predict_proba(feature_arrays)[:, 1]
        nn_probas = models['nn'].predict(features_scaled).flatten()

        # Majority voting: at least 2 out of 3 must approve for each trade
        rf_votes = rf_probas >= 0.5
        xgb_votes = xgb_probas >= 0.5
        nn_votes = nn_probas >= 0.5
        vote_counts = rf_votes.astype(int) + xgb_votes.astype(int) + nn_votes.astype(int)
        ensemble_approved = vote_counts >= 2

        # Calculate average probabilities for reporting
        ensemble_probas = (rf_probas + xgb_probas + nn_probas) / 3

        results = []
        for i in range(len(features_list)):
            results.append({
                'approved': bool(ensemble_approved[i]),
                'ensemble_probability': float(ensemble_probas[i]),
                'individual_probabilities': {
                    'random_forest': float(rf_probas[i]),
                    'xgboost': float(xgb_probas[i]),
                    'neural_network': float(nn_probas[i])
                },
                'timeframe': timeframe
            })

        logger.info(f"Batch prediction for {timeframe} - {len(results)} trades processed")

        return results

    def predict_exit(
        self,
        timeframe: str,
        features: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Make an exit prediction using ONLY the Neural Network model
        Predicts whether a losing trade will recover (HOLD) or continue losing (EXIT)

        NOTE: Based on temporal validation (2018-2023 training, 2024-2025 testing):
        - Neural Network: 99.89% accuracy on unseen data
        - Random Forest: 32.70% accuracy (failed - predicted all HOLD)
        - XGBoost: 32.60% accuracy (failed - predicted all HOLD)

        Decision: Use ONLY Neural Network for exit predictions

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)
            features: Dictionary of exit feature values (trade state + technical indicators)

        Returns:
            Dictionary with exit prediction results
        """
        # Validate timeframe
        if timeframe not in Config.TIMEFRAMES:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        # Build exit model key (e.g., "exit_HOUR")
        exit_model_key = f"exit_{timeframe}"

        # Load exit models if not cached
        if exit_model_key not in self.loaded_models:
            logger.info(f"Loading exit models for timeframe: {timeframe}")
            self.loaded_models[exit_model_key] = self.model_manager.load_models(exit_model_key)

        models = self.loaded_models[exit_model_key]

        # Prepare feature array (with exit feature engineering)
        feature_array = self._prepare_exit_feature_array(features)

        # Scale features
        feature_scaled = models['scaler'].transform(feature_array)

        # Use ONLY Neural Network for prediction (1 = HOLD, 0 = EXIT)
        nn_proba = models['nn'].predict(feature_scaled)[0, 0]
        should_hold = bool(nn_proba >= 0.5)
        confidence = float(nn_proba)

        logger.info(f"Exit prediction (NN ONLY) for {timeframe} - Confidence: {confidence:.4f}, Decision: {'HOLD' if should_hold else 'EXIT'}")

        return {
            'should_hold': should_hold,
            'confidence': confidence,
            'model_used': 'neural_network_only',
            'neural_network_probability': float(nn_proba),
            'model_version': exit_model_key
        }

    def predict_profit_reversal(
        self,
        timeframe: str,
        features: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Make a profit reversal prediction using ONLY the Neural Network model
        Predicts whether a profitable trade will HOLD profit (1) or reverse to EXIT (0)

        NOTE: Switched from ensemble to NN-only based on validation results:
        - Neural Network: 59.15% accuracy (best individual model)
        - Random Forest: 54.02% accuracy
        - XGBoost: 55.44% accuracy
        - Ensemble voting: 58.80% accuracy (worse than NN alone)

        Decision: Use ONLY Neural Network for profit reversal predictions

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)
            features: Dictionary of profit reversal features (snapshot indicators)

        Returns:
            Dictionary with profit reversal prediction results
        """
        # Validate timeframe
        if timeframe not in Config.TIMEFRAMES:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        # Build profit_reversal model key (e.g., "profit_reversal_HOUR")
        profit_reversal_model_key = f"profit_reversal_{timeframe}"

        # Load profit_reversal models if not cached
        if profit_reversal_model_key not in self.loaded_models:
            logger.info(f"Loading profit reversal models for timeframe: {timeframe}")
            self.loaded_models[profit_reversal_model_key] = self.model_manager.load_models(profit_reversal_model_key)

        models = self.loaded_models[profit_reversal_model_key]

        # Prepare feature array (with profit reversal feature engineering)
        feature_array = self._prepare_profit_reversal_feature_array(features)

        # Scale features
        feature_scaled = models['scaler'].transform(feature_array)

        # Use ONLY Neural Network for prediction (1 = HOLD, 0 = EXIT)
        nn_proba = models['nn'].predict(feature_scaled)[0, 0]
        should_hold = bool(nn_proba >= 0.5)
        confidence = float(nn_proba)

        logger.info(f"Profit reversal prediction (NN ONLY) for {timeframe} - Confidence: {confidence:.4f}, Decision: {'HOLD' if should_hold else 'EXIT'}")

        return {
            'should_hold': should_hold,
            'confidence': confidence,
            'model_used': 'neural_network_only',
            'neural_network_probability': float(nn_proba),
            'model_version': profit_reversal_model_key
        }

    def _prepare_feature_array(self, features: Dict[str, float], timeframe: str) -> np.ndarray:
        """
        Convert feature dictionary to numpy array in correct order
        Both HOUR and MINUTE_15 use feature engineering to create 32 features

        Args:
            features: Dictionary of feature values
            timeframe: Timeframe identifier (HOUR or MINUTE_15)

        Returns:
            Numpy array of features
        """
        # Both timeframes use the same 32 engineered features
        engineered_features = engineer_features_from_dict(features)
        feature_columns = get_feature_columns()

        # Verify all features are present
        missing_features = [f for f in feature_columns if f not in engineered_features]
        if missing_features:
            raise ValueError(f"Missing engineered features for {timeframe}: {missing_features}")

        feature_array = np.array([[engineered_features[f] for f in feature_columns]])

        return feature_array

    def _prepare_exit_feature_array(self, features: Dict[str, Any]) -> np.ndarray:
        """
        Convert exit feature dictionary to numpy array in correct order
        Uses exit feature engineering to create 44 features

        Args:
            features: Dictionary of exit feature values

        Returns:
            Numpy array of features (2D shape: [1, n_features])
        """
        # Apply exit feature engineering (returns dict)
        engineered_features = engineer_exit_features_from_dict(features)
        feature_columns = get_exit_feature_columns()

        # Verify all features are present
        missing_features = [f for f in feature_columns if f not in engineered_features]
        if missing_features:
            raise ValueError(f"Missing engineered exit features: {missing_features}")

        # Convert to numpy array in correct order (2D: [1, n_features])
        feature_array = np.array([[engineered_features[f] for f in feature_columns]])

        return feature_array

    def _prepare_profit_reversal_feature_array(self, features: Dict[str, Any]) -> np.ndarray:
        """
        Convert profit reversal feature dictionary to numpy array in correct order
        Uses profit reversal feature engineering to create 38 features

        Args:
            features: Dictionary of profit reversal feature values (peak indicators)

        Returns:
            Numpy array of features (2D shape: [1, n_features])
        """
        # Apply profit reversal feature engineering (returns dict)
        engineered_features = engineer_profit_reversal_features_from_dict(features)
        feature_columns = get_profit_reversal_feature_columns()

        # Verify all features are present
        missing_features = [f for f in feature_columns if f not in engineered_features]
        if missing_features:
            raise ValueError(f"Missing engineered profit reversal features: {missing_features}")

        # Convert to numpy array in correct order (2D: [1, n_features])
        feature_array = np.array([[engineered_features[f] for f in feature_columns]])

        return feature_array

    def get_model_info(self, timeframe: str) -> Dict[str, Any]:
        """
        Get information about the loaded model

        Args:
            timeframe: Timeframe identifier

        Returns:
            Dictionary with model information
        """
        if timeframe not in Config.TIMEFRAMES:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        if not self.model_manager.model_exists(timeframe):
            raise FileNotFoundError(f"No models found for timeframe: {timeframe}")

        metadata = self.model_manager.get_metadata(timeframe)

        return {
            'timeframe': timeframe,
            'description': Config.TIMEFRAMES[timeframe]['description'],
            'models_available': self.model_manager.model_exists(timeframe),
            'metadata': metadata
        }

    def reload_models(self, timeframe: str) -> None:
        """
        Reload models from disk (useful after retraining)

        Args:
            timeframe: Timeframe identifier
        """
        logger.info(f"Reloading models for timeframe: {timeframe}")
        if timeframe in self.loaded_models:
            del self.loaded_models[timeframe]

        self.loaded_models[timeframe] = self.model_manager.load_models(timeframe)
        logger.info(f"Models reloaded for timeframe: {timeframe}")
