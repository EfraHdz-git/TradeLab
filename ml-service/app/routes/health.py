"""
Health check endpoints
"""
from flask import Blueprint, jsonify
from app.models.model_manager import ModelManager
from app.config import Config

health_bp = Blueprint('health', __name__)


@health_bp.route('/health', methods=['GET'])
def health_check():
    """Basic health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'service': 'ml-service',
        'version': '1.0.0'
    }), 200


@health_bp.route('/health/models', methods=['GET'])
def models_health():
    """Check which models are available"""
    model_manager = ModelManager()

    available_timeframes = model_manager.list_available_timeframes()

    timeframe_status = {}
    for timeframe in Config.TIMEFRAMES.keys():
        exists = model_manager.model_exists(timeframe)
        metadata = model_manager.get_metadata(timeframe) if exists else None

        timeframe_status[timeframe] = {
            'available': exists,
            'description': Config.TIMEFRAMES[timeframe]['description'],
            'metadata': metadata
        }

    return jsonify({
        'status': 'healthy',
        'available_timeframes': available_timeframes,
        'timeframes': timeframe_status
    }), 200
