"""
Enhanced multi-output regression training service
Predicts both profit_loss AND max_profit_reached
Includes regime features and quantile winsorization
"""
import logging
import numpy as np
import pandas as pd
import joblib
import json
from typing import Dict, Any, Tuple
from datetime import datetime
from scipy.stats.mstats import winsorize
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


class EnhancedRegressionTrainingService:
    """Service for training enhanced multi-output profit regression models"""

    def __init__(self, connection_string: str):
        self.repository = TradeRepository(connection_string)

    def train_enhanced_regression_model(
        self,
        backtest_id: int,
        test_size: float = 0.2,
        random_state: int = 42,
        winsorize_limits: Tuple[float, float] = (0.01, 0.01)
    ) -> Dict[str, Any]:
        """
        Train enhanced multi-output regression model

        Args:
            backtest_id: Backtest ID for training (e.g., 6180)
            test_size: Test set proportion
            random_state: Random seed
            winsorize_limits: Quantile limits for winsorization (e.g., 1st and 99th percentile)

        Returns:
            Dictionary with training results
        """
        logger.info(f"Starting ENHANCED regression training for backtest_id: {backtest_id}")
        logger.info(f"Winsorization limits: {winsorize_limits}")

        # Fetch training data
        df = self._fetch_training_data(backtest_id)

        if len(df) == 0:
            raise ValueError(f"No training data found for backtest_id: {backtest_id}")

        logger.info(f"Loaded {len(df):,} trades")

        # Check for required columns
        if 'max_profit_reached' not in df.columns:
            raise ValueError("Column 'max_profit_reached' not found in data. Cannot train multi-output model.")

        # Engineer features (now with 46 features including regime indicators)
        df = engineer_enhanced_regression_features(df)

        # Get features
        feature_cols = get_enhanced_regression_feature_columns()
        X = df[feature_cols].values

        # Get BOTH targets (multi-output)
        y1_raw = df['profit_loss'].values
        y2_raw = df['max_profit_reached'].values

        logger.info(f"Features shape: {X.shape} ({len(feature_cols)} features)")
        logger.info(f"Target 1 (profit_loss) - min: ${y1_raw.min():.2f}, max: ${y1_raw.max():.2f}, mean: ${y1_raw.mean():.2f}")
        logger.info(f"Target 2 (max_profit_reached) - min: ${y2_raw.min():.2f}, max: ${y2_raw.max():.2f}, mean: ${y2_raw.mean():.2f}")

        # Apply quantile winsorization to handle outliers
        logger.info(f"Applying winsorization with limits: {winsorize_limits}")
        y1_winsorized = winsorize(y1_raw, limits=winsorize_limits)
        y2_winsorized = winsorize(y2_raw, limits=winsorize_limits)

        logger.info(f"After winsorization:")
        logger.info(f"  profit_loss - min: ${y1_winsorized.min():.2f}, max: ${y1_winsorized.max():.2f}")
        logger.info(f"  max_profit_reached - min: ${y2_winsorized.min():.2f}, max: ${y2_winsorized.max():.2f}")

        # Combine targets for multi-output
        y = np.column_stack([y1_winsorized, y2_winsorized])

        # Split data
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state, shuffle=True
        )

        logger.info(f"Train: {len(X_train):,}, Test: {len(X_test):,}")

        # Scale features
        scaler_X = StandardScaler()
        X_train_scaled = scaler_X.fit_transform(X_train)
        X_test_scaled = scaler_X.transform(X_test)

        # Scale targets (separate scaler for each output)
        scaler_y1 = StandardScaler()
        scaler_y2 = StandardScaler()

        y_train_scaled = np.column_stack([
            scaler_y1.fit_transform(y_train[:, 0].reshape(-1, 1)).flatten(),
            scaler_y2.fit_transform(y_train[:, 1].reshape(-1, 1)).flatten()
        ])

        y_test_scaled = np.column_stack([
            scaler_y1.transform(y_test[:, 0].reshape(-1, 1)).flatten(),
            scaler_y2.transform(y_test[:, 1].reshape(-1, 1)).flatten()
        ])

        # Build and train multi-output model
        model = self._build_multioutput_regression_model(input_dim=X_train_scaled.shape[1])

        # Callbacks
        early_stop = callbacks.EarlyStopping(
            monitor='val_loss',
            patience=20,  # Increased patience for multi-output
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
        logger.info("Training multi-output model...")
        history = model.fit(
            X_train_scaled,
            {'profit_loss': y_train_scaled[:, 0], 'max_profit': y_train_scaled[:, 1]},
            validation_split=0.2,
            epochs=150,
            batch_size=32,
            callbacks=[early_stop, reduce_lr],
            verbose=1
        )

        # Evaluate
        predictions = model.predict(X_test_scaled, verbose=0)
        y_pred_scaled_1 = predictions[0].flatten()
        y_pred_scaled_2 = predictions[1].flatten()

        # Inverse transform predictions
        y_pred_1 = scaler_y1.inverse_transform(y_pred_scaled_1.reshape(-1, 1)).flatten()
        y_pred_2 = scaler_y2.inverse_transform(y_pred_scaled_2.reshape(-1, 1)).flatten()

        # Metrics for profit_loss (output 1)
        mae_1 = mean_absolute_error(y_test[:, 0], y_pred_1)
        rmse_1 = np.sqrt(mean_squared_error(y_test[:, 0], y_pred_1))
        r2_1 = r2_score(y_test[:, 0], y_pred_1)
        corr_1 = np.corrcoef(y_pred_1, y_test[:, 0])[0, 1]
        dir_acc_1 = ((y_pred_1 > 0) == (y_test[:, 0] > 0)).mean()

        # Metrics for max_profit_reached (output 2)
        mae_2 = mean_absolute_error(y_test[:, 1], y_pred_2)
        rmse_2 = np.sqrt(mean_squared_error(y_test[:, 1], y_pred_2))
        r2_2 = r2_score(y_test[:, 1], y_pred_2)
        corr_2 = np.corrcoef(y_pred_2, y_test[:, 1])[0, 1]

        logger.info(f"\n=== OUTPUT 1: profit_loss ===")
        logger.info(f"Test MAE: ${mae_1:.2f}")
        logger.info(f"Test RMSE: ${rmse_1:.2f}")
        logger.info(f"R² Score: {r2_1:.4f}")
        logger.info(f"Correlation: {corr_1:.4f}")
        logger.info(f"Directional Accuracy: {dir_acc_1 * 100:.2f}%")

        logger.info(f"\n=== OUTPUT 2: max_profit_reached ===")
        logger.info(f"Test MAE: ${mae_2:.2f}")
        logger.info(f"Test RMSE: ${rmse_2:.2f}")
        logger.info(f"R² Score: {r2_2:.4f}")
        logger.info(f"Correlation: {corr_2:.4f}")

        # Save model
        model_path = self._save_model(
            model, scaler_X, scaler_y1, scaler_y2, feature_cols,
            backtest_id, winsorize_limits,
            mae_1, rmse_1, r2_1, corr_1, dir_acc_1,
            mae_2, rmse_2, r2_2, corr_2,
            len(df), len(X_train), len(X_test), y1_raw, y2_raw
        )

        logger.info(f"Model saved to: {model_path}")

        return {
            'success': True,
            'model_type': 'multi_output_regression',
            'backtest_id': backtest_id,
            'total_trades': len(df),
            'train_trades': len(X_train),
            'test_trades': len(X_test),
            'num_features': len(feature_cols),
            'winsorize_limits': winsorize_limits,
            'output1_profit_loss': {
                'mae': float(mae_1),
                'rmse': float(rmse_1),
                'r2': float(r2_1),
                'correlation': float(corr_1),
                'directional_accuracy': float(dir_acc_1)
            },
            'output2_max_profit': {
                'mae': float(mae_2),
                'rmse': float(rmse_2),
                'r2': float(r2_2),
                'correlation': float(corr_2)
            },
            'target_stats': {
                'profit_loss': {
                    'min': float(y1_raw.min()),
                    'max': float(y1_raw.max()),
                    'mean': float(y1_raw.mean()),
                    'std': float(y1_raw.std())
                },
                'max_profit_reached': {
                    'min': float(y2_raw.min()),
                    'max': float(y2_raw.max()),
                    'mean': float(y2_raw.mean()),
                    'std': float(y2_raw.std())
                }
            },
            'model_path': model_path
        }

    def _fetch_training_data(self, backtest_id: int) -> pd.DataFrame:
        """Fetch training data from database"""
        conn = self.repository.get_connection()

        query = f"""
        SELECT
            trade_id, backtest_id, entry_time, exit_time, direction, entry_reason,
            entry_price, exit_price, profit_loss, size,
            max_profit_reached, max_drawdown, drawdown_from_peak,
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

    def _build_multioutput_regression_model(self, input_dim: int):
        """Build multi-output neural network"""
        logger.info(f"Building MULTI-OUTPUT regression model with {input_dim} input features")

        # Input layer
        inputs = layers.Input(shape=(input_dim,), name='input')

        # Shared layers (feature extraction)
        x = layers.Dense(256, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001))(inputs)
        x = layers.Dropout(0.3)(x)
        x = layers.BatchNormalization()(x)

        x = layers.Dense(128, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001))(x)
        x = layers.Dropout(0.3)(x)
        x = layers.BatchNormalization()(x)

        x = layers.Dense(64, activation='relu',
                        kernel_regularizer=keras.regularizers.l2(0.001))(x)
        x = layers.Dropout(0.2)(x)

        # Task-specific branches
        # Branch 1: profit_loss prediction
        pl_branch = layers.Dense(32, activation='relu', name='pl_dense')(x)
        pl_branch = layers.Dropout(0.2)(pl_branch)
        profit_loss_output = layers.Dense(1, activation='linear', name='profit_loss')(pl_branch)

        # Branch 2: max_profit_reached prediction
        mp_branch = layers.Dense(32, activation='relu', name='mp_dense')(x)
        mp_branch = layers.Dropout(0.2)(mp_branch)
        max_profit_output = layers.Dense(1, activation='linear', name='max_profit')(mp_branch)

        # Build model
        model = keras.Model(
            inputs=inputs,
            outputs=[profit_loss_output, max_profit_output]
        )

        # Compile with separate losses for each output
        model.compile(
            optimizer=keras.optimizers.Adam(learning_rate=0.001),
            loss={
                'profit_loss': keras.losses.Huber(delta=100.0),
                'max_profit': keras.losses.Huber(delta=100.0)
            },
            loss_weights={
                'profit_loss': 1.0,  # Primary target
                'max_profit': 0.5     # Secondary target (helps capture big winners)
            },
            metrics={
                'profit_loss': ['mae', 'mse'],
                'max_profit': ['mae', 'mse']
            }
        )

        model.summary()
        return model

    def _save_model(self, model, scaler_X, scaler_y1, scaler_y2, feature_cols,
                   backtest_id, winsorize_limits,
                   mae_1, rmse_1, r2_1, corr_1, dir_acc_1,
                   mae_2, rmse_2, r2_2, corr_2,
                   total_trades, train_trades, test_trades, y1_raw, y2_raw):
        """Save enhanced multi-output model"""
        model_dir = '/var/ml-models'
        model_prefix = 'enhanced_regression_hour'

        # Save model
        model.save(f'{model_dir}/nn_model_{model_prefix}.h5')
        joblib.dump(scaler_X, f'{model_dir}/scaler_X_{model_prefix}.pkl')
        joblib.dump(scaler_y1, f'{model_dir}/scaler_y1_{model_prefix}.pkl')
        joblib.dump(scaler_y2, f'{model_dir}/scaler_y2_{model_prefix}.pkl')

        # Save metadata
        metadata = {
            'model_type': 'enhanced_multi_output_regression',
            'version': '2.0',
            'trained_at': datetime.now().isoformat(),
            'training_backtest_id': backtest_id,
            'num_features': len(feature_cols),
            'feature_names': feature_cols,
            'enhancements': [
                'Multi-output regression (profit_loss + max_profit_reached)',
                'Regime classification features (volatility, trend, explosive)',
                'Big winner signature features (EMA separation, RSI momentum, MACD alignment)',
                'Quantile winsorization for outlier handling',
                'Task-specific neural network branches'
            ],
            'winsorize_limits': winsorize_limits,
            'total_trades': total_trades,
            'train_trades': train_trades,
            'test_trades': test_trades,
            'output1_profit_loss': {
                'mae': float(mae_1),
                'rmse': float(rmse_1),
                'r2': float(r2_1),
                'correlation': float(corr_1),
                'directional_accuracy': float(dir_acc_1)
            },
            'output2_max_profit': {
                'mae': float(mae_2),
                'rmse': float(rmse_2),
                'r2': float(r2_2),
                'correlation': float(corr_2)
            },
            'target_stats': {
                'profit_loss': {
                    'min': float(y1_raw.min()),
                    'max': float(y1_raw.max()),
                    'mean': float(y1_raw.mean()),
                    'std': float(y1_raw.std())
                },
                'max_profit_reached': {
                    'min': float(y2_raw.min()),
                    'max': float(y2_raw.max()),
                    'mean': float(y2_raw.mean()),
                    'std': float(y2_raw.std())
                }
            }
        }

        with open(f'{model_dir}/metadata_{model_prefix}.json', 'w') as f:
            json.dump(metadata, f, indent=2)

        return model_dir
