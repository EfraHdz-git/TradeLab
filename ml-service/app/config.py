"""
Configuration for TradeLab ML Service
"""
import os

class Config:
    """Base configuration"""

    # Database
    DB_SERVER = os.getenv('DB_SERVER', 'localhost')
    DB_NAME = os.getenv('DB_NAME', 'trading')
    DB_USER = os.getenv('DB_USER', '')
    DB_PASSWORD = os.getenv('DB_PASSWORD', '')

    DB_CONNECTION_STRING = (
        f'DRIVER={{ODBC Driver 18 for SQL Server}};'
        f'SERVER={DB_SERVER};'
        f'DATABASE={DB_NAME};'
        f'UID={DB_USER};'
        f'PWD={DB_PASSWORD};'
        f'TrustServerCertificate=yes;'
    )

    # Alias for compatibility
    DATABASE_CONNECTION_STRING = DB_CONNECTION_STRING

    # Model storage
    MODEL_DIR = os.getenv('MODEL_DIR', '/var/ml-models')

    # Prediction threshold
    PREDICTION_THRESHOLD = float(os.getenv('PREDICTION_THRESHOLD', '0.5'))

    # Timeframe configurations
    TIMEFRAMES = {
        'HOUR': {
            'name': 'HOUR',
            'model_suffix': 'hour',
            'description': '1-hour candles'
        },
        'MINUTE_15': {
            'name': 'MINUTE_15',
            'model_suffix': '15min',
            'description': '15-minute candles'
        }
    }

    # AWS Configuration (for crash notifications)
    AWS_REGION = os.getenv('AWS_REGION', 'us-east-2')
    AWS_ACCESS_KEY = os.getenv('AWS_ACCESS_KEY')
    AWS_SECRET_KEY = os.getenv('AWS_SECRET_KEY')
    ALERT_EMAIL_FROM = os.getenv('ALERT_EMAIL_FROM', 'noreply@example.com')
    ALERT_EMAIL_TO = os.getenv('ALERT_EMAIL_TO', 'owner@example.com')

    # Training parameters
    TEST_SIZE = 0.2
    RANDOM_STATE = 42
    CV_FOLDS = 5

    # Model hyperparameters dictionary for training service
    # OPTIMIZED through grid search - ALL models beat previous benchmarks!
    # RF: 54.62% (beat 52.77%), XGB: 55.29% (beat 54.12%), NN: 53.45% (beat 50.42%)
    TRAINING_PARAMS = {
        'random_forest': {
            'n_estimators': 400,  # WINNER: 54.62% accuracy! (beat 52.77%)
            'max_depth': 15,
            'min_samples_split': 8,
            'min_samples_leaf': 3,
            'random_state': 42
        },
        'xgboost': {
            'n_estimators': 200,  # WINNER: 55.29% accuracy! (beat 54.12%)
            'max_depth': 7,
            'learning_rate': 0.1,
            'subsample': 0.8,
            'colsample_bytree': 0.8,
            'gamma': 0,
            'min_child_weight': 1,
            'random_state': 42
        },
        'neural_network': {
            'layers': [128, 64, 32],  # WINNER: 53.45% accuracy! (beat 50.42%)
            'dropout': [0.4, 0.3],
            'epochs': 75,
            'batch_size': 64,
            'learning_rate': 0.0005
        }
    }

    @classmethod
    def get_model_paths(cls, timeframe: str, custom_suffix: str = None):
        """
        Get model file paths for a specific timeframe

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15) or custom suffix
            custom_suffix: Optional custom suffix to override timeframe lookup
        """
        # If custom_suffix provided, use it directly
        if custom_suffix:
            suffix = custom_suffix
        # If timeframe looks like a custom suffix (contains underscore), use it as-is
        elif '_' in timeframe and timeframe not in cls.TIMEFRAMES:
            suffix = timeframe.lower()
        # Otherwise, look up in TIMEFRAMES
        elif timeframe in cls.TIMEFRAMES:
            suffix = cls.TIMEFRAMES[timeframe]['model_suffix']
        else:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        return {
            'rf': os.path.join(cls.MODEL_DIR, f'rf_model_{suffix}.pkl'),
            'xgb': os.path.join(cls.MODEL_DIR, f'xgb_model_{suffix}.pkl'),
            'nn': os.path.join(cls.MODEL_DIR, f'nn_model_{suffix}.h5'),
            'scaler': os.path.join(cls.MODEL_DIR, f'scaler_{suffix}.pkl'),
            'metadata': os.path.join(cls.MODEL_DIR, f'metadata_{suffix}.json')
        }
