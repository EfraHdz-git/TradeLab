# TradeLab ML service

Flask service that trains and serves the models used by the backend. This is the version running in the deployed system.

## Contents

- `app/services/event_entry_prediction_service.py` and `app/routes/event_entry_routes.py`: the production gate (`POST /api/ml/predict-event-entry`). Detects 8 event types on the latest bars, builds features per event and scores them with one XGBoost classifier per instrument (11 instruments) against a per-model threshold. Natural gas uses a dual-event hybrid with an additional regression model.
- `app/services/mfe_*` and `app/routes/mfe_routes.py`: maximum favourable excursion models (classification and regression).
- `app/services/feature_engineering.py`: entry features from the indicator snapshot (EMA relationships and alignment, RSI regimes, ATR-normalised volatility, Bollinger position and squeeze, MACD, ADX, volume, entry reason).
- `app/services/exit_feature_engineering.py` and `profit_reversal_feature_engineering.py`: trade-state features for exit and profit-reversal models.
- `app/services/training_service.py`: training of Random Forest, XGBoost and Keras models with a held-out test split and cross-validation; results are logged to SQL Server.
- `app/services/prediction_service.py` and `app/routes/`: HTTP inference for entry, exit and profit-reversal predictions, plus health and model-info endpoints.
- `models_metadata/`: metadata for the trained models. The `metadata_event_entry_*.json` files hold, per instrument, the feature list, thresholds, train, validation and test event counts and AUC (test AUC 0.57 to 0.69). Model binaries are not included.

## Run

```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # SQL Server credentials and MODEL_DIR
python run.py          # port 5020
```
