"""
Training endpoints
"""
from flask import Blueprint, request, jsonify
import logging

from app.config import Config
from app.services.training_service import TrainingService

training_bp = Blueprint('training', __name__)
logger = logging.getLogger(__name__)


@training_bp.route('/train-ensemble', methods=['POST'])
def train_ensemble():
    """
    Train ensemble models for a specific timeframe and model type

    Request body:
    {
        "timeframe": "HOUR" or "MINUTE_15",
        "model_type": "entry" or "exit" (default: "entry"),
        "backtest_run_id": 2157 (required for exit models),
        "test_size": 0.2 (optional),
        "random_state": 42 (optional)
    }
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        # Required parameters
        timeframe = data.get('timeframe')
        if not timeframe:
            return jsonify({'success': False, 'error': 'timeframe is required'}), 400

        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        # Optional/conditional parameters
        model_type = data.get('model_type', 'entry')
        if model_type not in ['entry', 'exit', 'profit_reversal']:
            return jsonify({
                'success': False,
                'error': f'Invalid model_type. Must be "entry", "exit", or "profit_reversal"'
            }), 400

        backtest_run_id = data.get('backtest_run_id')
        if model_type in ['exit', 'profit_reversal'] and backtest_run_id is None:
            return jsonify({
                'success': False,
                'error': 'backtest_run_id is required for exit and profit_reversal model training'
            }), 400

        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)

        # Get database connection string
        connection_string = Config.DATABASE_CONNECTION_STRING

        # Create training service and train
        logger.info(f"Starting training for model_type: {model_type}, timeframe: {timeframe}, backtest_run_id: {backtest_run_id}")

        training_service = TrainingService(connection_string)
        result = training_service.train_ensemble(
            timeframe=timeframe,
            backtest_run_id=backtest_run_id,
            test_size=test_size,
            random_state=random_state,
            model_type=model_type
        )

        logger.info(f"Training completed successfully for model_type: {model_type}, timeframe: {timeframe}")

        return jsonify(result), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except Exception as e:
        logger.error(f"Training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@training_bp.route('/train-ensemble/<timeframe>', methods=['POST'])
def train_ensemble_by_timeframe(timeframe: str):
    """
    Train ensemble models for a specific timeframe (URL parameter)

    Request body:
    {
        "model_type": "entry" or "exit" (default: "entry"),
        "backtest_run_id": 2157 (required for exit models),
        "test_size": 0.2 (optional),
        "random_state": 42 (optional)
    }
    """
    try:
        if timeframe not in Config.TIMEFRAMES:
            return jsonify({
                'success': False,
                'error': f'Invalid timeframe. Must be one of: {list(Config.TIMEFRAMES.keys())}'
            }), 400

        data = request.get_json() or {}

        # Optional/conditional parameters
        model_type = data.get('model_type', 'entry')
        if model_type not in ['entry', 'exit', 'profit_reversal']:
            return jsonify({
                'success': False,
                'error': f'Invalid model_type. Must be "entry", "exit", or "profit_reversal"'
            }), 400

        backtest_run_id = data.get('backtest_run_id')
        if model_type in ['exit', 'profit_reversal'] and backtest_run_id is None:
            return jsonify({
                'success': False,
                'error': 'backtest_run_id is required for exit and profit_reversal model training'
            }), 400

        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)

        # Get database connection string
        connection_string = Config.DATABASE_CONNECTION_STRING

        # Create training service and train
        logger.info(f"Starting training for model_type: {model_type}, timeframe: {timeframe}, backtest_run_id: {backtest_run_id}")

        training_service = TrainingService(connection_string)
        result = training_service.train_ensemble(
            timeframe=timeframe,
            backtest_run_id=backtest_run_id,
            test_size=test_size,
            random_state=random_state,
            model_type=model_type
        )

        logger.info(f"Training completed successfully for model_type: {model_type}, timeframe: {timeframe}")

        return jsonify(result), 200

    except ValueError as e:
        logger.error(f"Validation error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 400

    except Exception as e:
        logger.error(f"Training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500
