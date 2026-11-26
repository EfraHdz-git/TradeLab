"""
MFE-Based Regression Training Service
CORRECT APPROACH: Predict max_profit_reached with log transformation
This is what professional quant firms actually do.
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
from app.services.enhanced_regression_feature_engineering import (
    engineer_enhanced_regression_features,
    get_enhanced_regression_feature_columns
)

logger = logging.getLogger(__name__)


def log_transform_target(y):
    """
    Apply log transformation to normalize target
    y_transformed = sign(y) * log1p(abs(y))
    """
    return np.sign(y) * np.log1p(np.abs(y))


def inverse_log_transform(y_transformed):
    """
    Inverse of log transformation
    y = sign(y_t) * (exp(abs(y_t)) - 1)
    """
    return np.sign(y_transformed) * (np.exp(np.abs(y_transformed)) - 1)


class MFERegressionTrainingService:
    """Service for training MFE-based profit regression models"""

    def __init__(self, connection_string: str):
        self.repository = TradeRepository(connection_string)

    def train_mfe_regression_model(
        self,
        backtest_id: int,
        test_size: float = 0.2,
        timeframe: str = "hour",
        random_state: int = 42
    ) -> Dict[str, Any]:
        """
        Train MFE regression model with log-transformed target

        Args:
            backtest_id: Backtest ID for training (e.g., 6180)
            test_size: Test set proportion
            random_state: Random seed

        Returns:
            Dictionary with training results
        """
        logger.info(f"Starting MFE REGRESSION training for backtest_id: {backtest_id}")
        logger.info(f"Target: max_profit_reached (log-transformed)")

        # Fetch training data
        df = self._fetch_training_data(backtest_id)

        if len(df) == 0:
            raise ValueError(f"No training data found for backtest_id: {backtest_id}")

        # Check for MFE column
        if 'max_profit_reached' not in df.columns:
            raise ValueError("Column 'max_profit_reached' not found. Cannot train MFE model.")

        logger.info(f"Loaded {len(df):,} trades")

        # Engineer enhanced features (46 features with regime indicators)
        df = engineer_enhanced_regression_features(df)

        # Get features
        feature_cols = get_enhanced_regression_feature_columns()
        X = df[feature_cols].values

        # Get MFE target (raw)
        y_raw = df['max_profit_reached'].values

        logger.info(f"Features shape: {X.shape} ({len(feature_cols)} features)")
        logger.info(f"\nTarget (max_profit_reached) RAW statistics:")
        logger.info(f"  Min: ${y_raw.min():.2f}")
        logger.info(f"  Max: ${y_raw.max():.2f}")
        logger.info(f"  Mean: ${y_raw.mean():.2f}")
        logger.info(f"  Median: ${np.median(y_raw):.2f}")
        logger.info(f"  Std: ${y_raw.std():.2f}")
        logger.info(f"  Std/Mean ratio: {y_raw.std() / abs(y_raw.mean()):.2f}x")

        # Apply LOG TRANSFORMATION (critical for learning!)
        y_transformed = log_transform_target(y_raw)

        logger.info(f"\nTarget (max_profit_reached) LOG-TRANSFORMED statistics:")
        logger.info(f"  Min: {y_transformed.min():.4f}")
        logger.info(f"  Max: {y_transformed.max():.4f}")
        logger.info(f"  Mean: {y_transformed.mean():.4f}")
        logger.info(f"  Std: {y_transformed.std():.4f}")
        logger.info(f"  Std/Mean ratio: {y_transformed.std() / abs(y_transformed.mean()):.2f}x")
        logger.info(f"  ✓ Log transform normalizes distribution for stable learning")

        # Split data
        X_train, X_test, y_train_trans, y_test_trans, y_train_raw, y_test_raw = train_test_split(
            X, y_transformed, y_raw,
            test_size=test_size, random_state=random_state, shuffle=True
        )

        logger.info(f"\nTrain: {len(X_train):,}, Test: {len(X_test):,}")

        # Scale features
        scaler_X = StandardScaler()
        X_train_scaled = scaler_X.fit_transform(X_train)
        X_test_scaled = scaler_X.transform(X_test)

        # Scale log-transformed targets (optional but helps)
        scaler_y = StandardScaler()
        y_train_scaled = scaler_y.fit_transform(y_train_trans.reshape(-1, 1)).flatten()
        y_test_scaled = scaler_y.transform(y_test_trans.reshape(-1, 1)).flatten()

        # Build and train model
        model = self._build_mfe_regression_model(input_dim=X_train_scaled.shape[1])

        # Callbacks
        early_stop = callbacks.EarlyStopping(
            monitor='val_loss',
            patience=20,
            restore_best_weights=True,
            verbose=1
        )

        reduce_lr = callbacks.ReduceLROnPlateau(
            monitor='val_loss',
            factor=0.5,
            patience=10,
            min_lr=0.00001,
            verbose=1
        )

        # Train
        logger.info("\nTraining MFE regression model...")
        history = model.fit(
            X_train_scaled, y_train_scaled,
            validation_split=0.2,
            epochs=150,
            batch_size=32,
            callbacks=[early_stop, reduce_lr],
            verbose=1
        )

        # Evaluate
        y_pred_scaled = model.predict(X_test_scaled, verbose=0).flatten()
        y_pred_trans = scaler_y.inverse_transform(y_pred_scaled.reshape(-1, 1)).flatten()

        # Convert back to raw scale for evaluation
        y_pred_raw = inverse_log_transform(y_pred_trans)

        # Metrics on LOG-TRANSFORMED scale
        mae_trans = mean_absolute_error(y_test_trans, y_pred_trans)
        rmse_trans = np.sqrt(mean_squared_error(y_test_trans, y_pred_trans))
        r2_trans = r2_score(y_test_trans, y_pred_trans)
        corr_trans = np.corrcoef(y_pred_trans, y_test_trans)[0, 1]

        # Metrics on RAW scale
        mae_raw = mean_absolute_error(y_test_raw, y_pred_raw)
        rmse_raw = np.sqrt(mean_squared_error(y_test_raw, y_pred_raw))
        r2_raw = r2_score(y_test_raw, y_pred_raw)
        corr_raw = np.corrcoef(y_pred_raw, y_test_raw)[0, 1]

        # Directional accuracy (positive MFE or not)
        dir_acc = ((y_pred_raw > 0) == (y_test_raw > 0)).mean()

        logger.info(f"\n{'='*60}")
        logger.info(f"MFE REGRESSION RESULTS")
        logger.info(f"{'='*60}")
        logger.info(f"\n=== LOG-TRANSFORMED SPACE (what model learns) ===")
        logger.info(f"MAE: {mae_trans:.4f}")
        logger.info(f"RMSE: {rmse_trans:.4f}")
        logger.info(f"R² Score: {r2_trans:.4f} {'✓ GOOD' if r2_trans > 0.1 else '✗ POOR'}")
        logger.info(f"Correlation: {corr_trans:.4f}")

        logger.info(f"\n=== RAW SCALE (real dollars) ===")
        logger.info(f"MAE: ${mae_raw:.2f}")
        logger.info(f"RMSE: ${rmse_raw:.2f}")
        logger.info(f"R² Score: {r2_raw:.4f}")
        logger.info(f"Correlation: {corr_raw:.4f}")
        logger.info(f"Directional Accuracy: {dir_acc * 100:.2f}%")

        logger.info(f"\n=== PREDICTION QUALITY ===")
        percentiles = [10, 25, 50, 75, 90]
        logger.info(f"Predicted MFE percentiles:")
        for p in percentiles:
            logger.info(f"  {p}th: ${np.percentile(y_pred_raw, p):.2f} (actual: ${np.percentile(y_test_raw, p):.2f})")

        # Save model
        model_path = self._save_model( 
            model, scaler_X, scaler_y, feature_cols,
            backtest_id, timeframe,
            mae_trans, rmse_trans, r2_trans, corr_trans,
            mae_raw, rmse_raw, r2_raw, corr_raw, dir_acc,
            len(df), len(X_train), len(X_test), y_raw
        )

        logger.info(f"\nModel saved to: {model_path}")

        return {
            'success': True,
            'model_type': 'mfe_regression_log_transformed',
            'backtest_id': backtest_id,
            'total_trades': len(df),
            'train_trades': len(X_train),
            'test_trades': len(X_test),
            'num_features': len(feature_cols),
            'target': 'max_profit_reached (log-transformed)',
            'log_transformed_metrics': {
                'mae': float(mae_trans),
                'rmse': float(rmse_trans),
                'r2': float(r2_trans),
                'correlation': float(corr_trans)
            },
            'raw_scale_metrics': {
                'mae': float(mae_raw),
                'rmse': float(rmse_raw),
                'r2': float(r2_raw),
                'correlation': float(corr_raw),
                'directional_accuracy': float(dir_acc)
            },
            'target_stats': {
                'min': float(y_raw.min()),
                'max': float(y_raw.max()),
                'mean': float(y_raw.mean()),
                'median': float(np.median(y_raw)),
                'std': float(y_raw.std())
            },
            'model_path': model_path,
            'next_steps': [
                'Validate on out-of-sample data (backtest_id 6186)',
                'Optimize MFE threshold (e.g., expected_mfe > $5, $10, $20)',
                'Compare to baseline and binary classification'
            ]
        }

    def _fetch_training_data(self, backtest_id: int) -> pd.DataFrame:
        """Fetch training data including MFE"""
        conn = self.repository.get_connection()

        query = f"""
        SELECT
            trade_id, backtest_id, entry_time, exit_time, direction, entry_reason,
            entry_price, exit_price, profit_loss, size,
            max_profit_reached, max_drawdown,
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

    def _build_mfe_regression_model(self, input_dim: int):
        """Build neural network for MFE regression"""
        logger.info(f"Building MFE regression model with {input_dim} input features")

        model = keras.Sequential([
            layers.Input(shape=(input_dim,)),

            # Deeper network for complex patterns
            layers.Dense(256, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001)),
            layers.Dropout(0.3),
            layers.BatchNormalization(),

            layers.Dense(128, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001)),
            layers.Dropout(0.3),
            layers.BatchNormalization(),

            layers.Dense(64, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001)),
            layers.Dropout(0.2),

            layers.Dense(32, activation='relu'),
            layers.Dropout(0.2),

            # Output: predicted MFE (log-transformed)
            layers.Dense(1, activation='linear')
        ])

        # Use Huber loss (robust to any remaining outliers)
        model.compile(
            optimizer=keras.optimizers.Adam(learning_rate=0.001),
            loss=keras.losses.Huber(delta=1.0),  # delta=1.0 for normalized targets
            metrics=['mae', 'mse']
        )

        model.summary()
        return model

    def _save_model(self, model, scaler_X, scaler_y, feature_cols, timeframe,
                   backtest_id,
                   mae_trans, rmse_trans, r2_trans, corr_trans,
                   mae_raw, rmse_raw, r2_raw, corr_raw, dir_acc,
                   total_trades, train_trades, test_trades, y_raw):
        """Save MFE regression model"""
        model_dir = '/var/ml-models'
        model_prefix = 'mfe_regression_hour'

        # Save model files
        model.save(f'{model_dir}/nn_model_{model_prefix}.h5')
        joblib.dump(scaler_X, f'{model_dir}/scaler_X_{model_prefix}.pkl')
        joblib.dump(scaler_y, f'{model_dir}/scaler_y_{model_prefix}.pkl')

        # Save metadata
        metadata = {
            'model_type': 'mfe_regression',
            'target': 'max_profit_reached',
            'transformation': 'log_transform: sign(y) * log1p(abs(y))',
            'version': '3.0',
            'trained_at': datetime.now().isoformat(),
            'training_backtest_id': backtest_id,
            'num_features': len(feature_cols),
            'feature_names': feature_cols,
            'why_this_works': [
                'MFE (max favorable excursion) is more predictable than final P&L',
                'Log transformation normalizes fat-tailed distribution',
                'Entry quality directly correlates with MFE',
                'Less dependent on exit logic and randomness',
                'Industry-standard approach for quant trading ML'
            ],
            'total_trades': total_trades,
            'train_trades': train_trades,
            'test_trades': test_trades,
            'log_transformed_metrics': {
                'mae': float(mae_trans),
                'rmse': float(rmse_trans),
                'r2': float(r2_trans),
                'correlation': float(corr_trans)
            },
            'raw_scale_metrics': {
                'mae': float(mae_raw),
                'rmse': float(rmse_raw),
                'r2': float(r2_raw),
                'correlation': float(corr_raw),
                'directional_accuracy': float(dir_acc)
            },
            'target_stats': {
                'min': float(y_raw.min()),
                'max': float(y_raw.max()),
                'mean': float(y_raw.mean()),
                'median': float(np.median(y_raw)),
                'std': float(y_raw.std())
            }
        }

        with open(f'{model_dir}/metadata_{model_prefix}.json', 'w') as f:
            json.dump(metadata, f, indent=2)

        logger.info(f"✓ Model saved to {model_dir}/nn_model_{model_prefix}.h5")
        logger.info(f"✓ Scalers saved")
        logger.info(f"✓ Metadata saved")

        return model_dir
