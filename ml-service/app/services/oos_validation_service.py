import pyodbc
import pandas as pd
import numpy as np
from typing import Dict, Any
import logging
import joblib
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, roc_auc_score, confusion_matrix
from tensorflow import keras

logger = logging.getLogger(__name__)

class OutOfSampleValidationService:
    def __init__(self, connection_string: str):
        self.connection_string = connection_string
        self.model_dir = '/var/ml-models'

    def _get_features_from_db_batched(self, backtest_id: int, batch_size: int = 1000):
        """Fetch entry features in batches using cursor"""
        query = """
        SELECT
            direction,
            entry_ema9, entry_ema21, entry_ema50, entry_price,
            entry_rsi, entry_atr,
            entry_bb_upper, entry_bb_middle, entry_bb_lower, entry_bb_width,
            entry_macd, entry_macd_signal, entry_macd_histogram,
            entry_adx,
            entry_volume, entry_volume_sma, entry_volume_ratio,
            max_profit_reached
        FROM backtest_trades
        WHERE backtest_id = ?
        ORDER BY trade_id
        """

        conn = pyodbc.connect(self.connection_string)
        cursor = conn.cursor()
        cursor.execute(query, backtest_id)

        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break

            # Convert to DataFrame
            columns = [desc[0] for desc in cursor.description]
            df_batch = pd.DataFrame.from_records(rows, columns=columns)

            # Convert all Decimal columns to float
            for col in df_batch.columns:
                if df_batch[col].dtype == 'object':
                    # Check if first non-null value is Decimal
                    first_val = df_batch[col].dropna().iloc[0] if len(df_batch[col].dropna()) > 0 else None
                    if first_val is not None and hasattr(first_val, '__class__') and first_val.__class__.__name__ == 'Decimal':
                        df_batch[col] = df_batch[col].astype(float)

            yield df_batch

        cursor.close()
        conn.close()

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

        # Volatility
        df['atr_pct'] = df['entry_atr'] / df['entry_price']
        df['bb_width_pct'] = df['entry_bb_width'] / df['entry_bb_middle']
        df['price_to_bb_upper'] = (df['entry_price'] - df['entry_bb_upper']) / df['entry_bb_upper']
        df['price_to_bb_lower'] = (df['entry_price'] - df['entry_bb_lower']) / df['entry_bb_lower']

        # MACD
        df['macd_signal_diff'] = df['entry_macd'] - df['entry_macd_signal']
        df['macd_histogram_normalized'] = df['entry_macd_histogram'] / df['entry_price']

        # ADX
        df['adx_normalized'] = df['entry_adx'] / 100.0
        df['adx_strong_trend'] = (df['entry_adx'] > 25).astype(int)

        # Volume
        df['volume_normalized'] = df['entry_volume_ratio']

        # Direction encoding
        df['direction_encoded'] = df['direction'].map({'BUY': 1, 'SELL': -1}).fillna(0)

        return df

    def _create_binary_labels(self, df: pd.DataFrame, threshold_dollars: float = 50.0) -> pd.Series:
        """Convert max_profit_reached to binary classification"""
        return (df['max_profit_reached'] >= threshold_dollars).astype(int)

    def validate_out_of_sample(
        self,
        backtest_id: int,
        mfe_threshold_dollars: float = 50.0,
        probability_threshold: float = 0.60,
        batch_size: int = 1000
    ) -> Dict[str, Any]:
        """
        Validate MFE binary classifier on out-of-sample data

        Args:
            backtest_id: Consolidated backtest ID (2024-2025 data)
            mfe_threshold_dollars: Dollar threshold for positive class
            probability_threshold: Classification threshold (0.60 recommended)
            batch_size: Number of trades to process per batch
        """
        logger.info("="*60)
        logger.info("OUT-OF-SAMPLE VALIDATION (2024-2025)")
        logger.info(f"Backtest ID: {backtest_id}")
        logger.info(f"MFE Threshold: ${mfe_threshold_dollars}")
        logger.info(f"Probability Threshold: {probability_threshold}")
        logger.info(f"Batch Size: {batch_size}")
        logger.info("="*60)

        # Load trained model and scaler
        model_suffix = 'mfe_binary_classifier_minute_15'
        model_path = f'{self.model_dir}/nn_model_{model_suffix}.h5'
        scaler_path = f'{self.model_dir}/scaler_X_{model_suffix}.pkl'

        model = keras.models.load_model(model_path)
        scaler_X = joblib.load(scaler_path)

        logger.info(f"Loaded model from {model_path}")
        logger.info(f"Loaded scaler from {scaler_path}")

        # Feature columns (same order as training)
        feature_cols = [
            'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
            'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',
            'emas_bullish', 'emas_bearish',
            'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',
            'atr_pct', 'bb_width_pct', 'price_to_bb_upper', 'price_to_bb_lower',
            'macd_signal_diff', 'macd_histogram_normalized',
            'adx_normalized', 'adx_strong_trend', 'volume_normalized'
        ]

        # Process in batches
        all_y_true = []
        all_y_pred = []
        all_y_pred_proba = []
        batch_num = 0
        total_trades = 0

        for df_batch in self._get_features_from_db_batched(backtest_id, batch_size):
            batch_num += 1
            batch_size_actual = len(df_batch)
            total_trades += batch_size_actual

            logger.info(f"Processing batch {batch_num}: {batch_size_actual} trades (total: {total_trades})")

            # Engineer features
            df_batch = self._engineer_features(df_batch)

            # Create labels
            y_batch = self._create_binary_labels(df_batch, mfe_threshold_dollars)

            # Select features
            X_batch = df_batch[feature_cols + ['direction_encoded']].copy()
            X_batch = X_batch.fillna(0)

            # Scale features
            X_batch_scaled = scaler_X.transform(X_batch)

            # Get predictions
            y_pred_proba_batch = model.predict(X_batch_scaled, verbose=0).flatten()
            y_pred_batch = (y_pred_proba_batch >= probability_threshold).astype(int)

            # Accumulate results
            all_y_true.extend(y_batch.tolist())
            all_y_pred.extend(y_pred_batch.tolist())
            all_y_pred_proba.extend(y_pred_proba_batch.tolist())

        # Convert to numpy arrays
        y_true = np.array(all_y_true)
        y_pred = np.array(all_y_pred)
        y_pred_proba = np.array(all_y_pred_proba)

        logger.info(f"\nTotal trades processed: {total_trades}")
        logger.info(f"Predicted probabilities - Min: {y_pred_proba.min():.4f}, Max: {y_pred_proba.max():.4f}, Mean: {y_pred_proba.mean():.4f}")

        # Calculate metrics
        accuracy = accuracy_score(y_true, y_pred)
        precision = precision_score(y_true, y_pred, zero_division=0)
        recall = recall_score(y_true, y_pred, zero_division=0)
        f1 = f1_score(y_true, y_pred, zero_division=0)
        auc = roc_auc_score(y_true, y_pred_proba)
        cm = confusion_matrix(y_true, y_pred)

        # Additional metrics
        num_predictions = y_pred.sum()
        selectivity = num_predictions / len(y_pred) * 100

        # Calculate P&L metrics (simulated)
        # Assume: TP = $50 profit, FP = -$10 loss, FN = missed $50, TN = avoided loss
        simulated_pl = (cm[1,1] * 50) + (cm[0,1] * -10)  # TP profit + FP loss
        avg_pl_per_selected_trade = simulated_pl / num_predictions if num_predictions > 0 else 0

        logger.info("")
        logger.info("="*60)
        logger.info("OUT-OF-SAMPLE VALIDATION RESULTS")
        logger.info("="*60)
        logger.info("")
        logger.info(f"=== CLASSIFICATION METRICS (threshold={probability_threshold}) ===")
        logger.info(f"Accuracy: {accuracy:.4f}")
        logger.info(f"Precision: {precision:.4f}")
        logger.info(f"Recall: {recall:.4f}")
        logger.info(f"F1-Score: {f1:.4f}")
        logger.info(f"ROC-AUC: {auc:.4f}")
        logger.info("")
        logger.info(f"Confusion Matrix:")
        logger.info(f"  TN={cm[0,0]}, FP={cm[0,1]}")
        logger.info(f"  FN={cm[1,0]}, TP={cm[1,1]}")
        logger.info("")
        logger.info(f"=== TRADE SELECTION METRICS ===")
        logger.info(f"Total trades: {total_trades}")
        logger.info(f"Trades selected (predicted positive): {num_predictions} ({selectivity:.1f}%)")
        logger.info(f"Trades rejected: {total_trades - num_predictions} ({100-selectivity:.1f}%)")
        logger.info("")
        logger.info(f"=== SIMULATED P&L (ROUGH ESTIMATE) ===")
        logger.info(f"Simulated P&L: ${simulated_pl:.2f}")
        logger.info(f"Avg P&L per selected trade: ${avg_pl_per_selected_trade:.2f}")
        logger.info("="*60)

        return {
            'success': True,
            'backtest_id': backtest_id,
            'mfe_threshold_dollars': mfe_threshold_dollars,
            'probability_threshold': probability_threshold,
            'num_samples': total_trades,
            'num_batches': batch_num,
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
            },
            'trade_selection': {
                'total_trades': total_trades,
                'trades_selected': int(num_predictions),
                'selectivity_pct': float(selectivity)
            },
            'simulated_pl': {
                'total_pl': float(simulated_pl),
                'avg_pl_per_selected_trade': float(avg_pl_per_selected_trade)
            },
            'probability_stats': {
                'min': float(y_pred_proba.min()),
                'max': float(y_pred_proba.max()),
                'mean': float(y_pred_proba.mean()),
                'std': float(y_pred_proba.std())
            }
        }
