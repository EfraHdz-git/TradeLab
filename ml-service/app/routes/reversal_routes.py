"""
Reversal Prediction Routes
Provides profit reversal prediction endpoint
"""

from flask import Blueprint, request, jsonify
from datetime import datetime
import numpy as np
import os
import logging
from tensorflow import keras
import joblib

logger = logging.getLogger(__name__)

reversal_bp = Blueprint('reversal', __name__)

# MODEL VERSION
REVERSAL_MODEL_VERSION = "20251115_has_profit_potential_v1"

# Model paths
REVERSAL_MODEL_PATHS = {
    'model': '/var/ml-models/nn_model_reversal_classifier_minute_15.h5',
    'scaler': '/var/ml-models/scaler_X_reversal_classifier_minute_15.pkl'
}

# Feature columns (must match training order exactly - 27 features)
REVERSAL_FEATURE_COLUMNS = [
    'price_to_ema9', 'price_to_ema21', 'price_to_ema50',
    'ema9_to_ema21', 'ema9_to_ema50', 'ema21_to_ema50',
    'emas_bullish', 'emas_bearish',
    'rsi_oversold', 'rsi_overbought', 'rsi_normalized', 'rsi_midpoint_dist',
    'atr_pct', 'bb_width_pct', 'price_to_bb_upper', 'price_to_bb_lower', 'bb_position',
    'macd_signal_diff', 'macd_histogram_normalized',
    'adx_normalized', 'adx_strong_trend',
    'volume_normalized',
    'profit_pct_normalized', 'drawdown_from_profit',
    'time_in_trade_normalized', 'distance_from_entry_pct',
    'direction_encoded'
]

# Cache for loaded models (load once, reuse)
_reversal_model_cache = {
    'model': None,
    'scaler': None,
    'loaded_at': None
}


def load_reversal_models():
    """Load reversal model and scaler (cached)"""
    global _reversal_model_cache

    # Return cached models if already loaded
    if _reversal_model_cache['model'] is not None and _reversal_model_cache['scaler'] is not None:
        return _reversal_model_cache['model'], _reversal_model_cache['scaler']

    # Load models
    logger.info("Loading reversal classifier model...")
    model = keras.models.load_model(REVERSAL_MODEL_PATHS['model'])
    scaler = joblib.load(REVERSAL_MODEL_PATHS['scaler'])

    # Cache for future requests
    _reversal_model_cache['model'] = model
    _reversal_model_cache['scaler'] = scaler
    _reversal_model_cache['loaded_at'] = datetime.utcnow()

    logger.info(f"Reversal model loaded successfully (version: {REVERSAL_MODEL_VERSION})")
    return model, scaler


def build_reversal_snapshot_features(snapshot):
    """
    Build feature vector from snapshot data

    Args:
        snapshot: dict with raw market/trade data

    Returns:
        list of 27 features in correct order
    """
    # Extract raw values
    price = snapshot['price']
    ema9 = snapshot['ema9']
    ema21 = snapshot['ema21']
    ema50 = snapshot['ema50']
    rsi = snapshot['rsi']
    atr = snapshot['atr']
    adx = snapshot['adx']
    macd = snapshot['macd']
    macd_signal = snapshot['macd_signal']
    macd_hist = snapshot['macd_hist']
    bb_upper = snapshot['bb_upper']
    bb_middle = snapshot['bb_middle']
    bb_lower = snapshot['bb_lower']
    bb_width = bb_upper - bb_lower
    volume = snapshot['volume']
    volume_sma = snapshot.get('volume_sma', volume)

    # Trade state
    current_profit_pct = snapshot.get('current_profit_pct', 0.0)
    max_drawdown_pct = snapshot.get('max_drawdown_pct', 0.0)
    time_in_trade_minutes = snapshot['time_in_trade_minutes']
    entry_price = snapshot['entry_price']
    direction = snapshot['direction']  # 1 for BUY, -1 for SELL

    # Build features in exact order (27 features)
    features = []

    # Price-EMA relationships (6 features)
    features.append((price - ema9) / ema9)
    features.append((price - ema21) / ema21)
    features.append((price - ema50) / ema50)
    features.append((ema9 - ema21) / ema21)
    features.append((ema9 - ema50) / ema50)
    features.append((ema21 - ema50) / ema50)

    # EMA alignment (2 features)
    features.append(1 if (ema9 > ema21 and ema21 > ema50) else 0)
    features.append(1 if (ema9 < ema21 and ema21 < ema50) else 0)

    # RSI (4 features)
    features.append(1 if rsi < 30 else 0)
    features.append(1 if rsi > 70 else 0)
    features.append(rsi / 100.0)
    features.append(abs(rsi - 50) / 50.0)

    # Volatility (5 features)
    features.append(atr / price)
    features.append(bb_width / bb_middle if bb_middle > 0 else 0)
    features.append((price - bb_upper) / bb_upper if bb_upper > 0 else 0)
    features.append((price - bb_lower) / bb_lower if bb_lower > 0 else 0)
    features.append((price - bb_lower) / bb_width if bb_width > 0 else 0.5)

    # MACD (2 features)
    features.append(macd - macd_signal)
    macd_range = abs(macd) if abs(macd) > 0 else 1.0
    features.append(macd_hist / macd_range)

    # ADX (2 features)
    features.append(adx / 100.0)
    features.append(1 if adx > 25 else 0)

    # Volume (1 feature)
    vol_ratio = volume / volume_sma if volume_sma > 0 else 1.0
    features.append(vol_ratio)

    # Profit state (2 features)
    features.append(current_profit_pct / 100.0)
    features.append(max_drawdown_pct / 100.0)

    # Time and distance (2 features)
    features.append(time_in_trade_minutes / 60.0 / 24.0)  # Normalize to days
    features.append((price - entry_price) / entry_price)

    # Direction (1 feature)
    features.append(float(direction))

    return features


