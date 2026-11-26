"""
Regression training and prediction endpoints
"""
from flask import Blueprint, request, jsonify
import logging

from app.config import Config
from app.services.regression_training_service import RegressionTrainingService
from app.services.mfe_regression_training_service import MFERegressionTrainingService
from app.services.enhanced_regression_training_service import EnhancedRegressionTrainingService

regression_bp = Blueprint('regression', __name__)
logger = logging.getLogger(__name__)


@regression_bp.route('/train-regression', methods=['POST'])
def train_regression():
    """
    Train basic regression model (DEPRECATED - use MFE instead)
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        backtest_id = data.get('backtest_id')
        if not backtest_id:
            return jsonify({'success': False, 'error': 'backtest_id is required'}), 400

        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)

        connection_string = Config.DATABASE_CONNECTION_STRING

        logger.info(f"Starting basic regression training for backtest_id: {backtest_id}")

        training_service = RegressionTrainingService(connection_string)
        result = training_service.train_regression_model(
            backtest_id=backtest_id,
            test_size=test_size,
            random_state=random_state
        )

        logger.info(f"Regression training completed")
        return jsonify(result), 200

    except Exception as e:
        logger.error(f"Training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@regression_bp.route('/train-mfe-regression', methods=['POST'])
def train_mfe_regression():
    """
    Train MFE regression model with log transformation (RECOMMENDED)

    Request body:
    {
        "backtest_id": 6180
    }

    Example:
    curl -X POST http://localhost:5020/api/ml/train-mfe-regression \
      -H "Content-Type: application/json" \
      -d '{"backtest_id": 6180}'
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        backtest_id = data.get('backtest_id')
        if not backtest_id:
            return jsonify({'success': False, 'error': 'backtest_id is required'}), 400

        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)

        connection_string = Config.DATABASE_CONNECTION_STRING

        logger.info(f"Starting MFE regression training for backtest_id: {backtest_id}")

        training_service = MFERegressionTrainingService(connection_string)
        result = training_service.train_mfe_regression_model(
            backtest_id=backtest_id,
            test_size=test_size,
            random_state=random_state
        )

        logger.info(f"MFE regression training completed successfully")
        return jsonify(result), 200

    except Exception as e:
        logger.error(f"MFE training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@regression_bp.route('/train-enhanced-regression', methods=['POST'])
def train_enhanced_regression():
    """
    Train enhanced multi-output regression (profit_loss + max_profit_reached)

    Request body:
    {
        "backtest_id": 6180,
        "winsorize_limits": [0.01, 0.01]  // optional
    }
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        backtest_id = data.get('backtest_id')
        if not backtest_id:
            return jsonify({'success': False, 'error': 'backtest_id is required'}), 400

        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)
        winsorize_limits = tuple(data.get('winsorize_limits', [0.01, 0.01]))

        connection_string = Config.DATABASE_CONNECTION_STRING

        logger.info(f"Starting enhanced regression training for backtest_id: {backtest_id}")

        training_service = EnhancedRegressionTrainingService(connection_string)
        result = training_service.train_enhanced_regression_model(
            backtest_id=backtest_id,
            test_size=test_size,
            random_state=random_state,
            winsorize_limits=winsorize_limits
        )

        logger.info(f"Enhanced regression training completed successfully")
        return jsonify(result), 200

    except Exception as e:
        logger.error(f"Enhanced training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@regression_bp.route('/train-mfe-regression-15min', methods=['POST'])
def train_mfe_regression_15min():
    """
    Train MFE regression model for 15-minute timeframe

    Request body:
    {
        "backtest_id": 6242
    }

    Example:
    curl -X POST http://localhost:5020/api/ml/train-mfe-regression-15min       -H "Content-Type: application/json"       -d '{"backtest_id": 6242}'
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400

        backtest_id = data.get('backtest_id')
        if not backtest_id:
            return jsonify({'success': False, 'error': 'backtest_id is required'}), 400

        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)

        connection_string = Config.DATABASE_CONNECTION_STRING

        logger.info(f"Starting 15-min MFE regression training for backtest_id: {backtest_id}")

        training_service = MFERegressionTrainingService(connection_string)
        result = training_service.train_mfe_regression_model(
            backtest_id=backtest_id,
            test_size=test_size,
            random_state=random_state,
            timeframe="minute_15"
        )

        logger.info(f"15-min MFE regression training completed successfully")
        return jsonify(result), 200

    except Exception as e:
        logger.error(f"15-min MFE training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500

@regression_bp.route('/train-mfe-binary-classifier-15min', methods=['POST'])
def train_mfe_binary_classifier_15min():
    """
    Train MFE binary classifier for 15-minute timeframe
    
    Request body:
    {
        "backtest_id": 6242,
        "mfe_threshold_dollars": 50.0  // Optional, default=50
    }
    
    Example:
    curl -X POST http://localhost:5020/api/ml/train-mfe-binary-classifier-15min       -H "Content-Type: application/json"       -d '{"backtest_id": 6242, "mfe_threshold_dollars": 50}'
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400
        
        backtest_id = data.get('backtest_id')
        if not backtest_id:
            return jsonify({'success': False, 'error': 'backtest_id is required'}), 400
        
        mfe_threshold_dollars = data.get('mfe_threshold_dollars', 50.0)
        test_size = data.get('test_size', 0.2)
        random_state = data.get('random_state', 42)
        
        connection_string = Config.DATABASE_CONNECTION_STRING
        
        logger.info(f"Starting 15-min MFE binary classifier training for backtest_id: {backtest_id}")
        logger.info(f"MFE threshold: ${mfe_threshold_dollars}")
        
        from app.services.mfe_binary_classifier_service import MFEBinaryClassifierService
        training_service = MFEBinaryClassifierService(connection_string)
        result = training_service.train_mfe_binary_classifier(
            backtest_id=backtest_id,
            mfe_threshold_dollars=mfe_threshold_dollars,
            test_size=test_size,
            random_state=random_state
        )
        
        logger.info(f"15-min MFE binary classifier training completed successfully")
        return jsonify(result), 200
    
    except Exception as e:
        logger.error(f"15-min MFE binary classifier training error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500

@regression_bp.route('/optimize-threshold-mfe-binary-15min', methods=['POST'])
def optimize_threshold_mfe_binary_15min():
    """
    Optimize probability threshold for MFE binary classifier
    
    Request body:
    {
        "backtest_id": 6242,
        "mfe_threshold_dollars": 50.0,  // Optional, default=50
        "test_thresholds": [0.55, 0.60, 0.65, 0.70, 0.75, 0.80]  // Optional
    }
    
    Example:
    curl -X POST http://localhost:5020/api/ml/optimize-threshold-mfe-binary-15min       -H "Content-Type: application/json"       -d '{"backtest_id": 6242, "mfe_threshold_dollars": 50}'
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON data provided'}), 400
        
        backtest_id = data.get('backtest_id')
        if not backtest_id:
            return jsonify({'success': False, 'error': 'backtest_id is required'}), 400
        
        mfe_threshold_dollars = data.get('mfe_threshold_dollars', 50.0)
        test_thresholds = data.get('test_thresholds', [0.55, 0.60, 0.65, 0.70, 0.75, 0.80])
        
        connection_string = Config.DATABASE_CONNECTION_STRING
        
        logger.info(f"Starting threshold optimization for backtest_id: {backtest_id}")
        logger.info(f"MFE threshold: ${mfe_threshold_dollars}")
        logger.info(f"Testing thresholds: {test_thresholds}")
        
        from app.services.threshold_optimizer import ThresholdOptimizer
        optimizer = ThresholdOptimizer(connection_string)
        result = optimizer.optimize_threshold(
            backtest_id=backtest_id,
            mfe_threshold_dollars=mfe_threshold_dollars,
            test_thresholds=test_thresholds
        )
        
        logger.info(f"Threshold optimization completed successfully")
        return jsonify(result), 200
    
    except Exception as e:
        logger.error(f"Threshold optimization error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500

@regression_bp.route('/validate-oos-mfe-binary-15min', methods=['POST'])
def validate_oos_mfe_binary_15min():
    """
    Validate MFE binary classifier on out-of-sample data (2024-2025)
    """
    data = request.get_json()
    backtest_id = data.get('backtest_id')
    mfe_threshold_dollars = data.get('mfe_threshold_dollars', 50.0)
    probability_threshold = data.get('probability_threshold', 0.60)
    batch_size = data.get('batch_size', 1000)
    
    connection_string = Config.DATABASE_CONNECTION_STRING
    from app.services.oos_validation_service import OutOfSampleValidationService
    validator = OutOfSampleValidationService(connection_string)
    result = validator.validate_out_of_sample(
        backtest_id=backtest_id,
        mfe_threshold_dollars=mfe_threshold_dollars,
        probability_threshold=probability_threshold,
        batch_size=batch_size
    )
    return jsonify(result)
@regression_bp.route("/predict-entry-mfe-binary-15min", methods=["POST"])
def predict_entry_mfe_binary_15min():
    """
    Predict MFE binary classification for 15-minute timeframe

    Request (17 features):
    {
        "close": 3.985,
        "ema_9": 3.984, "ema_21": 3.992, "ema_50": 4.021,
        "rsi": 47.21, "atr": 0.087, "adx": 26.3,
        "macd": -0.0032, "macd_signal": -0.0048, "macd_histogram": 0.0016,
        "bb_upper": 4.028, "bb_lower": 3.954, "bb_width": 0.074,
        "volume": 1240.0, "volume_sma": 850.0,
        "hour": 14, "day_of_week": 2
    }

    Response:
    {
        "should_enter": true, "direction": "BUY",
        "probability": 0.7234, "threshold": 0.60,
        "confidence_score": 0.8512,
        "both_predictions": {"buy": 0.7234, "sell": 0.4521},
        "expected_mfe_threshold": 0.60,
        "current_price": 3.985,
        "model": "mfe_binary_15min_v1"
    }
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({'error': 'No JSON data provided'}), 400

        # Extract current price
        current_price = data.get('close')
        if current_price is None:
            return jsonify({'error': 'close (current price) is required'}), 400

        try:
            current_price = float(current_price)
        except (TypeError, ValueError):
            return jsonify({'error': 'close must be a number'}), 400

        # Build technical indicators dict (convert from backend format to service format)
        # Backend sends: ema_9, ema_21, etc.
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

        # Make prediction
        from app.services.mfe_binary_prediction_service_15min import MFEBinaryPredictionService15Min
        predictor = MFEBinaryPredictionService15Min()
        result = predictor.predict_entry_decision(
            current_price=current_price,
            technical_indicators=technical_indicators
        )

        # Convert service response to backend format (no 'success' wrapper)
        response = {
            'should_enter': result['should_enter'],
            'direction': result['direction'],
            'probability': result['probability'],
            'threshold': result['threshold'],
            'confidence_score': result['confidence_score'],
            'both_predictions': result['both_predictions'],
            'expected_mfe_threshold': result['threshold'],  # Use threshold (0.60) as expected_mfe_threshold
            'current_price': result['current_price'],
            'model': 'mfe_binary_15min_v1'
        }

        return jsonify(response), 200

    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({'error': 'MFE binary model (15-min) not found'}), 404
    except Exception as e:
        logger.error(f"MFE binary prediction error (15-min): {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500

@regression_bp.route("/train-reversal-classifier-15min", methods=["POST"])
def train_reversal_classifier_15min():
    """Train reversal prediction model using snapshot data (15-minute)"""
    data = request.get_json()
    
    backtest_id = data.get("backtest_id")
    test_size = data.get("test_size", 0.2)
    val_size = data.get("val_size", 0.1)
    batch_size = data.get("batch_size", 5000)
    epochs = data.get("epochs", 100)
    early_stopping_patience = data.get("early_stopping_patience", 15)
    
    if not backtest_id:
        return jsonify({"error": "backtest_id is required"}), 400
    
    from app.config import Config
    from app.services.reversal_classifier_trainer_15min import ReversalClassifierTrainer15Min
    
    trainer = ReversalClassifierTrainer15Min(
        connection_string=Config.DB_CONNECTION_STRING,
        model_dir=Config.MODEL_DIR
    )
    
    result = trainer.train(
        backtest_id=backtest_id,
        test_size=test_size,
        val_size=val_size,
        batch_size=batch_size,
        epochs=epochs,
        early_stopping_patience=early_stopping_patience
    )
    
    return jsonify(result)
