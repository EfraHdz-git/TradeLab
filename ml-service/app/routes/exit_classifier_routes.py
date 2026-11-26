"""
Exit Classifier Routes
Provides exit/hold decision predictions for losing trades
"""

from flask import Blueprint, request, jsonify
from datetime import datetime
import numpy as np
import os
import logging
from tensorflow import keras
import joblib

logger = logging.getLogger(__name__)

exit_classifier_bp = Blueprint('exit_classifier', __name__)

# MODEL VERSION
EXIT_MODEL_VERSION = "exit_atr_v1"
EXIT_THRESHOLD = 0.32

# Model paths
EXIT_MODEL_PATHS = {
    'model': '/var/ml-models/nn_model_exit_classifier_minute_15.h5',
    'scaler': '/var/ml-models/scaler_X_exit_classifier_minute_15.pkl'
}

# Feature columns (must match training order exactly - 27 features)
EXIT_FEATURE_COLUMNS = [
    'snapshot_profit_loss', 'snapshot_profit_loss_percent',
    'snapshot_max_drawdown', 'time_in_trade_hours',
    'direction_encoded', 'entry_price',
    'price_distance_from_ema21_percent',
    'drawdown_depth_bucket', 'trend_regime',
    'snapshot_rsi', 'snapshot_ema9', 'snapshot_ema21', 'snapshot_ema50',
    'rsi_direction_encoded', 'macd_trend_encoded',
    'snapshot_atr', 'snapshot_adx',
    'snapshot_macd', 'snapshot_macd_signal', 'snapshot_macd_histogram',
    'snapshot_bb_upper', 'snapshot_bb_middle', 'snapshot_bb_lower', 'snapshot_bb_width',
    'snapshot_volume', 'snapshot_volume_sma', 'snapshot_volume_ratio'
]

# Cache for loaded models (load once, reuse)
_exit_model_cache = {
    'model': None,
    'scaler': None,
    'loaded_at': None
}


def load_exit_models():
    """Load exit classifier model and scaler (cached)"""
    global _exit_model_cache

    # Return cached models if already loaded
    if _exit_model_cache['model'] is not None and _exit_model_cache['scaler'] is not None:
        return _exit_model_cache['model'], _exit_model_cache['scaler']

    # Load models
    logger.info("Loading exit classifier model...")
    model = keras.models.load_model(EXIT_MODEL_PATHS['model'])
    scaler = joblib.load(EXIT_MODEL_PATHS['scaler'])

    # Cache for future requests
    _exit_model_cache['model'] = model
    _exit_model_cache['scaler'] = scaler
    _exit_model_cache['loaded_at'] = datetime.utcnow()

    logger.info(f"Exit classifier loaded successfully (version: {EXIT_MODEL_VERSION})")
    return model, scaler


def build_exit_feature_vector(payload):
    """
    Build feature vector from payload

    Args:
        payload: dict with snapshot data (from backend)

    Returns:
        np.array with 27 features in correct order

    The backend must provide all features pre-computed.
    API does NOT compute features - only encodes categoricals and predicts.
    """

    # Encode categorical features
    direction_encoded = 1 if payload.get('direction') == 'BUY' else 0

    rsi_dir_map = {"rising": 1, "falling": 0, "neutral": -1}
    rsi_direction_encoded = rsi_dir_map.get(payload.get('rsi_direction', 'neutral'), -1)

    macd_trend_map = {"bullish": 1, "bearish": 0, "neutral": -1}
    macd_trend_encoded = macd_trend_map.get(payload.get('macd_trend', 'neutral'), -1)

    # Build feature array (27 features in exact training order)
    features = [
        payload.get('snapshot_profit_loss', 0),
        payload.get('snapshot_profit_loss_percent', 0),
        payload.get('snapshot_max_drawdown', 0),
        payload.get('time_in_trade_hours', 0),
        direction_encoded,
        payload.get('entry_price', 0),
        payload.get('price_distance_from_ema21_percent', 0),
        payload.get('drawdown_depth_bucket', 0),
        payload.get('trend_regime', 0),
        payload.get('snapshot_rsi', 50),
        payload.get('snapshot_ema9', 0),
        payload.get('snapshot_ema21', 0),
        payload.get('snapshot_ema50', 0),
        rsi_direction_encoded,
        macd_trend_encoded,
        payload.get('snapshot_atr', 0),
        payload.get('snapshot_adx', 0),
        payload.get('snapshot_macd', 0),
        payload.get('snapshot_macd_signal', 0),
        payload.get('snapshot_macd_histogram', 0),
        payload.get('snapshot_bb_upper', 0),
        payload.get('snapshot_bb_middle', 0),
        payload.get('snapshot_bb_lower', 0),
        payload.get('snapshot_bb_width', 0),
        payload.get('snapshot_volume', 0),
        payload.get('snapshot_volume_sma', 0),
        payload.get('snapshot_volume_ratio', 1)
    ]

    return np.array([features])


