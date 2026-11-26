"""
Prediction endpoints
"""
from flask import Blueprint, request, jsonify
import logging

from app.config import Config
from app.services.prediction_service import PredictionService

prediction_bp = Blueprint('prediction', __name__)
logger = logging.getLogger(__name__)

# Initialize prediction service (singleton)
prediction_service = PredictionService()


@prediction_bp.route('/predict', methods=['POST'])
def predict():
    """
    Make a prediction for a single trade

    Request body:
    {
        "timeframe": "HOUR" or "MINUTE_15",
        "features": {
            "entry_ema9": 123.45,
            "entry_ema21": 124.56,
            ... all required features
        }
    }
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Required parameters
        timeframe = data.get('timeframe')
        features = data.get('features')

        if not timeframe:
            return jsonify({'success': False, 'error': 'timeframe is required'}), 400

        if not features:
            return jsonify({'success': False, 'error': 'features are required'}), 400

        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        # Make prediction
        result = prediction_service.predict(timeframe, features)

        return jsonify({
            'success': True,
            **result
        }), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"Model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@prediction_bp.route('/predict/<timeframe>', methods=['POST'])
def predict_by_timeframe(timeframe: str):
    """
    Make a prediction for a specific timeframe (URL parameter)

    Request body:
    {
        "features": {
            "entry_ema9": 123.45,
            "entry_ema21": 124.56,
            ... all required features
        }
    }
    """
    try:
        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        features = data.get('features')
        if not features:
            return jsonify({'success': False, 'error': 'features are required'}), 400

        # Make prediction
        result = prediction_service.predict(timeframe, features)

        return jsonify({
            'success': True,
            **result
        }), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"Model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@prediction_bp.route('/predict-batch', methods=['POST'])
def predict_batch():
    """
    Make predictions for multiple trades

    Request body:
    {
        "timeframe": "HOUR" or "MINUTE_15",
        "trades": [
            {
                "entry_ema9": 123.45,
                "entry_ema21": 124.56,
                ... all required features
            },
            ...
        ]
    }
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Required parameters
        timeframe = data.get('timeframe')
        trades = data.get('trades')

        if not timeframe:
            return jsonify({'success': False, 'error': 'timeframe is required'}), 400

        if not trades or not isinstance(trades, list):
            return jsonify({'success': False, 'error': 'trades array is required'}), 400

        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        # Make batch predictions
        results = prediction_service.predict_batch(timeframe, trades)

        return jsonify({
            'success': True,
            'timeframe': timeframe,
            'predictions': results,
            'total': len(results)
        }), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"Model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@prediction_bp.route('/predict-exit/<timeframe>', methods=['POST'])
def predict_exit(timeframe: str):
    """
    Make an exit prediction for a losing trade using the exit model
    Predicts whether trade will recover (HOLD) or continue losing (EXIT)

    URL parameter:
        timeframe: HOUR or MINUTE_15

    Request body: Exit trade features (see exit_feature_engineering.py)
    """
    try:
        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Make exit prediction using exit model
        result = prediction_service.predict_exit(timeframe, data)

        return jsonify({
            'success': True,
            **result
        }), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"Exit model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Exit prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@prediction_bp.route('/predict-profit-reversal/<timeframe>', methods=['POST'])
def predict_profit_reversal(timeframe: str):
    """
    Make a profit reversal prediction for a profitable trade
    Predicts whether trade will HOLD profit (1) or reverse to EXIT (0)

    URL parameter:
        timeframe: HOUR or MINUTE_15

    Request body: Profit reversal features (see profit_reversal_feature_engineering.py)
    {
        "max_profit_reached": 150.50,
        "peak_price": 2.845,
        "peak_ema9": 2.832,
        "peak_ema21": 2.825,
        "peak_ema50": 2.818,
        "peak_rsi": 72.5,
        "peak_atr": 0.025,
        "peak_bb_upper": 2.860,
        "peak_bb_middle": 2.830,
        "peak_bb_lower": 2.800,
        "peak_bb_width": 0.060,
        "peak_macd": 0.012,
        "peak_macd_signal": 0.008,
        "peak_macd_histogram": 0.004,
        "peak_adx": 28.5,
        "entry_price": 2.810,
        "entry_rsi": 65.0,
        "direction": "BUY",
        "timeframe": "HOUR",
        "entry_reason": "tunnel_9_21"
    }
    """
    try:
        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Make profit reversal prediction using profit_reversal model
        result = prediction_service.predict_profit_reversal(timeframe, data)

        return jsonify({
            'success': True,
            **result
        }), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"Profit reversal model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Profit reversal prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@prediction_bp.route('/model-info/<timeframe>', methods=['GET'])
def model_info(timeframe: str):
    """
    Get information about a specific model

    URL parameter:
        timeframe: HOUR or MINUTE_15
    """
    try:
        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        info = prediction_service.get_model_info(timeframe)

        return jsonify({
            'success': True,
            **info
        }), 200

    except FileNotFoundError as e:
        logger.error(f"Model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Error getting model info: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@prediction_bp.route('/reload-models/<timeframe>', methods=['POST'])
def reload_models(timeframe: str):
    """
    Reload models from disk (useful after retraining)

    URL parameter:
        timeframe: HOUR or MINUTE_15
    """
    try:
        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        prediction_service.reload_models(timeframe)

        return jsonify({
            'success': True,
            'message': f'Models reloaded for timeframe: {timeframe}',
            'timeframe': timeframe
        }), 200

    except FileNotFoundError as e:
        logger.error(f"Model not found: {e}")
        return jsonify({'success': False, 'error': str(e)}), 404

    except Exception as e:
        logger.error(f"Error reloading models: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500
