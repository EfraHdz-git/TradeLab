"""
Event Entry prediction routes
POST /api/ml/predict-event-entry  — GASBERT (NG), USOII (US100), or LOI (OIL_CRUDE)
GET  /api/ml/event-entry-info     — model info/health
"""
from flask import Blueprint, request, jsonify
import logging

from app.services.event_entry_prediction_service import EventEntryPredictionService

event_entry_bp = Blueprint('event_entry', __name__)
logger = logging.getLogger(__name__)

# Singleton — models loaded once at import time
_service = EventEntryPredictionService()


@event_entry_bp.route('/predict-event-entry', methods=['POST'])
def predict_event_entry():
    """
    Get ML event-entry decision for an instrument.

    Request:  { "instrument": "NATURALGAS" }   or   { "instrument": "US100" }

    Response (trade):
    {
      "success": true,
      "instrument": "NATURALGAS",
      "model": "GASBERT_DualEvent_Hybrid_v0",
      "should_enter": true,
      "direction": "BUY",
      "event_type": "SWEEP_RECLAIM",
      "score": 0.58,
      "threshold_used": 0.52,
      "regression_value": 1.08,
      "entry_price": 3.421,
      "latest_candle_time": "2026-03-08T13:00:00",
      "reason": "SWEEP_RECLAIM passed dual gate ...",
      "detected_events": ["SWEEP_RECLAIM"]
    }

    Response (no trade):
    {
      "success": true,
      ...
      "should_enter": false,
      "reason": "No events detected on latest candle",
      "detected_events": []
    }
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'No JSON body'}), 400

        instrument = data.get('instrument', '').upper()
        SUPPORTED = ('NATURALGAS', 'US100', 'OIL_CRUDE', 'GOLD', 'SILVER', 'EURUSD', 'US500', 'GBPUSD', 'COPPER', 'USDJPY', 'AUDUSD')
        if instrument not in SUPPORTED:
            return jsonify({
                'success': False,
                'error': f'Unknown instrument: {instrument}. Supported: {", ".join(SUPPORTED)}',
            }), 400

        # Instruments without trained models return graceful no-entry
        if instrument not in _service.models:
            logger.info(f"Event-entry prediction for {instrument}: no trained model yet")
            result = {
                'success': True,
                'instrument': instrument,
                'model': f'{instrument}_pending',
                'should_enter': False,
                'direction': None,
                'event_type': None,
                'score': None,
                'threshold_used': None,
                'regression_value': None,
                'entry_price': None,
                'reason': f'No trained model available for {instrument} yet',
                'detected_events': []
            }
        else:
            logger.info(f"Event-entry prediction requested for {instrument}")
            result = _service.predict(instrument)

        status = 200 if result.get('success') else 500
        return jsonify(result), status

    except Exception as e:
        logger.error(f"Event-entry prediction error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@event_entry_bp.route('/event-entry-info', methods=['GET'])
def event_entry_info():
    """Return info about loaded event-entry models."""
    try:
        info = _service.get_model_info()
        return jsonify({'success': True, 'models': info}), 200
    except Exception as e:
        logger.error(f"Event-entry info error: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500
