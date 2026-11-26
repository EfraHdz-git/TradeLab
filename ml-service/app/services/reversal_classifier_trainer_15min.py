"""
Reversal Prediction Model Trainer (15-MINUTE)
Predicts probability that a profitable trade will REVERSE in the next 3 candles

GOAL: Exit early before giveback begins

DATA SOURCE: backtest_trade_snapshots (only profitable snapshots)
LABEL: is_reversing_next_3 (1 = reversal coming, 0 = profit continues)
USAGE: Predict reversal probability on each 15m candle while in profit
"""
import logging
import numpy as np
import pandas as pd
import pyodbc
import joblib
from typing import Dict, Any
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler
from sklearn.utils.class_weight import compute_class_weight
from sklearn.metrics import (
    accuracy_score, precision_score, recall_score, f1_score,
    roc_auc_score, confusion_matrix, classification_report
)
from tensorflow import keras
from tensorflow.keras import layers, callbacks

logger = logging.getLogger(__name__)


class ReversalClassifierTrainer15Min:
    """Train reversal prediction model using snapshot data (15-minute timeframe)"""

    def __init__(self, connection_string: str, model_dir: str = '/var/ml-models'):
        self.connection_string = connection_string
        self.model_dir = model_dir
        self.model = None
        self.scaler_X = None
        self.feature_columns = None

    def _get_snapshots_from_db_batched(self, backtest_id: int, batch_size: int = 5000):
        """Fetch profitable snapshots in batches"""
        query = """
        SELECT
            snapshot_id,
            trade_id,
            direction,
            snapshot_time,
            time_in_trade_hours,
            snapshot_profit_loss,
            snapshot_profit_loss_percent,
            snapshot_max_drawdown,
            snapshot_price,
            entry_price,
            snapshot_rsi,
            snapshot_ema9,
            snapshot_ema21,
            snapshot_ema50,
            snapshot_atr,
            snapshot_adx,
            snapshot_macd,
            snapshot_macd_signal,
            snapshot_macd_histogram,
            snapshot_bb_upper,
            snapshot_bb_middle,
            snapshot_bb_lower,
            snapshot_bb_width,
            snapshot_volume,
            snapshot_volume_sma,
            snapshot_volume_ratio,
            is_reversing_next_3,
            is_reversing_next_5,
            profit_change_next_3_candles,
            profit_change_next_5_candles
        FROM backtest_trade_snapshots
        WHERE backtest_id = ?
          AND snapshot_profit_loss > 0  -- Only profitable snapshots
          AND is_reversing_next_3 IS NOT NULL  -- Has label
        ORDER BY snapshot_id
        """

        conn = pyodbc.connect(self.connection_string)
        cursor = conn.cursor()
        cursor.execute(query, backtest_id)

        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break

            columns = [desc[0] for desc in cursor.description]
            df_batch = pd.DataFrame.from_records(rows, columns=columns)

            # Convert Decimal to float
            for col in df_batch.columns:
                if df_batch[col].dtype == 'object':
                    first_val = df_batch[col].dropna().iloc[0] if len(df_batch[col].dropna()) > 0 else None
                    if first_val is not None and hasattr(first_val, '__class__') and first_val.__class__.__name__ == 'Decimal':
                        df_batch[col] = df_batch[col].astype(float)

            yield df_batch

        cursor.close()
        conn.close()

    def _engineer_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """Engineer features from snapshot data"""
        df = df.copy()

        # Price relationships to EMAs
        df['price_to_ema9'] = (df['snapshot_price'] - df['snapshot_ema9']) / df['snapshot_ema9']
        df['price_to_ema21'] = (df['snapshot_price'] - df['snapshot_ema21']) / df['snapshot_ema21']
        df['price_to_ema50'] = (df['snapshot_price'] - df['snapshot_ema50']) / df['snapshot_ema50']

        # EMA relationships
        df['ema9_to_ema21'] = (df['snapshot_ema9'] - df['snapshot_ema21']) / df['snapshot_ema21']
        df['ema9_to_ema50'] = (df['snapshot_ema9'] - df['snapshot_ema50']) / df['snapshot_ema50']
        df['ema21_to_ema50'] = (df['snapshot_ema21'] - df['snapshot_ema50']) / df['snapshot_ema50']

        # EMA alignment
        df['emas_bullish'] = ((df['snapshot_ema9'] > df['snapshot_ema21']) &
                              (df['snapshot_ema21'] > df['snapshot_ema50'])).astype(int)
        df['emas_bearish'] = ((df['snapshot_ema9'] < df['snapshot_ema21']) &
                              (df['snapshot_ema21'] < df['snapshot_ema50'])).astype(int)

        # RSI features
        df['rsi_oversold'] = (df['snapshot_rsi'] < 30).astype(int)
        df['rsi_overbought'] = (df['snapshot_rsi'] > 70).astype(int)
        df['rsi_normalized'] = df['snapshot_rsi'] / 100.0
        df['rsi_midpoint_dist'] = abs(df['snapshot_rsi'] - 50) / 50.0

        # Volatility
        df['atr_pct'] = df['snapshot_atr'] / df['snapshot_price']
        df['bb_width_pct'] = df['snapshot_bb_width'] / df['snapshot_bb_middle']
        df['price_to_bb_upper'] = (df['snapshot_price'] - df['snapshot_bb_upper']) / df['snapshot_bb_upper']
        df['price_to_bb_lower'] = (df['snapshot_price'] - df['snapshot_bb_lower']) / df['snapshot_bb_lower']

        # BB position (where price is within the bands)
        df['bb_position'] = ((df['snapshot_price'] - df['snapshot_bb_lower']) /
                             (df['snapshot_bb_upper'] - df['snapshot_bb_lower']))

        # MACD
        df['macd_signal_diff'] = df['snapshot_macd'] - df['snapshot_macd_signal']
        df['macd_histogram_normalized'] = df['snapshot_macd_histogram'] / df['snapshot_price']

        # ADX
        df['adx_normalized'] = df['snapshot_adx'] / 100.0
        df['adx_strong_trend'] = (df['snapshot_adx'] > 25).astype(int)

        # Volume
        df['volume_normalized'] = df['snapshot_volume_ratio']

        # Profit state features
        df['profit_pct_normalized'] = df['snapshot_profit_loss_percent'] / 100.0
        df['drawdown_from_profit'] = df['snapshot_max_drawdown'] / (df['snapshot_profit_loss'] + 0.0001)

        # Time in trade (normalized to hours)
        df['time_in_trade_normalized'] = df['time_in_trade_hours'] / 24.0  # normalize to days

        # Direction encoding
        df['direction_encoded'] = df['direction'].map({'BUY': 1, 'SELL': -1}).fillna(0)

        # Distance from entry
        df['distance_from_entry_pct'] = (df['snapshot_price'] - df['entry_price']) / df['entry_price']

        return df

    def train(
        self,
        backtest_id: int,
        test_size: float = 0.2,
        val_size: float = 0.1,
        batch_size: int = 5000,
        epochs: int = 100,
        early_stopping_patience: int = 15
    ) -> Dict[str, Any]:
        """
        Train reversal prediction model on snapshot data

        Args:
            backtest_id: Training data backtest ID (2018-2023)
            test_size: Test set proportion
            val_size: Validation set proportion
            batch_size: Batch size for data loading
            epochs: Max training epochs
            early_stopping_patience: Patience for early stopping
        """
        logger.info("="*60)
        logger.info("REVERSAL CLASSIFIER TRAINING (15-MINUTE)")
        logger.info(f"Backtest ID: {backtest_id}")
        logger.info("="*60)

        # ========================================
        # STEP 1: Load profitable snapshots
        # ========================================
        logger.info("Loading profitable snapshots from database...")

        df_list = []
        total_snapshots = 0

        for df_batch in self._get_snapshots_from_db_batched(backtest_id, batch_size):
            df_list.append(df_batch)
            total_snapshots += len(df_batch)
            logger.info(f"Loaded {total_snapshots} profitable snapshots...")

        df = pd.concat(df_list, ignore_index=True)
        logger.info(f"Total profitable snapshots loaded: {len(df)}")

        # ========================================
        # STEP 2: Engineer features
        # ========================================
        logger.info("Engineering features...")
        df = self._engineer_features(df)

        # ========================================
        # STEP 3: Define feature columns
        # ========================================
        self.feature_columns = [
            # Price-EMA relationships
            'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
            'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',
            'emas_bullish', 'emas_bearish',

            # RSI
            'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',

            # Volatility
            'atr_pct', 'bb_width_pct', 'price_to_bb_upper', 'price_to_bb_lower', 'bb_position',

            # MACD
            'macd_signal_diff', 'macd_histogram_normalized',

            # ADX
            'adx_normalized', 'adx_strong_trend',

            # Volume
            'volume_normalized',

            # Profit state
            'profit_pct_normalized', 'drawdown_from_profit',

            # Time
            'time_in_trade_normalized',

            # Distance from entry
            'distance_from_entry_pct',

            # Direction
            'direction_encoded'
        ]

        logger.info(f"Total features: {len(self.feature_columns)}")

        # ========================================
        # STEP 4: Prepare X and y
        # ========================================
        X = df[self.feature_columns].copy()
        X = X.fillna(0)

        y = df['is_reversing_next_3'].astype(int)

        logger.info(f"Feature matrix shape: {X.shape}")
        logger.info(f"Label distribution:")
        logger.info(f"  No reversal (0): {(y == 0).sum()} ({(y == 0).sum() / len(y) * 100:.2f}%)")
        logger.info(f"  Reversal (1): {(y == 1).sum()} ({(y == 1).sum() / len(y) * 100:.2f}%)")

        # ========================================
        # STEP 5: Train/Val/Test split
        # ========================================
        X_temp, X_test, y_temp, y_test = train_test_split(
            X, y, test_size=test_size, random_state=42, stratify=y
        )

        val_size_adjusted = val_size / (1 - test_size)
        X_train, X_val, y_train, y_val = train_test_split(
            X_temp, y_temp, test_size=val_size_adjusted, random_state=42, stratify=y_temp
        )

        logger.info(f"Train set: {len(X_train)} samples")
        logger.info(f"Val set: {len(X_val)} samples")
        logger.info(f"Test set: {len(X_test)} samples")

        # ========================================
        # STEP 6: Scale features
        # ========================================
        logger.info("Scaling features...")
        self.scaler_X = StandardScaler()
        X_train_scaled = self.scaler_X.fit_transform(X_train)
        X_val_scaled = self.scaler_X.transform(X_val)
        X_test_scaled = self.scaler_X.transform(X_test)

        # ========================================
        # STEP 7: Compute class weights
        # ========================================
        class_weights_array = compute_class_weight(
            'balanced',
            classes=np.array([0, 1]),
            y=y_train
        )
        class_weight = {0: class_weights_array[0], 1: class_weights_array[1]}
        logger.info(f"Class weights: {class_weight}")

        # ========================================
        # STEP 8: Build neural network
        # ========================================
        logger.info("Building neural network...")

        input_dim = X_train_scaled.shape[1]

        self.model = keras.Sequential([
            layers.Input(shape=(input_dim,)),
            layers.Dense(128, activation='relu'),
            layers.Dropout(0.4),
            layers.Dense(64, activation='relu'),
            layers.Dropout(0.3),
            layers.Dense(32, activation='relu'),
            layers.Dense(1, activation='sigmoid')
        ])

        self.model.compile(
            optimizer=keras.optimizers.Adam(learning_rate=0.001),
            loss='binary_crossentropy',
            metrics=['accuracy', keras.metrics.Precision(), keras.metrics.Recall(), keras.metrics.AUC()]
        )

        logger.info("Model architecture:")
        self.model.summary(print_fn=logger.info)

        # ========================================
        # STEP 9: Train model
        # ========================================
        logger.info("Training model...")

        early_stop = callbacks.EarlyStopping(
            monitor='val_auc',
            patience=early_stopping_patience,
            restore_best_weights=True,
            mode='max',
            verbose=1
        )

        history = self.model.fit(
            X_train_scaled, y_train,
            validation_data=(X_val_scaled, y_val),
            epochs=epochs,
            batch_size=256,
            class_weight=class_weight,
            callbacks=[early_stop],
            verbose=1
        )

        # ========================================
        # STEP 10: Evaluate on test set
        # ========================================
        logger.info("Evaluating on test set...")

        y_pred_proba = self.model.predict(X_test_scaled).flatten()
        y_pred = (y_pred_proba >= 0.55).astype(int)  # Default threshold

        accuracy = accuracy_score(y_test, y_pred)
        precision = precision_score(y_test, y_pred, zero_division=0)
        recall = recall_score(y_test, y_pred, zero_division=0)
        f1 = f1_score(y_test, y_pred, zero_division=0)
        auc = roc_auc_score(y_test, y_pred_proba)
        cm = confusion_matrix(y_test, y_pred)

        logger.info("")
        logger.info("="*60)
        logger.info("TEST SET RESULTS")
        logger.info("="*60)
        logger.info(f"Accuracy: {accuracy:.4f}")
        logger.info(f"Precision: {precision:.4f}")
        logger.info(f"Recall: {recall:.4f}")
        logger.info(f"F1-Score: {f1:.4f}")
        logger.info(f"ROC-AUC: {auc:.4f}")
        logger.info("")
        logger.info("Confusion Matrix:")
        logger.info(f"  TN={cm[0,0]}, FP={cm[0,1]}")
        logger.info(f"  FN={cm[1,0]}, TP={cm[1,1]}")
        logger.info("="*60)

        # ========================================
        # STEP 11: Save model and scaler
        # ========================================
        model_suffix = 'reversal_classifier_minute_15'
        model_path = f'{self.model_dir}/nn_model_{model_suffix}.h5'
        scaler_path = f'{self.model_dir}/scaler_X_{model_suffix}.pkl'

        logger.info(f"Saving model to {model_path}")
        self.model.save(model_path)

        logger.info(f"Saving scaler to {scaler_path}")
        joblib.dump(self.scaler_X, scaler_path)

        logger.info("Training completed successfully!")

        return {
            'success': True,
            'model_path': model_path,
            'scaler_path': scaler_path,
            'num_features': len(self.feature_columns),
            'feature_columns': self.feature_columns,
            'training_samples': len(X_train),
            'validation_samples': len(X_val),
            'test_samples': len(X_test),
            'class_weights': class_weight,
            'test_metrics': {
                'accuracy': float(accuracy),
                'precision': float(precision),
                'recall': float(recall),
                'f1_score': float(f1),
                'roc_auc': float(auc)
            },
            'confusion_matrix': {
                'tn': int(cm[0,0]),
                'fp': int(cm[0,1]),
                'fn': int(cm[1,0]),
                'tp': int(cm[1,1])
            },
            'label_distribution': {
                'no_reversal': int((y == 0).sum()),
                'reversal': int((y == 1).sum())
            }
        }