@reversal_bp.route('/predict-reversal', methods=['POST'])
def predict_reversal():
    """
    Predict probability of profit reversal

    ONLY does 3 things:
    1. Receive features
    2. Run ML model
    3. Return prediction probability

    NO thresholds, NO trade rules, NO time-in-trade logic
    All decision logic stays in C#
    """
    try:
        # 1. Validate input
        data = request.json
        if 'snapshot' not in data:
            return jsonify({
                'error': 'Missing snapshot data',
                'timestamp': datetime.utcnow().isoformat()
            }), 400

        snapshot = data['snapshot']

        # 2. Check if model exists
        if not os.path.exists(REVERSAL_MODEL_PATHS['model']):
            return jsonify({
                'error': 'Reversal model not found',
                'model_path': REVERSAL_MODEL_PATHS['model'],
                'timestamp': datetime.utcnow().isoformat()
            }), 500

        # 3. Load model and scaler (cached)
        model, scaler = load_reversal_models()

        # 4. Build features
        features = build_reversal_snapshot_features(snapshot)

        # 5. Validate feature count
        if len(features) != len(REVERSAL_FEATURE_COLUMNS):
            return jsonify({
                'error': f'Feature count mismatch: got {len(features)}, expected {len(REVERSAL_FEATURE_COLUMNS)}',
                'timestamp': datetime.utcnow().isoformat()
            }), 500

        # 6. Scale features
        X = np.array([features])
        X_scaled = scaler.transform(X)

        # 7. Run model prediction
        prob = float(model.predict(X_scaled, verbose=0)[0][0])

        # 8. Return raw probability ONLY (no thresholds, no logic)
        return jsonify({
            'prob_reversal': prob,
            'model_version': REVERSAL_MODEL_VERSION,
            'features_used': len(features),
            'timestamp': datetime.utcnow().isoformat()
        })

    except KeyError as e:
        logger.error(f"Missing snapshot field: {str(e)}")
        return jsonify({
            'error': f'Missing required snapshot field: {str(e)}',
            'timestamp': datetime.utcnow().isoformat()
        }), 400

    except Exception as e:
        logger.error(f"Error in predict_reversal: {str(e)}", exc_info=True)
        return jsonify({
            'error': str(e),
            'timestamp': datetime.utcnow().isoformat()
        }), 500


@reversal_bp.route('/health/reversal', methods=['GET'])
def health_reversal():
    """Check if reversal model is loaded and ready"""
    try:
        model_exists = os.path.exists(REVERSAL_MODEL_PATHS['model'])
        scaler_exists = os.path.exists(REVERSAL_MODEL_PATHS['scaler'])

        return jsonify({
            'model_available': model_exists and scaler_exists,
            'model_path': REVERSAL_MODEL_PATHS['model'],
            'scaler_path': REVERSAL_MODEL_PATHS['scaler'],
            'model_version': REVERSAL_MODEL_VERSION,
            'features_count': len(REVERSAL_FEATURE_COLUMNS),
            'model_cached': _reversal_model_cache['model'] is not None,
            'timestamp': datetime.utcnow().isoformat()
        })
    except Exception as e:
        logger.error(f"Error in health_reversal: {str(e)}", exc_info=True)
        return jsonify({
            'model_available': False,
            'error': str(e),
            'timestamp': datetime.utcnow().isoformat()
        }), 500
