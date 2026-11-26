"""
MFE (Maximum Favorable Excursion) prediction routes
HOUR timeframe only - for ML-driven entry decisions
"""
from flask import Blueprint, request, jsonify
import logging

from app.services.mfe_prediction_service import MFEPredictionService
from app.services.mfe_binary_prediction_service_15min import MFEBinaryPredictionService15Min

mfe_bp = Blueprint('mfe', __name__)
logger = logging.getLogger(__name__)

# Initialize MFE prediction services (singletons)
mfe_service = MFEPredictionService()
mfe_binary_service_15min = MFEBinaryPredictionService15Min()


@mfe_bp.route('/predict-entry-mfe', methods=['POST'])
def predict_entry_mfe():
    """
    Get ML entry decision using MFE regression model (HOUR timeframe only)

    LOGIC:
    1. Receives current price + technical indicators
    2. Runs TWO predictions: LONG (direction_long=1) and SHORT (direction_long=0)
    3. Chooses direction with HIGHEST predicted MFE
    4. Only approves entry if best_pred >= threshold (4.0)

    Request body:
    {
        "current_price": 2.845,
        "technical_indicators": {
            "entry_ema9": 2.832,
            "entry_ema21": 2.825,
            "entry_ema50": 2.818,
            "entry_rsi": 65.5,
            "entry_macd": 0.012,
            "entry_macd_signal": 0.008,
            "entry_macd_histogram": 0.004,
            "entry_bb_upper": 2.860,
            "entry_bb_middle": 2.830,
            "entry_bb_lower": 2.800,
            "entry_adx": 28.5,
            "entry_atr": 0.025,
            "entry_volume": 15000  // optional
        }
    }

    Response:
    {
        "success": true,
        "should_enter": true,
        "direction": "BUY",  // or "SELL"
        "predicted_log_mfe": 4.37,
        "expected_mfe_dollars": 78.4,
        "expected_mfe_ticks": 784,
        "threshold_log": 4.0,
        "confidence_score": 0.72,
        "both_predictions": {
            "long": {"log_mfe": 4.37, "mfe_dollars": 78.4, "mfe_ticks": 784},
            "short": {"log_mfe": 3.12, "mfe_dollars": 21.5, "mfe_ticks": 215}
        },
        "current_price": 2.845,
        "model_version": "3.0"
    }

    Example curl:
    curl -X POST http://localhost:5020/api/ml/predict-entry-mfe \\
      -H "Content-Type: application/json" \\
      -d '{
        "current_price": 2.845,
        "technical_indicators": {
          "entry_ema9": 2.832,
          "entry_ema21": 2.825,
          "entry_ema50": 2.818,
          "entry_rsi": 65.5,
          "entry_macd": 0.012,
          "entry_macd_signal": 0.008,
          "entry_macd_histogram": 0.004,
          "entry_bb_upper": 2.860,
          "entry_bb_middle": 2.830,
          "entry_bb_lower": 2.800,
          "entry_adx": 28.5,
          "entry_atr": 0.025,
          "entry_volume": 15000
        }
      }'
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Required parameters
        current_price = data.get('current_price')
        technical_indicators = data.get('technical_indicators')

        if current_price is None:
            return jsonify({'success': False, 'error': 'current_price is required'}), 400

        if not technical_indicators:
            return jsonify({'success': False, 'error': 'technical_indicators are required'}), 400

        # Validate current_price
        try:
            current_price = float(current_price)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'current_price must be a number'}), 400

        # Make prediction (dual prediction: LONG vs SHORT)
        logger.info(f"MFE entry prediction requested at price: {current_price}")
        result = mfe_service.predict_entry_decision(current_price, technical_indicators)

        logger.info(
            f"MFE decision: {result['direction']} - "
            f"Enter: {result['should_enter']}, "
            f"MFE: {result['predicted_log_mfe']:.2f}"
        )

        return jsonify({
            'success': True,
            **result
        }), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"MFE model not found: {e}")
        return jsonify({
            'success': False,
            'error': 'MFE model not found. Please train the model first using /train-mfe-regression'
        }), 404

    except Exception as e:
        logger.error(f"MFE prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@mfe_bp.route('/predict-entry-mfe-binary-15min', methods=['POST'])
def predict_entry_mfe_binary_15min():
    """
    Get ML entry decision using MFE binary classifier (15-MINUTE timeframe)

    LOGIC:
    1. Receives current price + technical indicators from backend
    2. Runs TWO predictions: BUY (direction=1) and SELL (direction=-1)
    3. Chooses direction with HIGHEST predicted probability
    4. Only approves entry if best_prob >= threshold (0.60)

    Request body (from C# backend):
    {
        "close": 2.845,
        "ema_9": 2.832,
        "ema_21": 2.825,
        "ema_50": 2.818,
        "rsi": 65.5,
        "atr": 0.025,
        "adx": 28.5,
        "macd": 0.012,
        "macd_signal": 0.008,
        "macd_histogram": 0.004,
        "bb_upper": 2.860,
        "bb_lower": 2.800,
        "bb_width": 0.060,
        "volume": 15000,
        "volume_sma": 12000,
        "hour": 14,
        "day_of_week": 2
    }

    Response (matches C# MLMfeBinaryServiceResponse):
    {
        "success": true,
        "should_enter": true,
        "direction": "BUY",
        "probability": 0.72,
        "threshold": 0.60,
        "confidence_score": 0.30,
        "buy_probability": 0.72,
        "sell_probability": 0.45,
        "expected_mfe_threshold": 50.0,
        "current_price": 2.845,
        "model": "mfe_binary_classifier_minute_15"
    }
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Extract parameters from backend format
        current_price = data.get('close')
        if current_price is None:
            return jsonify({'success': False, 'error': 'close (current price) is required'}), 400

        try:
            current_price = float(current_price)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'close must be a number'}), 400

        # Build technical indicators dict (convert from backend format to service format)
        # Backend uses: ema_9, ema_21, etc.
        # Service expects: entry_ema9, entry_ema21, etc.
        technical_indicators = {
            'entry_ema9': float(data.get('ema_9', 0)),
            'entry_ema21': float(data.get('ema_21', 0)),
            'entry_ema50': float(data.get('ema_50', 0)),
            'entry_rsi': float(data.get('rsi', 50)),
            'entry_atr': float(data.get('atr', 0)),
            'entry_adx': float(data.get('adx', 0)),
            'entry_macd': float(data.get('macd', 0)),
            'entry_macd_signal': float(data.get('macd_signal', 0)),
            'entry_macd_histogram': float(data.get('macd_histogram', 0)),
            'entry_bb_upper': float(data.get('bb_upper', 0)),
            'entry_bb_lower': float(data.get('bb_lower', 0)),
            'entry_bb_middle': (float(data.get('bb_upper', 0)) + float(data.get('bb_lower', 0))) / 2.0,
            'entry_bb_width': float(data.get('bb_width', 0)),
            'entry_volume': float(data.get('volume', 0)),
            'entry_volume_sma': float(data.get('volume_sma', 1)),
        }

        # Calculate volume ratio
        if technical_indicators['entry_volume_sma'] > 0:
            technical_indicators['entry_volume_ratio'] = (
                technical_indicators['entry_volume'] / technical_indicators['entry_volume_sma']
            )
        else:
            technical_indicators['entry_volume_ratio'] = 1.0

        # Make prediction (dual prediction: BUY vs SELL)
        logger.info(f"MFE Binary entry prediction (15-min) requested at price: {current_price}")
        result = mfe_binary_service_15min.predict_entry_decision(current_price, technical_indicators)

        # Convert service response to backend format
        response = {
            'success': True,
            'should_enter': result['should_enter'],
            'direction': result['direction'],
            'probability': result['probability'],
            'threshold': result['threshold'],
            'confidence_score': result['confidence_score'],
            'buy_probability': result['both_predictions']['buy'],
            'sell_probability': result['both_predictions']['sell'],
            'expected_mfe_threshold': result['expected_mfe_threshold'],
            'current_price': result['current_price'],
            'model': result['model']
        }

        logger.info(
            f"MFE Binary decision (15-min): {result['direction']} - "
            f"Enter: {result['should_enter']}, "
            f"Probability: {result['probability']:.4f}"
        )

        return jsonify(response), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except FileNotFoundError as e:
        logger.error(f"MFE binary model (15-min) not found: {e}")
        return jsonify({
            'success': False,
            'error': 'MFE binary model (15-min) not found. Please train the model first.'
        }), 404

    except Exception as e:
        logger.error(f"MFE binary prediction error (15-min): {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@mfe_bp.route('/mfe-model-info', methods=['GET'])
def mfe_model_info():
    """
    Get information about the loaded MFE regression model

    Response:
    {
        "success": true,
        "model_type": "mfe_regression",
        "timeframe": "HOUR",
        "version": "3.0",
        "target": "max_profit_reached",
        "transformation": "log_transform",
        "num_features": 46,
        "optimal_threshold_log": 4.0,
        "training_backtest_id": 6180,
        "trained_at": "2025-11-13T...",
        "metrics": {...},
        "approach": "Dual prediction: predicts MFE for both LONG and SHORT, chooses best direction"
    }
    """
    try:
        info = mfe_service.get_model_info()

        return jsonify({
            'success': True,
            **info
        }), 200

    except FileNotFoundError as e:
        logger.error(f"MFE model not found: {e}")
        return jsonify({
            'success': False,
            'error': 'MFE model not found. Please train the model first using /train-mfe-regression'
        }), 404

    except Exception as e:
        logger.error(f"Error getting MFE model info: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@mfe_bp.route('/reload-mfe-model', methods=['POST'])
def reload_mfe_model():
    """
    Reload MFE model from disk (useful after retraining)

    Response:
    {
        "success": true,
        "message": "MFE model reloaded successfully"
    }
    """
    try:
        mfe_service.reload_model()

        return jsonify({
            'success': True,
            'message': 'MFE model reloaded successfully'
        }), 200

    except FileNotFoundFound as e:
        logger.error(f"MFE model not found: {e}")
        return jsonify({
            'success': False,
            'error': 'MFE model not found. Please train the model first using /train-mfe-regression'
        }), 404

    except Exception as e:
        logger.error(f"Error reloading MFE model: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500