@exit_classifier_bp.route('/exit-model/predict', methods=['POST'])
def predict_exit():
    """
    Predict EXIT or HOLD decision for a losing trade

    Request Body (JSON):
    {
        "direction": "BUY",
        "snapshot_profit_loss": -342.50,
        "snapshot_profit_loss_percent": -1.5,
        "snapshot_max_drawdown": -342.50,
        "time_in_trade_hours": 5.0,
        "entry_price": 3.9825,
        "price_distance_from_ema21_percent": -0.5,
        "snapshot_price": 3.9825,
        "snapshot_rsi": 47.21,
        "snapshot_ema9": 3.9842,
        "snapshot_ema21": 3.9921,
        "snapshot_ema50": 4.0215,
        "snapshot_atr": 0.087,
        "snapshot_adx": 26.3,
        "snapshot_macd": -0.0032,
        "snapshot_macd_signal": -0.0048,
        "snapshot_macd_histogram": 0.0016,
        "snapshot_bb_upper": 4.028,
        "snapshot_bb_middle": 3.991,
        "snapshot_bb_lower": 3.954,
        "snapshot_bb_width": 0.074,
        "snapshot_volume": 1240,
        "snapshot_volume_sma": 850,
        "snapshot_volume_ratio": 1.46,
        "rsi_direction": "falling",
        "macd_trend": "bearish",
        "drawdown_depth_bucket": 1,
        "trend_regime": 0
    }

    Returns:
    {
        "decision": "HOLD" or "EXIT",
        "confidence": 0.7412,
        "threshold_used": 0.32,
        "model_version": "exit_atr_v1"
    }
    """
    try:
        # Get request payload
        payload = request.get_json()
        if not payload:
            return jsonify({
                "error": "No JSON payload provided"
            }), 400

        # Load models (cached)
        model, scaler = load_exit_models()

        # Build feature vector
        X = build_exit_feature_vector(payload)

        # Scale features
        X_scaled = scaler.transform(X)

        # Predict recovery probability
        prob = float(model.predict(X_scaled, verbose=0)[0][0])

        # Apply threshold: ≥ 0.32 → HOLD, < 0.32 → EXIT
        decision = "HOLD" if prob >= EXIT_THRESHOLD else "EXIT"

        # Return prediction
        return jsonify({
            "decision": decision,
            "confidence": round(prob, 4),
            "threshold_used": EXIT_THRESHOLD,
            "model_version": EXIT_MODEL_VERSION
        }), 200

    except FileNotFoundError as e:
        logger.error(f"Model files not found: {e}")
        return jsonify({
            "error": "Exit classifier model not found on server",
            "details": str(e)
        }), 500

    except ValueError as e:
        logger.error(f"Invalid input data: {e}")
        return jsonify({
            "error": "Invalid input data",
            "details": str(e)
        }), 400

    except Exception as e:
        logger.error(f"Exit prediction error: {e}", exc_info=True)
        return jsonify({
            "error": "Prediction failed",
            "details": str(e)
        }), 500


@exit_classifier_bp.route('/exit-model/health', methods=['GET'])
def exit_model_health():
    """
    Check if exit classifier model is loaded and ready

    Returns:
    {
        "status": "ready",
        "model_version": "exit_atr_v1",
        "threshold": 0.32,
        "model_loaded": true,
        "model_path": "/var/ml-models/nn_model_exit_classifier_minute_15.h5"
    }
    """
    try:
        # Check if models exist
        model_exists = os.path.exists(EXIT_MODEL_PATHS['model'])
        scaler_exists = os.path.exists(EXIT_MODEL_PATHS['scaler'])

        if not model_exists or not scaler_exists:
            return jsonify({
                "status": "error",
                "model_version": EXIT_MODEL_VERSION,
                "model_exists": model_exists,
                "scaler_exists": scaler_exists,
                "error": "Model files not found"
            }), 500

        # Try loading models
        model, scaler = load_exit_models()

        return jsonify({
            "status": "ready",
            "model_version": EXIT_MODEL_VERSION,
            "threshold": EXIT_THRESHOLD,
            "model_loaded": True,
            "model_path": EXIT_MODEL_PATHS['model'],
            "scaler_path": EXIT_MODEL_PATHS['scaler'],
            "loaded_at": _exit_model_cache['loaded_at'].isoformat() if _exit_model_cache['loaded_at'] else None
        }), 200

    except Exception as e:
        logger.error(f"Exit model health check failed: {e}", exc_info=True)
        return jsonify({
            "status": "error",
            "model_version": EXIT_MODEL_VERSION,
            "error": str(e)
        }), 500
