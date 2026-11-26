"""
Flask application factory for ML service
"""
import logging
from flask import Flask
from flask_cors import CORS

from app.routes.health import health_bp
from app.routes.training import training_bp
from app.routes.prediction import prediction_bp
from app.routes.regression_routes import regression_bp
from app.routes.mfe_routes import mfe_bp
from app.routes.reversal_routes import reversal_bp
from app.routes.exit_classifier_routes import exit_classifier_bp  # NEW: Exit classifier
from app.routes.event_entry_routes import event_entry_bp  # NEW: Event entry (GASBERT + USOII)


def create_app():
    """
    Create and configure Flask application

    Returns:
        Flask app instance
    """
    app = Flask(__name__)

    # Enable CORS for all routes
    CORS(app)

    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format='''%(asctime)s - %(name)s - %(levelname)s - %(message)s'''
    )

    # Register blueprints
    app.register_blueprint(health_bp, url_prefix='''/api/ml''')
    app.register_blueprint(training_bp, url_prefix='''/api/ml''')
    app.register_blueprint(prediction_bp, url_prefix='''/api/ml''')
    app.register_blueprint(regression_bp, url_prefix='''/api/ml''')
    app.register_blueprint(mfe_bp, url_prefix='''/api/ml''')
    app.register_blueprint(reversal_bp, url_prefix='''/api/ml''')
    app.register_blueprint(exit_classifier_bp, url_prefix='''/api/ml''')  # NEW: Exit classifier
    app.register_blueprint(event_entry_bp, url_prefix='''/api/ml''')  # NEW: Event entry (GASBERT + USOII)

    # Log registered routes
    logger = logging.getLogger(__name__)
    logger.info("ML Service initialized")
    logger.info("Registered routes:")
    for rule in app.url_map.iter_rules():
        logger.info(f"  {rule.methods} {rule.rule}")

    return app
