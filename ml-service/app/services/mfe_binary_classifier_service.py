import pyodbc
import pandas as pd
import numpy as np
from typing import Dict, Any
import logging
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler
from tensorflow import keras
from datetime import datetime
import joblib
import os

logger = logging.getLogger(__name__)

class MFEBinaryClassifierService:
    def __init__(self, connection_string: str):
        self.connection_string = connection_string
        self.model_dir = '/var/ml-models'

    def _get_features_from_db(self, backtest_id: int) -> pd.DataFrame:
        """Fetch entry features and MFE from backtest_trades table"""
        query = """
        SELECT
            -- Direction
            direction,

            -- Entry EMAs
            entry_ema9, entry_ema21, entry_ema50,
            entry_price,

            -- Entry indicators
            entry_rsi, entry_atr,
            entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
            entry_macd, entry_macd_signal, entry_macd_histogram,
            entry_adx,
            entry_volume, entry_volume_sma, entry_volume_ratio,

            -- Target
            max_profit_reached
        FROM backtest_trades
        WHERE backtest_id = ?
        """

        conn = pyodbc.connect(self.connection_string)
        df = pd.read_sql(query, conn, params=[backtest_id])
        conn.close()

        logger.info(f"Loaded {len(df)} trades from backtest {backtest_id}")
        return df

    def _engineer_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """Create derived features from raw entry data"""
        df = df.copy()

        # EMA relationships
        df['price_to_ema9'] = (df['entry_price'] - df['entry_ema9']) / df['entry_ema9']
        df['price_to_ema21'] = (df['entry_price'] - df['entry_ema21']) / df['entry_ema21']
        df['price_to_ema50'] = (df['entry_price'] - df['entry_ema50']) / df['entry_ema50']
        df['ema9_to_ema21'] = (df['entry_ema9'] - df['entry_ema21']) / df['entry_ema21']
        df['ema9_to_ema50'] = (df['entry_ema9'] - df['entry_ema50']) / df['entry_ema50']
        df['ema21_to_ema50'] = (df['entry_ema21'] - df['entry_ema50']) / df['entry_ema50']

        # EMA alignment
        df['emas_bullish'] = ((df['entry_ema9'] > df['entry_ema21']) &
                               (df['entry_ema21'] > df['entry_ema50'])).astype(int)
        df['emas_bearish'] = ((df['entry_ema9'] < df['entry_ema21']) &
                               (df['entry_ema21'] < df['entry_ema50'])).astype(int)

        # RSI features
        df['rsi_oversold'] = (df['entry_rsi'] < 30).astype(int)
        df['rsi_overbought'] = (df['entry_rsi'] > 70).astype(int)
        df['rsi_normalized'] = df['entry_rsi'] / 100.0
        df['rsi_midpoint_dist'] = abs(df['entry_rsi'] - 50) / 50.0

        # ATR percentage
        df['atr_pct'] = df['entry_atr'] / df['entry_price']

        # Bollinger Bands
        df['bb_width_pct'] = df['entry_bb_width'] / df['entry_bb_middle']
        df['price_to_bb_upper'] = (df['entry_price'] - df['entry_bb_upper']) / df['entry_bb_upper']
        df['price_to_bb_lower'] = (df['entry_price'] - df['entry_bb_lower']) / df['entry_bb_lower']

        # MACD
        df['macd_signal_diff'] = df['entry_macd'] - df['entry_macd_signal']
        df['macd_histogram_normalized'] = df['entry_macd_histogram'] / (abs(df['entry_macd']) + 1e-6)

        # ADX
        df['adx_normalized'] = df['entry_adx'] / 100.0
        df['adx_strong_trend'] = (df['entry_adx'] > 25).astype(int)

        # Volume
        df['volume_normalized'] = df['entry_volume_ratio']

        # Direction encoding
        df['direction_encoded'] = df['direction'].map({'BUY': 1, 'SELL': -1}).fillna(0)

        return df

    def _create_binary_labels(self, df: pd.DataFrame, threshold_dollars: float = 50.0) -> pd.Series:
        """
        Convert max_profit_reached to binary classification:
        1 if MFE >= threshold_dollars
        0 otherwise
        """
        labels = (df['max_profit_reached'] >= threshold_dollars).astype(int)

        positive_count = labels.sum()
        total_count = len(labels)
        positive_pct = (positive_count / total_count * 100) if total_count > 0 else 0

        logger.info(f"Binary labels created with threshold ${threshold_dollars}")
        logger.info(f"Positive class (MFE >= ${threshold_dollars}): {positive_count} ({positive_pct:.1f}%)")
        logger.info(f"Negative class (MFE < ${threshold_dollars}): {total_count - positive_count} ({100-positive_pct:.1f}%)")

        return labels

    def train_mfe_binary_classifier(
        self,
        backtest_id: int,
        mfe_threshold_dollars: float = 50.0,
        test_size: float = 0.2,
        random_state: int = 42
    ) -> Dict[str, Any]:
        """Train binary classifier for MFE prediction using entry features"""

        logger.info("="*60)
        logger.info("TRAINING MFE BINARY CLASSIFIER (15-MIN)")
        logger.info(f"Backtest ID: {backtest_id}")
        logger.info(f"MFE Threshold: ${mfe_threshold_dollars}")
        logger.info("="*60)

        # Load data
        df = self._get_features_from_db(backtest_id)

        # Engineer features
        df = self._engineer_features(df)

        # Create binary labels
        y = self._create_binary_labels(df, mfe_threshold_dollars)

        # Feature columns (20 engineered features)
        feature_cols = [
            'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
            'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',
            'emas_bullish', 'emas_bearish',
            'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',
            'atr_pct', 'bb_width_pct', 'price_to_bb_upper', 'price_to_bb_lower',
            'macd_signal_diff', 'macd_histogram_normalized',
            'adx_normalized', 'adx_strong_trend', 'volume_normalized',
            'direction_encoded'
        ]

        X = df[feature_cols].copy()
        X = X.fillna(0)

        logger.info(f"Features shape: {X.shape}")
        logger.info(f"Labels shape: {y.shape}")

        # Train/test split (stratified to maintain class balance)
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state, stratify=y
        )

        # Scale features
        scaler_X = StandardScaler()
        X_train_scaled = scaler_X.fit_transform(X_train)
        X_test_scaled = scaler_X.transform(X_test)

        # Build binary classification model
        model = keras.Sequential([
            keras.layers.Dense(128, activation='relu', input_shape=(X_train_scaled.shape[1],)),
            keras.layers.Dropout(0.3),
            keras.layers.Dense(64, activation='relu'),
            keras.layers.Dropout(0.2),
            keras.layers.Dense(32, activation='relu'),
            keras.layers.Dense(1, activation='sigmoid')
        ])

        model.compile(
            optimizer=keras.optimizers.Adam(learning_rate=0.001),
            loss='binary_crossentropy',
            metrics=['accuracy', keras.metrics.AUC(name='auc'),
                    keras.metrics.Precision(), keras.metrics.Recall()]
        )

        logger.info(f"Model parameters: {model.count_params():,}")

        # Callbacks
        early_stopping = keras.callbacks.EarlyStopping(
            monitor='val_loss', patience=20, restore_best_weights=True, verbose=1
        )

        reduce_lr = keras.callbacks.ReduceLROnPlateau(
            monitor='val_loss', factor=0.5, patience=10, min_lr=1e-7, verbose=1
        )

        # Train
        logger.info("Starting training...")
        history = model.fit(
            X_train_scaled, y_train,
            validation_split=0.2,
            batch_size=32,
            epochs=150,
            callbacks=[early_stopping, reduce_lr],
            verbose=2
        )

        # Predictions
        y_pred_proba = model.predict(X_test_scaled).flatten()
        y_pred = (y_pred_proba >= 0.5).astype(int)

        # Metrics
        from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, roc_auc_score, confusion_matrix

        accuracy = accuracy_score(y_test, y_pred)
        precision = precision_score(y_test, y_pred, zero_division=0)
        recall = recall_score(y_test, y_pred, zero_division=0)
        f1 = f1_score(y_test, y_pred, zero_division=0)
        auc = roc_auc_score(y_test, y_pred_proba)
        cm = confusion_matrix(y_test, y_pred)

        logger.info("")
        logger.info("="*60)
        logger.info("MFE BINARY CLASSIFIER RESULTS")
        logger.info("="*60)
        logger.info("")
        logger.info(f"=== CLASSIFICATION METRICS (threshold=0.5) ===")
        logger.info(f"Accuracy: {accuracy:.4f}")
        logger.info(f"Precision: {precision:.4f}")
        logger.info(f"Recall: {recall:.4f}")
        logger.info(f"F1-Score: {f1:.4f}")
        logger.info(f"ROC-AUC: {auc:.4f}")
        logger.info("")
        logger.info(f"Confusion Matrix:")
        logger.info(f"  TN={cm[0,0]}, FP={cm[0,1]}")
        logger.info(f"  FN={cm[1,0]}, TP={cm[1,1]}")

        # Save model
        model_suffix = 'mfe_binary_classifier_minute_15'
        model_path = self._save_model(model, scaler_X, feature_cols, backtest_id,
                                      mfe_threshold_dollars, model_suffix)

        return {
            'success': True,
            'model_path': model_path,
            'backtest_id': backtest_id,
            'mfe_threshold_dollars': mfe_threshold_dollars,
            'num_samples': len(df),
            'num_positive': int(y.sum()),
            'num_negative': int(len(y) - y.sum()),
            'metrics': {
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
            }
        }

    def _save_model(self, model, scaler_X, feature_cols, backtest_id, mfe_threshold, suffix):
        """Save model, scaler, and metadata"""
        timestamp = datetime.now().isoformat()

        model_path = os.path.join(self.model_dir, f'nn_model_{suffix}.h5')
        model.save(model_path)
        logger.info(f"✓ Model saved to {model_path}")

        scaler_path = os.path.join(self.model_dir, f'scaler_X_{suffix}.pkl')
        joblib.dump(scaler_X, scaler_path)
        logger.info(f"✓ Scaler saved")

        metadata = {
            'model_type': 'mfe_binary_classifier',
            'target': 'mfe_good (1 if MFE >= threshold, 0 otherwise)',
            'mfe_threshold_dollars': float(mfe_threshold),
            'version': '1.0',
            'trained_at': timestamp,
            'training_backtest_id': backtest_id,
            'num_features': len(feature_cols),
            'feature_names': feature_cols
        }

        import json
        metadata_path = os.path.join(self.model_dir, f'metadata_{suffix}.json')
        with open(metadata_path, 'w') as f:
            json.dump(metadata, f, indent=2)
        logger.info(f"✓ Metadata saved")
        logger.info("")

        return self.model_dir
