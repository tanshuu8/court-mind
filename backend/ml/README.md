# CourtMind — `backend/ml/` Package

This folder is a **bridge module** that connects the FastAPI backend to the CourtMind ML inference engine.

## Architecture

```
court-mind/
├── ml/                     ← Authoritative ML code (training, features, inference)
│   ├── inference/
│   │   └── pipeline.py     ← CourtMindInference class
│   ├── features/
│   │   └── engineer.py     ← FeatureEngineer
│   ├── preprocessing/
│   │   └── cleaner.py      ← DataCleaner
│   ├── explainability/
│   │   └── shap_explainer.py
│   └── models/
│       └── saved_models/   ← .joblib artifacts
└── backend/
    ├── ml/                 ← This folder (bridge only, no code duplication)
    │   ├── __init__.py     ← sys.path bootstrap
    │   └── README.md       ← This file
    └── app/
        └── services/
            └── ml_service.py ← Singleton loader + API service layer
```

## How It Works

1. `backend/ml/__init__.py` automatically adds `court-mind/ml/` to `sys.path`
2. `app/services/ml_service.py` imports `CourtMindInference` from `inference.pipeline`
3. The engine loads all `.joblib` artifacts at startup via FastAPI lifespan
4. `POST /api/ml/predict` and `GET /api/ml/status` endpoints call the engine

## Running the Backend

```bash
cd court-mind/backend
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

Then test:
- `GET  http://localhost:8000/api/ml/status`
- `POST http://localhost:8000/api/ml/predict`

## Regenerating ML Artifacts

```bash
cd court-mind
python ml/train.py
```

## Example Predict Request

```json
POST /api/ml/predict
{
  "court_type": "District & Sessions Court",
  "case_type": "Original Suit (Civil Property)",
  "number_of_hearings": 8,
  "number_of_adjournments": 4,
  "judge_transfer_count": 1,
  "filing_date": "2023-01-15",
  "first_hearing_date": "2023-02-28",
  "acts_sections": "Code of Civil Procedure 1908"
}
```

