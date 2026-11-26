"""
Model manager for loading and saving timeframe-specific ML models
"""
import os
import json
import pickle
import logging
import numpy as np
from typing import Dict, Optional, Any
from datetime import datetime
import tensorflow as tf

from app.config import Config

logger = logging.getLogger(__name__)


class PassThroughScaler:
    """
    A no-op scaler that passes data through unchanged.
    Used for legacy HOUR model where scaler was not properly saved.
    """

    def transform(self, X):
        """Return data unchanged"""
        return np.array(X)

    def fit_transform(self, X):
        """Return data unchanged"""
        return np.array(X)


class ModelManager:
    """Manages loading, saving, and metadata for timeframe-specific models"""

    def __init__(self):
        """Initialize model manager and ensure model directory exists"""
        os.makedirs(Config.MODEL_DIR, exist_ok=True)
        logger.info(f"Model directory: {Config.MODEL_DIR}")

    def model_exists(self, timeframe: str) -> bool:
        """
        Check if all required models exist for a timeframe

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)

        Returns:
            True if all models exist, False otherwise
        """
        try:
            paths = Config.get_model_paths(timeframe)

            required_files = ['rf', 'xgb', 'nn', 'scaler']
            exists = all(os.path.exists(paths[key]) for key in required_files)

            if exists:
                logger.info(f"All models found for timeframe: {timeframe}")
            else:
                logger.warning(f"Missing models for timeframe: {timeframe}")
                for key in required_files:
                    if not os.path.exists(paths[key]):
                        logger.warning(f"  Missing: {paths[key]}")

            return exists
        except ValueError as e:
            logger.error(f"Invalid timeframe: {e}")
            return False

    def load_models(self, timeframe: str) -> Dict[str, Any]:
        """
        Load all models for a specific timeframe

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)

        Returns:
            Dictionary with keys: 'rf', 'xgb', 'nn', 'scaler'

        Raises:
            ValueError: If timeframe is invalid or models don't exist
            FileNotFoundError: If model files are missing
        """
        if not self.model_exists(timeframe):
            raise FileNotFoundError(f"Models not found for timeframe: {timeframe}")

        paths = Config.get_model_paths(timeframe)
        models = {}

        try:
            # Load Random Forest
            logger.info(f"Loading Random Forest model: {paths['rf']}")
            with open(paths['rf'], 'rb') as f:
                models['rf'] = pickle.load(f)

            # Load XGBoost
            logger.info(f"Loading XGBoost model: {paths['xgb']}")
            with open(paths['xgb'], 'rb') as f:
                models['xgb'] = pickle.load(f)

            # Load Neural Network
            logger.info(f"Loading Neural Network model: {paths['nn']}")
            models['nn'] = tf.keras.models.load_model(paths['nn'])

            # Load Scaler
            logger.info(f"Loading scaler: {paths['scaler']}")
            with open(paths['scaler'], 'rb') as f:
                scaler_obj = pickle.load(f)

            # Check if scaler is actually a numpy array (corrupted/legacy format)
            if isinstance(scaler_obj, np.ndarray):
                logger.warning(f"Scaler for {timeframe} is numpy array (legacy format), using PassThroughScaler")
                models['scaler'] = PassThroughScaler()
            else:
                models['scaler'] = scaler_obj

            logger.info(f"Successfully loaded all models for timeframe: {timeframe}")
            return models

        except Exception as e:
            logger.error(f"Error loading models for {timeframe}: {e}")
            raise

    def save_models(
        self,
        timeframe: str,
        rf_model,
        xgb_model,
        nn_model,
        scaler,
        metadata: Optional[Dict[str, Any]] = None
    ) -> None:
        """
        Save trained models for a specific timeframe

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)
            rf_model: Trained Random Forest model
            xgb_model: Trained XGBoost model
            nn_model: Trained Neural Network model
            scaler: Fitted StandardScaler
            metadata: Optional metadata about the training

        Raises:
            ValueError: If timeframe is invalid
        """
        paths = Config.get_model_paths(timeframe)

        try:
            # Save Random Forest
            logger.info(f"Saving Random Forest model: {paths['rf']}")
            with open(paths['rf'], 'wb') as f:
                pickle.dump(rf_model, f)

            # Save XGBoost
            logger.info(f"Saving XGBoost model: {paths['xgb']}")
            with open(paths['xgb'], 'wb') as f:
                pickle.dump(xgb_model, f)

            # Save Neural Network
            logger.info(f"Saving Neural Network model: {paths['nn']}")
            nn_model.save(paths['nn'])

            # Save Scaler
            logger.info(f"Saving scaler: {paths['scaler']}")
            with open(paths['scaler'], 'wb') as f:
                pickle.dump(scaler, f)

            # Save metadata
            if metadata:
                self.save_metadata(timeframe, metadata)

            logger.info(f"Successfully saved all models for timeframe: {timeframe}")

        except Exception as e:
            logger.error(f"Error saving models for {timeframe}: {e}")
            raise

    def save_metadata(self, timeframe: str, metadata: Dict[str, Any]) -> None:
        """
        Save model training metadata

        Args:
            timeframe: Timeframe identifier
            metadata: Metadata dictionary to save
        """
        paths = Config.get_model_paths(timeframe)

        # Add timestamp
        metadata['saved_at'] = datetime.utcnow().isoformat()
        metadata['timeframe'] = timeframe

        logger.info(f"Saving metadata: {paths['metadata']}")
        with open(paths['metadata'], 'w') as f:
            json.dump(metadata, f, indent=2)

    def get_metadata(self, timeframe: str) -> Optional[Dict[str, Any]]:
        """
        Load model training metadata

        Args:
            timeframe: Timeframe identifier

        Returns:
            Metadata dictionary or None if not found
        """
        paths = Config.get_model_paths(timeframe)

        if not os.path.exists(paths['metadata']):
            logger.warning(f"Metadata not found: {paths['metadata']}")
            return None

        try:
            logger.info(f"Loading metadata: {paths['metadata']}")
            with open(paths['metadata'], 'r') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error loading metadata for {timeframe}: {e}")
            return None

    def list_available_timeframes(self) -> list[str]:
        """
        List all timeframes that have trained models available

        Returns:
            List of timeframe identifiers
        """
        available = []
        for timeframe in Config.TIMEFRAMES.keys():
            if self.model_exists(timeframe):
                available.append(timeframe)

        logger.info(f"Available timeframes: {available}")
        return available
