"""
Training service for ensemble ML models
"""
import logging
import numpy as np
import pandas as pd
import time
from typing import Dict, Any, Optional
from datetime import datetime
from sklearn.ensemble import RandomForestClassifier
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split, cross_val_score
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, confusion_matrix
from sklearn.utils.class_weight import compute_class_weight
import xgboost as xgb
import tensorflow as tf
from tensorflow import keras
from tensorflow.keras import layers
import keras_tuner as kt

from app.config import Config
from app.database.repository import TradeRepository
from app.models.model_manager import ModelManager
from app.services.feature_engineering import engineer_features, get_feature_columns
from app.services.exit_feature_engineering import engineer_exit_features, get_exit_feature_columns
from app.services.profit_reversal_feature_engineering import (
    engineer_profit_reversal_features,
    get_profit_reversal_feature_columns,
    prepare_profit_reversal_training_data
)

logger = logging.getLogger(__name__)


class TrainingService:
    """Service for training ensemble ML models on backtest data"""

    def __init__(self, connection_string: str):
        self.repository = TradeRepository(connection_string)
        self.model_manager = ModelManager()

    def train_ensemble(
        self,
        timeframe: str,
        backtest_run_id: Optional[int] = None,
        test_size: float = 0.2,
        random_state: int = 42,
        model_type: str = "entry"
    ) -> Dict[str, Any]:
        """
        Train ensemble models for a specific timeframe and model type

        Args:
            timeframe: Timeframe identifier (HOUR, MINUTE_15)
            backtest_run_id: Optional specific backtest run to use
            test_size: Proportion of data to use for testing
            random_state: Random seed for reproducibility
            model_type: Model type - "entry" (predict trade winners) or "exit" (predict recovery)

        Returns:
            Dictionary with training results and metrics
        """
        start_time = time.time()
        logger.info(f"Starting ensemble training for model_type: {model_type}, timeframe: {timeframe}")
        logger.info(f"Backtest run ID: {backtest_run_id}")

        # Validate inputs
        if timeframe not in Config.TIMEFRAMES:
            raise ValueError(f"Invalid timeframe: {timeframe}")

        if model_type not in ["entry", "exit", "profit_reversal"]:
            raise ValueError(f"Invalid model_type: {model_type}. Must be 'entry', 'exit', or 'profit_reversal'")

        # Fetch training data based on model type
        if model_type == "profit_reversal":
            if backtest_run_id is None:
                raise ValueError("backtest_run_id is required for profit_reversal model training")

            logger.info("Fetching profit reversal training data from database...")
            df = self.repository.fetch_profit_reversal_training_data(backtest_run_id=backtest_run_id)

            if len(df) == 0:
                raise ValueError("No profit reversal training data available")

            logger.info(f"Fetched {len(df)} trades for profit reversal training")

            # Prepare profit reversal features
            X, y, feature_names = prepare_profit_reversal_training_data(df)

            # Calculate hold rate (trades that stayed profitable)
            hold_rate = float(y.mean())
            logger.info(f"Hold rate in dataset: {hold_rate:.4f} ({hold_rate*100:.2f}%)")
            logger.info(f"HOLD examples: {(y==1).sum()}, EXIT examples: {(y==0).sum()}")

            metric_name = "hold_rate"
            metric_value = hold_rate

        elif model_type == "exit":
            if backtest_run_id is None:
                raise ValueError("backtest_run_id is required for exit model training")

            logger.info("Fetching exit prediction training data from snapshot table...")

            # NEW: Use snapshot-based data instead of trade-level data
            df = self.repository.fetch_snapshot_exit_training_data(backtest_run_id=backtest_run_id)

            if len(df) == 0:
                raise ValueError("No snapshot exit training data available. "
                               "Make sure backtest_trade_snapshots table has labeled data for this backtest.")

            logger.info(f"Fetched {len(df)} snapshot exit training examples")

            # Calculate recovery rate (equivalent to hold rate for exit models)
            recovery_rate = float(df['should_hold'].mean())
            logger.info(f"Recovery rate in dataset: {recovery_rate:.4f} ({recovery_rate*100:.2f}%)")

            # Log unique trades represented
            unique_trades = df['trade_id'].nunique() if 'trade_id' in df.columns else 'unknown'
            logger.info(f"Snapshots represent {unique_trades} unique trades")

            # Prepare exit features (same feature engineering, new data source)
            X, y, feature_names = self._prepare_exit_features(df)
            metric_name = "recovery_rate"
            metric_value = recovery_rate

        else:  # entry model
            logger.info("Fetching backtest trades from database...")
            df = self.repository.fetch_backtest_trades(
                backtest_run_id=backtest_run_id,
                timeframe=timeframe
            )

            if len(df) == 0:
                raise ValueError("No training data available")

            logger.info(f"Fetched {len(df)} trades for training")

            # Calculate win rate
            win_rate = float(df['is_winner'].mean())
            logger.info(f"Win rate in dataset: {win_rate:.4f} ({win_rate*100:.2f}%)")

            # Prepare entry features
            X, y, feature_names = self._prepare_features(df, timeframe)
            metric_name = "win_rate"
            metric_value = win_rate

        # Split data
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state
        )

        logger.info(f"Training set: {len(X_train)} samples")
        logger.info(f"Test set: {len(X_test)} samples")

        # Scale features
        scaler = StandardScaler()
        X_train_scaled = scaler.fit_transform(X_train)
        X_test_scaled = scaler.transform(X_test)

        # Generate model version
        model_version = datetime.utcnow().strftime('%Y%m%d_%H%M%S')

        # Train models and calculate CV accuracy
        # SKIPPING RF and XGB - Training only Neural Network
        logger.info("SKIPPING Random Forest and XGBoost training - NN only")
        rf_model = None
        rf_cv_accuracy = None
        rf_duration = 0
        xgb_model = None
        xgb_cv_accuracy = None
        xgb_duration = 0

        logger.info("Training Neural Network...")
        nn_start = time.time()
        # Disable hyperparameter tuning - using original NN architecture
        use_tuning = False
        nn_model = self._train_neural_network(X_train_scaled, y_train, use_tuning=use_tuning, model_type=model_type)
        nn_duration = time.time() - nn_start
        # Note: NN CV would require custom implementation with Keras, using test accuracy as proxy
        nn_cv_accuracy = None  # Will be set from test accuracy

        # Evaluate ensemble
        logger.info("Evaluating ensemble predictions...")
        metrics = self._evaluate_ensemble(
            rf_model, xgb_model, nn_model, scaler,
            X_test, X_test_scaled, y_test
        )

        # Use test accuracy as NN CV accuracy proxy
        nn_cv_accuracy = metrics['individual_accuracies']['neural_network']

        # Log training results to database
        logger.info("Logging training results to database...")

        # Log Random Forest (only if trained)
        if rf_model is not None:
            self.repository.log_training_results(
                model_version=model_version,
                model_type=f'{model_type}_random_forest',
                n_samples=len(df),
                n_train=len(X_train),
                n_test=len(X_test),
                test_accuracy=metrics['individual_accuracies']['random_forest'],
                cv_accuracy=rf_cv_accuracy,
                win_rate=metric_value,
                feature_count=len(feature_names),
                training_duration_seconds=rf_duration,
                notes=f"Model: {model_type}, Timeframe: {timeframe}, Backtest: {backtest_run_id}, "
                      f"Data source: {'snapshot_table' if model_type == 'exit' else 'backtest_trades'}"
            )

        # Log XGBoost (only if trained)
        if xgb_model is not None:
            self.repository.log_training_results(
                model_version=model_version,
                model_type=f'{model_type}_xgboost',
                n_samples=len(df),
                n_train=len(X_train),
                n_test=len(X_test),
                test_accuracy=metrics['individual_accuracies']['xgboost'],
                cv_accuracy=xgb_cv_accuracy,
                win_rate=metric_value,
                feature_count=len(feature_names),
                training_duration_seconds=xgb_duration,
                notes=f"Model: {model_type}, Timeframe: {timeframe}, Backtest: {backtest_run_id}, "
                      f"Data source: {'snapshot_table' if model_type == 'exit' else 'backtest_trades'}"
            )

        # Log Neural Network
        self.repository.log_training_results(
            model_version=model_version,
            model_type=f'{model_type}_neural_network',
            n_samples=len(df),
            n_train=len(X_train),
            n_test=len(X_test),
            test_accuracy=metrics['individual_accuracies']['neural_network'],
            cv_accuracy=nn_cv_accuracy,
            win_rate=metric_value,
            feature_count=len(feature_names),
            training_duration_seconds=nn_duration,
            notes=f"Model: {model_type}, Timeframe: {timeframe}, Backtest: {backtest_run_id}, "
                  f"Data source: {'snapshot_table' if model_type == 'exit' else 'backtest_trades'}"
        )

        # Log Ensemble
        total_duration = time.time() - start_time
        self.repository.log_training_results(
            model_version=model_version,
            model_type=f'{model_type}_nn_only',
            n_samples=len(df),
            n_train=len(X_train),
            n_test=len(X_test),
            test_accuracy=metrics['accuracy'],
            cv_accuracy=nn_cv_accuracy if nn_cv_accuracy else 0,
            win_rate=metric_value,
            feature_count=len(feature_names),
            training_duration_seconds=total_duration,
            notes=f"Model: {model_type}, Timeframe: {timeframe}, Backtest: {backtest_run_id}, "
                  f"Data source: {'snapshot_table' if model_type == 'exit' else 'backtest_trades'}, Ensemble average"
        )

        # Save models
        logger.info(f"Saving models for model_type: {model_type}, timeframe: {timeframe}")
        metadata = {
            'model_type': model_type,
            'timeframe': timeframe,
            'backtest_run_id': backtest_run_id,
            'model_version': model_version,
            'total_samples': len(df),
            'train_samples': len(X_train),
            'test_samples': len(X_test),
            'test_size': test_size,
            'random_state': random_state,
            'feature_names': feature_names,
            metric_name: metric_value,
            'metrics': metrics,
            'cv_accuracies': {
                'random_forest': rf_cv_accuracy,
                'xgboost': xgb_cv_accuracy,
                'neural_network': nn_cv_accuracy
            },
            'trained_at': datetime.utcnow().isoformat()
        }

        self.model_manager.save_models(
            timeframe=f"{model_type}_{timeframe}",  # e.g., "exit_HOUR" or "entry_HOUR"
            rf_model=rf_model,
            xgb_model=xgb_model,
            nn_model=nn_model,
            scaler=scaler,
            metadata=metadata
        )

        logger.info(f"Training complete for model_type: {model_type}, timeframe: {timeframe}")

        return {
            'success': True,
            'model_type': model_type,
            'timeframe': timeframe,
            'backtest_run_id': backtest_run_id,
            'model_version': model_version,
            'total_samples': len(df),
            'train_samples': len(X_train),
            'test_samples': len(X_test),
            metric_name: metric_value,
            'metrics': metrics,
            'cv_accuracies': {
                'random_forest': rf_cv_accuracy,
                'xgboost': xgb_cv_accuracy,
                'neural_network': nn_cv_accuracy
            },
            'feature_names': feature_names
        }

    def _prepare_features(self, df: pd.DataFrame, timeframe: str) -> tuple:
        """
        Prepare feature matrix and target vector
        Applies feature engineering for all timeframes

        Args:
            df: DataFrame with backtest trades
            timeframe: Timeframe identifier (HOUR or MINUTE_15)

        Returns:
            Tuple of (X, y, feature_names)
        """
        # Apply feature engineering for all timeframes
        logger.info(f"Applying feature engineering for {timeframe} timeframe...")
        df_engineered = engineer_features(df)
        feature_cols = get_feature_columns()

        # Verify all engineered features exist
        missing_features = [col for col in feature_cols if col not in df_engineered.columns]
        if missing_features:
            raise ValueError(f"Missing engineered features: {missing_features}")

        X = df_engineered[feature_cols].values
        y = df['is_winner'].values

        logger.info(f"Feature matrix shape: {X.shape}")
        logger.info(f"Feature count: {len(feature_cols)}")
        logger.info(f"Target distribution - Winners: {sum(y)}, Losers: {len(y) - sum(y)}")

        return X, y, feature_cols

    def _prepare_exit_features(self, df: pd.DataFrame) -> tuple:
        """
        Prepare feature matrix and target vector for exit prediction

        Args:
            df: DataFrame with exit training data

        Returns:
            Tuple of (X, y, feature_names)
        """
        logger.info("Applying exit feature engineering...")
        df_engineered = engineer_exit_features(df)
        feature_cols = get_exit_feature_columns()

        # Verify all engineered features exist
        missing_features = [col for col in feature_cols if col not in df_engineered.columns]
        if missing_features:
            raise ValueError(f"Missing exit engineered features: {missing_features}")

        X = df_engineered[feature_cols].values
        y = df['should_hold'].values

        logger.info(f"Exit feature matrix shape: {X.shape}")
        logger.info(f"Exit feature count: {len(feature_cols)}")
        logger.info(f"Target distribution - HOLD: {sum(y)}, EXIT: {len(y) - sum(y)}")

        return X, y, feature_cols

    def _train_random_forest(self, X_train, y_train) -> RandomForestClassifier:
        """Train Random Forest classifier"""
        rf_params = Config.TRAINING_PARAMS['random_forest']

        model = RandomForestClassifier(
            n_estimators=rf_params['n_estimators'],
            max_depth=rf_params['max_depth'],
            min_samples_split=rf_params['min_samples_split'],
            min_samples_leaf=rf_params['min_samples_leaf'],
            random_state=rf_params['random_state']
        )

        model.fit(X_train, y_train)
        logger.info(f"Random Forest trained - Feature importances: {model.feature_importances_[:5]}")

        return model

    def _train_xgboost(self, X_train, y_train):
        """Train XGBoost classifier"""
        xgb_params = Config.TRAINING_PARAMS['xgboost']

        model = xgb.XGBClassifier(
            n_estimators=xgb_params['n_estimators'],
            max_depth=xgb_params['max_depth'],
            learning_rate=xgb_params['learning_rate'],
            subsample=xgb_params['subsample'],
            colsample_bytree=xgb_params['colsample_bytree'],
            gamma=xgb_params.get('gamma', 0),
            min_child_weight=xgb_params.get('min_child_weight', 1),
            random_state=xgb_params['random_state']
        )

        model.fit(X_train, y_train)
        logger.info("XGBoost trained successfully")

        return model

    def _build_nn_model_for_tuning(self, hp, input_dim):
        """
        Build a neural network model with hyperparameters for Keras Tuner

        Args:
            hp: HyperParameters object from Keras Tuner
            input_dim: Number of input features

        Returns:
            Compiled Keras model
        """
        model = keras.Sequential()

        # Tune number of layers (2-4 layers)
        num_layers = hp.Int('num_layers', min_value=2, max_value=4, step=1)

        # First layer
        model.add(layers.Dense(
            units=hp.Int('units_0', min_value=32, max_value=256, step=32),
            activation='relu',
            input_shape=(input_dim,)
        ))
        model.add(layers.Dropout(hp.Float('dropout_0', min_value=0.1, max_value=0.5, step=0.1)))

        # Additional hidden layers
        for i in range(1, num_layers):
            model.add(layers.Dense(
                units=hp.Int(f'units_{i}', min_value=16, max_value=128, step=16),
                activation='relu'
            ))
            model.add(layers.Dropout(hp.Float(f'dropout_{i}', min_value=0.1, max_value=0.5, step=0.1)))

        # Output layer
        model.add(layers.Dense(1, activation='sigmoid'))

        # Tune learning rate
        learning_rate = hp.Choice('learning_rate', values=[1e-2, 1e-3, 1e-4])

        model.compile(
            optimizer=keras.optimizers.Adam(learning_rate=learning_rate),
            loss='binary_crossentropy',
            metrics=['accuracy']
        )

        return model

    def _tune_neural_network_hyperparameters(self, X_train_scaled, y_train, max_trials=30):
        """
        Use Bayesian optimization to find best hyperparameters for NN

        Args:
            X_train_scaled: Scaled training features
            y_train: Training labels
            max_trials: Maximum number of trials for hyperparameter search

        Returns:
            Best hyperparameters dictionary
        """
        logger.info(f"Starting Bayesian hyperparameter optimization with {max_trials} trials...")

        # Calculate class weights for imbalanced data
        class_weights_array = compute_class_weight(
            class_weight='balanced',
            classes=np.unique(y_train),
            y=y_train
        )
        class_weights = {i: class_weights_array[i] for i in range(len(class_weights_array))}
        logger.info(f"Class weights for imbalanced data: {class_weights}")

        # Create Bayesian tuner
        tuner = kt.BayesianOptimization(
            lambda hp: self._build_nn_model_for_tuning(hp, X_train_scaled.shape[1]),
            objective='val_accuracy',
            max_trials=max_trials,
            executions_per_trial=1,
            directory='ml_tuning',
            project_name='profit_reversal_nn',
            overwrite=True
        )

        # Early stopping callback
        stop_early = keras.callbacks.EarlyStopping(monitor='val_loss', patience=5)

        # Search for best hyperparameters
        tuner.search(
            X_train_scaled, y_train,
            epochs=50,
            validation_split=0.2,
            callbacks=[stop_early],
            class_weight=class_weights,
            verbose=0
        )

        # Get best hyperparameters
        best_hps = tuner.get_best_hyperparameters(num_trials=1)[0]

        best_params = {
            'num_layers': best_hps.get('num_layers'),
            'layers': [best_hps.get(f'units_{i}') for i in range(best_hps.get('num_layers'))],
            'dropout': [best_hps.get(f'dropout_{i}') for i in range(best_hps.get('num_layers'))],
            'learning_rate': best_hps.get('learning_rate'),
            'class_weights': class_weights
        }

        logger.info(f"Best hyperparameters found:")
        logger.info(f"  - Layers: {best_params['layers']}")
        logger.info(f"  - Dropout: {best_params['dropout']}")
        logger.info(f"  - Learning rate: {best_params['learning_rate']}")
        logger.info(f"  - Class weights: {best_params['class_weights']}")

        return best_params

    def _train_neural_network(self, X_train_scaled, y_train, use_tuning=False, model_type='entry'):
        """
        Train Neural Network classifier with optional hyperparameter tuning

        Args:
            X_train_scaled: Scaled training features
            y_train: Training labels
            use_tuning: Whether to use Bayesian hyperparameter optimization
            model_type: Type of model being trained (for logging)

        Returns:
            Trained Keras model
        """
        # Calculate class weights for imbalanced data
        class_weights_array = compute_class_weight(
            class_weight='balanced',
            classes=np.unique(y_train),
            y=y_train
        )
        class_weights = {i: class_weights_array[i] for i in range(len(class_weights_array))}
        logger.info(f"Using class weights for imbalanced data: {class_weights}")

        if use_tuning and model_type == 'profit_reversal':
            # Use Bayesian optimization for profit_reversal model
            logger.info("Using Bayesian hyperparameter optimization for profit_reversal model...")
            best_params = self._tune_neural_network_hyperparameters(X_train_scaled, y_train, max_trials=30)

            # Build final model with best hyperparameters
            model = keras.Sequential()

            # Input layer
            model.add(layers.Dense(
                best_params['layers'][0],
                activation='relu',
                input_shape=(X_train_scaled.shape[1],)
            ))
            model.add(layers.Dropout(best_params['dropout'][0]))

            # Hidden layers
            for i in range(1, len(best_params['layers'])):
                model.add(layers.Dense(best_params['layers'][i], activation='relu'))
                model.add(layers.Dropout(best_params['dropout'][i]))

            # Output layer
            model.add(layers.Dense(1, activation='sigmoid'))

            model.compile(
                optimizer=keras.optimizers.Adam(learning_rate=best_params['learning_rate']),
                loss='binary_crossentropy',
                metrics=['accuracy']
            )

            # Train final model with best hyperparameters and class weights
            early_stopping = keras.callbacks.EarlyStopping(monitor='val_loss', patience=10, restore_best_weights=True)

            model.fit(
                X_train_scaled, y_train,
                epochs=100,
                batch_size=32,
                validation_split=0.2,
                class_weight=class_weights,
                callbacks=[early_stopping],
                verbose=0
            )

            logger.info("Neural Network trained with optimized hyperparameters")

        else:
            # Use default config parameters
            nn_params = Config.TRAINING_PARAMS['neural_network']

            # Build model dynamically from config
            model = keras.Sequential()

            # Input layer
            model.add(layers.Dense(
                nn_params['layers'][0],
                activation='relu',
                input_shape=(X_train_scaled.shape[1],)
            ))
            if len(nn_params['dropout']) > 0:
                model.add(layers.Dropout(nn_params['dropout'][0]))

            # Hidden layers
            for i in range(1, len(nn_params['layers'])):
                model.add(layers.Dense(nn_params['layers'][i], activation='relu'))
                if i < len(nn_params['dropout']):
                    model.add(layers.Dropout(nn_params['dropout'][i]))

            # Output layer
            model.add(layers.Dense(1, activation='sigmoid'))

            model.compile(
                optimizer=keras.optimizers.Adam(learning_rate=nn_params['learning_rate']),
                loss='binary_crossentropy',
                metrics=['accuracy']
            )

            model.fit(
                X_train_scaled, y_train,
                epochs=nn_params['epochs'],
                batch_size=nn_params['batch_size'],
                validation_split=0.2,
                class_weight=class_weights,
                verbose=0
            )

            logger.info("Neural Network trained successfully with class weights")

        return model

    def _evaluate_ensemble(
        self,
        rf_model,
        xgb_model,
        nn_model,
        scaler,
        X_test,
        X_test_scaled,
        y_test
    ) -> Dict[str, Any]:
        """
        Evaluate ensemble predictions

        Args:
            rf_model: Trained Random Forest
            xgb_model: Trained XGBoost
            nn_model: Trained Neural Network
            scaler: Fitted scaler
            X_test: Test features (unscaled)
            X_test_scaled: Test features (scaled)
            y_test: True labels

        Returns:
            Dictionary with evaluation metrics
        """
        # Individual predictions (handle None models for NN-only training)
        if rf_model is not None:
            rf_pred_proba = rf_model.predict_proba(X_test)[:, 1]
        else:
            rf_pred_proba = None

        if xgb_model is not None:
            xgb_pred_proba = xgb_model.predict_proba(X_test)[:, 1]
        else:
            xgb_pred_proba = None

        nn_pred_proba = nn_model.predict(X_test_scaled).flatten()

        # Ensemble prediction (use NN-only if RF/XGB are None)
        if rf_model is None and xgb_model is None:
            ensemble_proba = nn_pred_proba
        elif rf_model is None:
            ensemble_proba = (xgb_pred_proba + nn_pred_proba) / 2
        elif xgb_model is None:
            ensemble_proba = (rf_pred_proba + nn_pred_proba) / 2
        else:
            ensemble_proba = (rf_pred_proba + xgb_pred_proba + nn_pred_proba) / 3

        ensemble_pred = (ensemble_proba >= 0.5).astype(int)

        # Calculate metrics
        metrics = {
            'accuracy': float(accuracy_score(y_test, ensemble_pred)),
            'precision': float(precision_score(y_test, ensemble_pred, zero_division=0)),
            'recall': float(recall_score(y_test, ensemble_pred, zero_division=0)),
            'f1_score': float(f1_score(y_test, ensemble_pred, zero_division=0))
        }

        # Confusion matrix
        cm = confusion_matrix(y_test, ensemble_pred)
        metrics['confusion_matrix'] = {
            'true_negatives': int(cm[0, 0]),
            'false_positives': int(cm[0, 1]),
            'false_negatives': int(cm[1, 0]),
            'true_positives': int(cm[1, 1])
        }

        # Individual model accuracies (handle None models)
        individual_accuracies = {}
        if rf_pred_proba is not None:
            individual_accuracies['random_forest'] = float(accuracy_score(y_test, (rf_pred_proba >= 0.5).astype(int)))
        if xgb_pred_proba is not None:
            individual_accuracies['xgboost'] = float(accuracy_score(y_test, (xgb_pred_proba >= 0.5).astype(int)))
        individual_accuracies['neural_network'] = float(accuracy_score(y_test, (nn_pred_proba >= 0.5).astype(int)))

        metrics['individual_accuracies'] = individual_accuracies

        logger.info(f"Ensemble Accuracy: {metrics['accuracy']:.4f}")
        logger.info(f"Ensemble Precision: {metrics['precision']:.4f}")
        logger.info(f"Ensemble Recall: {metrics['recall']:.4f}")
        logger.info(f"Ensemble F1: {metrics['f1_score']:.4f}")

        return metrics
