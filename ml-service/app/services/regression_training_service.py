"""
Regression training service for profit prediction
Integrates with existing ML service architecture
"""
import logging
import numpy as np
import pandas as pd
import joblib
import json
from typing import Dict, Any
from datetime import datetime
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
import tensorflow as tf
from tensorflow import keras
from tensorflow.keras import layers, callbacks

from app.config import Config
from app.database.repository import TradeRepository
from app.services.regression_feature_engineering import (
    engineer_regression_features,
    get_regression_feature_columns
)

logger = logging.getLogger(__name__)


class RegressionTrainingService:
    """Service for training profit regression models"""

    def __init__(self, connection_string: str):
        self.repository = TradeRepository(connection_string)

    def train_regression_model(
        self,
        backtest_id: int,
        test_size: float = 0.2,
        random_state: int = 42
    ) -> Dict[str, Any]:
        """
        Train regression model to predict profit/loss amounts

        Args:
            backtest_id: Backtest ID to use for training (e.g., 6180 for 2018-2023)
            test_size: Proportion for test set
            random_state: Random seed

        Returns:
            Dictionary with training results
        """
        logger.info(f"Starting regression training for backtest_id: {backtest_id}")

        # Fetch training data using repository
        df = self._fetch_training_data(backtest_id)

        if len(df) == 0:
            raise ValueError(f"No training data found for backtest_id: {backtest_id}")

        logger.info(f"Loaded {len(df):,} trades")

        # Engineer features
        df = engineer_regression_features(df)

        # Get features and target
        feature_cols = get_regression_feature_columns()
        X = df[feature_cols].values
        y = df['profit_loss'].values

        logger.info(f"Features shape: {X.shape}")
        logger.info(f"Target stats: min=${y.min():.2f}, max=${y.max():.2f}, mean=${y.mean():.2f}")

        # Split data
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state, shuffle=True
        )

        logger.info(f"Train: {len(X_train):,}, Test: {len(X_test):,}")

        # Scale features
        scaler_X = StandardScaler()
        X_train_scaled = scaler_X.fit_transform(X_train)
        X_test_scaled = scaler_X.transform(X_test)

        # Scale targets (helps training stability)
        scaler_y = StandardScaler()
        y_train_scaled = scaler_y.fit_transform(y_train.reshape(-1, 1)).flatten()
        y_test_scaled = scaler_y.transform(y_test.reshape(-1, 1)).flatten()

        # Build and train model
        model = self._build_regression_model(input_dim=X_train_scaled.shape[1])

        # Callbacks
        early_stop = callbacks.EarlyStopping(
            monitor='val_loss',
            patience=15,
            restore_best_weights=True,
            verbose=1
        )

        reduce_lr = callbacks.ReduceLROnPlateau(
            monitor='val_loss',
            factor=0.5,
            patience=7,
            min_lr=0.00001,
            verbose=1
        )

        # Train
        logger.info("Training model...")
        history = model.fit(
            X_train_scaled, y_train_scaled,
            validation_split=0.2,
            epochs=100,
            batch_size=32,
            callbacks=[early_stop, reduce_lr],
            verbose=1
        )

        # Evaluate
        y_pred_scaled = model.predict(X_test_scaled, verbose=0).flatten()
        y_pred = scaler_y.inverse_transform(y_pred_scaled.reshape(-1, 1)).flatten()

        mae = mean_absolute_error(y_test, y_pred)
        rmse = np.sqrt(mean_squared_error(y_test, y_pred))
        r2 = r2_score(y_test, y_pred)

        # Directional accuracy
        correct_direction = ((y_pred > 0) == (y_test > 0)).mean()

        # Correlation
        correlation = np.corrcoef(y_pred, y_test)[0, 1]

        logger.info(f"Test MAE: ${mae:.2f}")
        logger.info(f"Test RMSE: ${rmse:.2f}")
        logger.info(f"R² Score: {r2:.4f}")
        logger.info(f"Directional Accuracy: {correct_direction * 100:.2f}%")

        # Save model
        model_path = self._save_model(
            model, scaler_X, scaler_y, feature_cols,
            backtest_id, mae, rmse, r2, correct_direction, correlation,
            len(df), len(X_train), len(X_test), y
        )

        logger.info(f"Model saved to: {model_path}")

        return {
            'success': True,
            'backtest_id': backtest_id,
            'total_trades': len(df),
            'train_trades': len(X_train),
            'test_trades': len(X_test),
            'test_metrics': {
                'mae': float(mae),
                'rmse': float(rmse),
                'r2': float(r2),
                'directional_accuracy': float(correct_direction),
                'correlation': float(correlation)
            },
            'target_stats': {
                'min': float(y.min()),
                'max': float(y.max()),
                'mean': float(y.mean()),
                'std': float(y.std())
            },
            'model_path': model_path,
            'next_steps': [
                'Run threshold optimization to find optimal profit cutoff',
                'Validate on out-of-sample data (backtest_id 6186)'
            ]
        }

    def _fetch_training_data(self, backtest_id: int) -> pd.DataFrame:
        """Fetch training data from database"""
        conn = self.repository.get_connection()

        query = f"""
        SELECT
            trade_id, backtest_id, entry_time, exit_time, direction, entry_reason,
            entry_price, exit_price, profit_loss, size,
            entry_rsi, entry_ema9, entry_ema21, entry_ema50,
            entry_macd, entry_macd_signal, entry_macd_histogram,
            entry_bb_upper, entry_bb_middle, entry_bb_lower,
            entry_adx, entry_atr, entry_volume
        FROM backtest_trades
        WHERE backtest_id = {backtest_id}
        ORDER BY entry_time
        """

        df = pd.read_sql(query, conn)
        conn.close()

        logger.info(f"Fetched {len(df):,} trades from backtest_id {backtest_id}")
        return df

    def _build_regression_model(self, input_dim: int):
        """Build neural network for profit regression"""
        model = keras.Sequential([
            layers.Input(shape=(input_dim,)),

            # Layer 1
            layers.Dense(128, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001)),
            layers.Dropout(0.3),
            layers.BatchNormalization(),

            # Layer 2
            layers.Dense(64, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001)),
            layers.Dropout(0.3),
            layers.BatchNormalization(),

            # Layer 3
            layers.Dense(32, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001)),
            layers.Dropout(0.2),

            # Layer 4
            layers.Dense(16, activation='relu'),

            # Output
            layers.Dense(1, activation='linear')
        ])

        # Use Huber loss (robust to outliers)
        model.compile(
            optimizer=keras.optimizers.Adam(learning_rate=0.001),
            loss=keras.losses.Huber(delta=100.0),
            metrics=['mae', 'mse']
        )

        return model

    def _save_model(self, model, scaler_X, scaler_y, feature_cols,
                   backtest_id, mae, rmse, r2, directional_accuracy,
                   correlation, total_trades, train_trades, test_trades, y):
        """Save model and metadata"""
        # Create model directory
        model_dir = '/var/ml-models'
        model_prefix = 'regression_hour'  # Following naming convention

        # Save model files
        model.save(f'{model_dir}/nn_model_{model_prefix}.h5')
        joblib.dump(scaler_X, f'{model_dir}/scaler_X_{model_prefix}.pkl')
        joblib.dump(scaler_y, f'{model_dir}/scaler_y_{model_prefix}.pkl')

        # Save metadata
        metadata = {
            'model_type': 'regression',
            'model_subtype': 'profit_prediction',
            'version': '1.0',
            'trained_at': datetime.now().isoformat(),
            'training_backtest_id': backtest_id,
            'num_features': len(feature_cols),
            'feature_names': feature_cols,
            'total_trades': total_trades,
            'train_trades': train_trades,
            'test_trades': test_trades,
            'test_metrics': {
                'mae': float(mae),
                'rmse': float(rmse),
                'r2': float(r2),
                'directional_accuracy': float(directional_accuracy),
                'correlation': float(correlation)
            },
            'target_stats': {
                'min': float(y.min()),
                'max': float(y.max()),
                'mean': float(y.mean()),
                'std': float(y.std())
            }
        }

        with open(f'{model_dir}/metadata_{model_prefix}.json', 'w') as f:
            json.dump(metadata, f, indent=2)

        return model_dir
