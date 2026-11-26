import pyodbc
import pandas as pd
import numpy as np
from typing import Dict, Any, List
import logging
import joblib
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, roc_auc_score, confusion_matrix
from tensorflow import keras

logger = logging.getLogger(__name__)

class ThresholdOptimizer:
    def __init__(self, connection_string: str):
        self.connection_string = connection_string
        self.model_dir = '/var/ml-models'

    def _get_features_from_db(self, backtest_id: int) -> pd.DataFrame:
        """Fetch entry features and MFE from backtest_trades table"""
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
        """

        conn = pyodbc.connect(self.connection_string)
        df = pd.read_sql(query, conn, params=[backtest_id])
        conn.close()

        logger.info(f"Loaded {len(df)} trades from backtest {backtest_id}")
        return df

    def _engineer_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """Create derived features from raw entry data"""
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

        return df

    def _create_binary_labels(self, df: pd.DataFrame, threshold_dollars: float = 50.0) -> pd.Series:
        """Convert max_profit_reached to binary classification"""
        return (df['max_profit_reached'] >= threshold_dollars).astype(int)

    def optimize_threshold(
        self,
        backtest_id: int,
        mfe_threshold_dollars: float = 50.0,
        test_thresholds: List[float] = [0.55, 0.60, 0.65, 0.70, 0.75, 0.80]
    ) -> Dict[str, Any]:
        """
        Test different probability thresholds to find optimal classification threshold

        Args:
            backtest_id: Backtest ID to evaluate on
            mfe_threshold_dollars: Dollar threshold for positive class
            test_thresholds: List of probability thresholds to test
        """
        logger.info("="*60)
        logger.info("THRESHOLD OPTIMIZATION FOR MFE BINARY CLASSIFIER")
        logger.info(f"Backtest ID: {backtest_id}")
        logger.info(f"MFE Threshold: ${mfe_threshold_dollars}")
        logger.info(f"Testing thresholds: {test_thresholds}")
        logger.info("="*60)

        # Load trained model and scaler
        model_suffix = 'mfe_binary_classifier_minute_15'
        model_path = f'{self.model_dir}/nn_model_{model_suffix}.h5'
        scaler_path = f'{self.model_dir}/scaler_X_{model_suffix}.pkl'

        model = keras.models.load_model(model_path)
        scaler_X = joblib.load(scaler_path)

        logger.info(f"Loaded model from {model_path}")
        logger.info(f"Loaded scaler from {scaler_path}")

        # Load and prepare data
        df = self._get_features_from_db(backtest_id)
        df = self._engineer_features(df)
        y = self._create_binary_labels(df, mfe_threshold_dollars)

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

        # Create direction encoding before selecting features
        df['direction_encoded'] = df['direction'].map({'BUY': 1, 'SELL': -1}).fillna(0)

        # Now select all features including direction_encoded
        X = df[feature_cols + ['direction_encoded']].copy()
        X = X.fillna(0)

        # Scale features
        X_scaled = scaler_X.transform(X)

        # Get probability predictions
        y_pred_proba = model.predict(X_scaled).flatten()

        logger.info(f"\nPredicted probabilities - Min: {y_pred_proba.min():.4f}, Max: {y_pred_proba.max():.4f}, Mean: {y_pred_proba.mean():.4f}")

        # Test each threshold
        results = []
        for threshold in test_thresholds:
            y_pred = (y_pred_proba >= threshold).astype(int)

            accuracy = accuracy_score(y, y_pred)
            precision = precision_score(y, y_pred, zero_division=0)
            recall = recall_score(y, y_pred, zero_division=0)
            f1 = f1_score(y, y_pred, zero_division=0)
            cm = confusion_matrix(y, y_pred)

            # Calculate additional metrics
            num_predictions = y_pred.sum()
            selectivity = num_predictions / len(y) * 100  # % of trades selected

            results.append({
                'threshold': threshold,
                'accuracy': accuracy,
                'precision': precision,
                'recall': recall,
                'f1_score': f1,
                'num_predictions': int(num_predictions),
                'selectivity_pct': selectivity,
                'tn': int(cm[0, 0]),
                'fp': int(cm[0, 1]),
                'fn': int(cm[1, 0]),
                'tp': int(cm[1, 1])
            })

        # Print results table
        logger.info("\n" + "="*100)
        logger.info("THRESHOLD OPTIMIZATION RESULTS")
        logger.info("="*100)
        logger.info(f"{'Threshold':<12} {'Accuracy':<10} {'Precision':<11} {'Recall':<10} {'F1-Score':<10} {'Trades':<10} {'Select%':<10}")
        logger.info("-"*100)

        for r in results:
            logger.info(
                f"{r['threshold']:<12.2f} "
                f"{r['accuracy']:<10.4f} "
                f"{r['precision']:<11.4f} "
                f"{r['recall']:<10.4f} "
                f"{r['f1_score']:<10.4f} "
                f"{r['num_predictions']:<10} "
                f"{r['selectivity_pct']:<10.1f}"
            )

        # Find best threshold by F1-score
        best_by_f1 = max(results, key=lambda x: x['f1_score'])
        best_by_precision = max(results, key=lambda x: x['precision'])

        logger.info("\n" + "="*100)
        logger.info(f"BEST THRESHOLD BY F1-SCORE: {best_by_f1['threshold']:.2f}")
        logger.info(f"  Accuracy: {best_by_f1['accuracy']:.4f}, Precision: {best_by_f1['precision']:.4f}, Recall: {best_by_f1['recall']:.4f}, F1: {best_by_f1['f1_score']:.4f}")
        logger.info(f"  Trades selected: {best_by_f1['num_predictions']} ({best_by_f1['selectivity_pct']:.1f}%)")
        logger.info("")
        logger.info(f"BEST THRESHOLD BY PRECISION: {best_by_precision['threshold']:.2f}")
        logger.info(f"  Accuracy: {best_by_precision['accuracy']:.4f}, Precision: {best_by_precision['precision']:.4f}, Recall: {best_by_precision['recall']:.4f}, F1: {best_by_precision['f1_score']:.4f}")
        logger.info(f"  Trades selected: {best_by_precision['num_predictions']} ({best_by_precision['selectivity_pct']:.1f}%)")
        logger.info("="*100)

        return {
            'success': True,
            'backtest_id': backtest_id,
            'mfe_threshold_dollars': mfe_threshold_dollars,
            'num_samples': len(df),
            'thresholds_tested': test_thresholds,
            'results': results,
            'best_by_f1': best_by_f1,
            'best_by_precision': best_by_precision
        }
