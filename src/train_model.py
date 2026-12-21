
"""
M7 - Model Development and Evaluation
NASA Near-Earth Asteroid Data Pipeline

Responsibilities:
- Validate the M7 training dataset
- Separate features and target
- Handle missing values
- Build preprocessing pipelines
- Establish classification baselines
- Train and tune Logistic Regression
- Evaluate classification performance
- Save the trained model and model card

IMPORTANT:
The final training-table schema, feature availability,
and evaluation split must be confirmed before final training.
"""

from pathlib import Path
import argparse
import json
import os
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd

from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression

from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

from sklearn.model_selection import (
    GridSearchCV,
    StratifiedKFold,
    cross_val_predict,
    train_test_split,
)

from sklearn.pipeline import Pipeline

from sklearn.preprocessing import (
    OneHotEncoder,
    StandardScaler,
)


# ==================================================
# PROJECT PATHS
# ==================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = PROJECT_ROOT / "models"

MODELS_DIR.mkdir(parents=True, exist_ok=True)


# ==================================================
# CONFIGURATION
# ==================================================

TARGET_COLUMN = "hazardous"
ID_COLUMN = "asteroid_key"

RANDOM_STATE = 42
TEST_SIZE = 0.20
CV_FOLDS = 5

MODEL_NAME = "asteroid_hazard_classifier"
TRAINING_QUERY = PROJECT_ROOT / "sql" / "queries" / "training_q1_model_input.sql"
DEFAULT_BOOTSTRAP_SAMPLES = 1000

# Provisional features.
# Final inclusion requires a prediction-time
# availability and leakage audit.

NUMERIC_FEATURES = [
    "eccentricity",
    "inclination_deg",
    "semi_major_axis_au",
    "perihelion_au",
]

CATEGORICAL_FEATURES = [
    "orbit_class",
]

CANDIDATE_FEATURES = (
    NUMERIC_FEATURES + CATEGORICAL_FEATURES
)


# ==================================================
# DATA VALIDATION
# ==================================================

def validate_training_data(df):
    """
    Validate the training DataFrame before modeling.

    Checks:
    - Dataset is not empty
    - Required columns exist
    - Target has no missing values
    - Target contains only binary values
    - Both target classes exist
    - Numeric features contain valid values
    - Asteroid identifiers are unique, if provided
    """

    if not isinstance(df, pd.DataFrame):
        raise TypeError("Input must be a pandas DataFrame.")

    if df.empty:
        raise ValueError("Training dataset is empty.")

    required_columns = [
        TARGET_COLUMN,
        *CANDIDATE_FEATURES,
    ]

    missing_columns = [
        column
        for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:
        raise ValueError(
            f"Missing required columns: {missing_columns}"
        )

    if df[TARGET_COLUMN].isna().any():
        raise ValueError(
            "Target column contains missing values."
        )

    target_values = set(df[TARGET_COLUMN].unique())

    if not target_values.issubset({0, 1}):
        raise ValueError(
            "Target must contain only binary values: 0 and 1."
        )

    if len(target_values) != 2:
        raise ValueError(
            "Both target classes must be present."
        )

    # Check numeric feature types and infinite values.
    for column in NUMERIC_FEATURES:

        if not pd.api.types.is_numeric_dtype(df[column]):
            raise TypeError(
                f"Feature '{column}' must be numeric."
            )

        if np.isinf(df[column].dropna()).any():
            raise ValueError(
                f"Feature '{column}' contains infinite values."
            )

    # Check duplicate asteroid identifiers.
    if ID_COLUMN in df.columns:

        if df[ID_COLUMN].isna().any():
            raise ValueError(
                "Asteroid identifiers contain missing values."
            )

        if df[ID_COLUMN].duplicated().any():
            raise ValueError(
                "Duplicate asteroid identifiers detected."
            )

    print("\nTraining data validation passed.")
    print(f"Number of rows: {len(df)}")

    print("\nClass distribution:")
    print(df[TARGET_COLUMN].value_counts())

    print("\nMissing values:")
    print(df[CANDIDATE_FEATURES].isna().sum())

    print("\nMissing value percentages:")
    print(
        (
            df[CANDIDATE_FEATURES].isna().mean() * 100
        ).round(2)
    )


# ==================================================
# FEATURE / TARGET SEPARATION
# ==================================================

def prepare_features(df):
    """
    Separate model features (X) and target (y).

    Identifier columns are excluded from predictors.
    """

    validate_training_data(df)

    X = df[CANDIDATE_FEATURES].copy()
    y = df[TARGET_COLUMN].astype(int).copy()

    return X, y


def load_training_table():
    """Read the M7 training table from the serving database.

    The SQL query is the data contract: it keeps the grain at one eligible
    asteroid per row and explicitly excludes label-defining leakage fields.
    """
    from db import DB_PATH, connect

    if not TRAINING_QUERY.exists():
        raise FileNotFoundError(f"Training query not found: {TRAINING_QUERY}")

    with connect(DB_PATH) as connection:
        return pd.read_sql_query(
            TRAINING_QUERY.read_text(encoding="utf-8"), connection
        )


# ==================================================
# PREPROCESSING
# ==================================================

def build_preprocessor():
    """
    Numeric features:
        1. Median imputation
        2. Missing-value indicators
        3. Standard scaling

    Categorical features:
        1. Most frequent imputation
        2. One-hot encoding

    Preprocessing is fitted inside the model Pipeline
    to prevent leakage between training and validation data.
    """

    numeric_pipeline = Pipeline(
        steps=[
            (
                "imputer",
                SimpleImputer(
                    strategy="median",
                    add_indicator=True,
                    keep_empty_features=True,
                ),
            ),
            ("scaler", StandardScaler()),
        ]
    )

    categorical_pipeline = Pipeline(
        steps=[
            (
                "imputer",
                SimpleImputer(
                    strategy="most_frequent",
                    keep_empty_features=True,
                ),
            ),
            (
                "encoder",
                OneHotEncoder(
                    handle_unknown="ignore",
                ),
            ),
        ]
    )

    preprocessor = ColumnTransformer(
        transformers=[
            (
                "numeric",
                numeric_pipeline,
                NUMERIC_FEATURES,
            ),
            (
                "categorical",
                categorical_pipeline,
                CATEGORICAL_FEATURES,
            ),
        ],
        remainder="drop",
    )

    return preprocessor


# ==================================================
# BASELINE MODELS
# ==================================================

def build_baselines():
    """
    Create two baseline classifiers.

    Majority class:
        Always predicts the most frequent training class.

    Stratified:
        Generates predictions according to the
        training class distribution.
    """

    return {
        "majority_class": DummyClassifier(
            strategy="most_frequent"
        ),

        "stratified": DummyClassifier(
            strategy="stratified",
            random_state=RANDOM_STATE,
        ),
    }


# ==================================================
# LOGISTIC REGRESSION
# ==================================================

def build_logistic_regression():
    """
    Create a preprocessing and Logistic Regression pipeline.

    Regularization and class weights are selected
    using training-only cross-validation.
    """

    return Pipeline(
        steps=[
            (
                "preprocessor",
                build_preprocessor(),
            ),
            (
                "classifier",
                LogisticRegression(
                    max_iter=2000,
                    random_state=RANDOM_STATE,
                ),
            ),
        ]
    )


# ==================================================
# HYPERPARAMETER SEARCH
# ==================================================

def build_parameter_search(model):
    """
    Configure training-only hyperparameter selection.

    The final test set must never be used here.

    Average Precision is used as the selection metric
    because the positive class is less frequent.
    """

    parameter_grid = {
        "classifier__C": [
            0.01,
            0.1,
            1.0,
            10.0,
        ],

        "classifier__class_weight": [
            None,
            "balanced",
        ],
    }

    cross_validation = StratifiedKFold(
        n_splits=CV_FOLDS,
        shuffle=True,
        random_state=RANDOM_STATE,
    )

    return GridSearchCV(
        estimator=model,
        param_grid=parameter_grid,
        scoring="average_precision",
        cv=cross_validation,
        n_jobs=-1,
        refit=True,
        return_train_score=True,
    )


def select_training_threshold(model, X_train, y_train):
    """Choose the F1-maximising probability threshold using training CV only."""
    cross_validation = StratifiedKFold(
        n_splits=CV_FOLDS, shuffle=True, random_state=RANDOM_STATE
    )
    probabilities = cross_val_predict(
        model, X_train, y_train, cv=cross_validation, method="predict_proba",
        n_jobs=-1,
    )[:, 1]
    thresholds = np.unique(probabilities)
    scores = [
        f1_score(y_train, probabilities >= threshold, zero_division=0)
        for threshold in thresholds
    ]
    return float(thresholds[int(np.argmax(scores))])


# ==================================================
# THRESHOLD-BASED PREDICTION
# ==================================================

def predict_with_threshold(model, X, threshold=0.5):
    """
    Convert predicted probabilities into binary classes.

    Threshold selection must be performed using
    training-only validation predictions.
    """

    if not 0 < threshold < 1:
        raise ValueError(
            "Threshold must be between 0 and 1."
        )

    probabilities = model.predict_proba(X)[:, 1]

    predictions = (
        probabilities >= threshold
    ).astype(int)

    return predictions, probabilities


# ==================================================
# CLASSIFICATION METRICS
# ==================================================

def calculate_metrics(y_true, predictions, probabilities):
    """
    Calculate binary classification metrics.
    """

    if len(np.unique(y_true)) != 2:
        raise ValueError(
            "Evaluation requires both target classes."
        )

    return {
        "accuracy": float(
            accuracy_score(y_true, predictions)
        ),

        "precision": float(
            precision_score(
                y_true,
                predictions,
                zero_division=0,
            )
        ),

        "recall": float(
            recall_score(
                y_true,
                predictions,
                zero_division=0,
            )
        ),

        "f1": float(
            f1_score(
                y_true,
                predictions,
                zero_division=0,
            )
        ),

        "roc_auc": float(
            roc_auc_score(
                y_true,
                probabilities,
            )
        ),

        "pr_auc": float(
            average_precision_score(
                y_true,
                probabilities,
            )
        ),

        "confusion_matrix": confusion_matrix(
            y_true,
            predictions,
            labels=[0, 1],
        ).tolist(),
    }


def evaluate_classifier(
    model,
    X_test,
    y_test,
    threshold=0.5,
):
    """
    Evaluate a fitted model on held-out test data.

    Do not use this function to choose hyperparameters
    or the classification threshold.
    """

    predictions, probabilities = predict_with_threshold(
        model,
        X_test,
        threshold,
    )

    metrics = calculate_metrics(
        y_test,
        predictions,
        probabilities,
    )

    metrics["threshold"] = float(threshold)

    return metrics


def evaluate_baselines(X_train, y_train, X_test, y_test):
    """Fit every baseline on training data and evaluate it once on the test set."""
    results = {}
    for name, model in build_baselines().items():
        model.fit(X_train, y_train)
        results[name] = evaluate_classifier(model, X_test, y_test)
    return results


def bootstrap_confidence_intervals(y_true, predictions, probabilities,
                                   samples=DEFAULT_BOOTSTRAP_SAMPLES):
    """Percentile 95% intervals from held-out-test bootstrap resampling.

    The intervals quantify test-set sampling uncertainty only.  They do not
    tune the model, and draws containing a single class are discarded because
    ROC-AUC is undefined for them.
    """
    if samples < 100:
        raise ValueError("Bootstrap samples must be at least 100.")

    y_true = np.asarray(y_true)
    predictions = np.asarray(predictions)
    probabilities = np.asarray(probabilities)
    rng = np.random.default_rng(RANDOM_STATE)
    collected = {name: [] for name in (
        "accuracy", "precision", "recall", "f1", "roc_auc", "pr_auc"
    )}

    for _ in range(samples):
        index = rng.integers(0, len(y_true), size=len(y_true))
        if len(np.unique(y_true[index])) != 2:
            continue
        metrics = calculate_metrics(
            y_true[index], predictions[index], probabilities[index]
        )
        for name in collected:
            collected[name].append(metrics[name])

    if not collected["roc_auc"]:
        raise ValueError("Could not create valid bootstrap samples.")

    return {
        name: {
            "lower_95": float(np.percentile(values, 2.5)),
            "upper_95": float(np.percentile(values, 97.5)),
        }
        for name, values in collected.items()
    }


def json_safe(value):
    """Convert NumPy values and parameter dictionaries to JSON primitives."""
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


def train_and_evaluate(run_id, test_size=TEST_SIZE,
                       bootstrap_samples=DEFAULT_BOOTSTRAP_SAMPLES):
    """Run the complete M7 experiment and persist its reproducible artifacts.

    The test set is created before fitting and is used only for the final,
    one-time comparison.  Grid search sees the training partition alone.
    """
    if not run_id:
        raise ValueError("A pipeline RUN_ID is required to train a model.")
    if not 0 < test_size < 1:
        raise ValueError("Test size must be between 0 and 1.")

    training_table = load_training_table()
    X, y = prepare_features(training_table)
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=test_size, stratify=y, random_state=RANDOM_STATE
    )

    baselines = evaluate_baselines(X_train, y_train, X_test, y_test)
    search = build_parameter_search(build_logistic_regression())
    search.fit(X_train, y_train)
    final_model = search.best_estimator_
    threshold = select_training_threshold(final_model, X_train, y_train)
    final_metrics = evaluate_classifier(final_model, X_test, y_test, threshold)
    test_predictions, test_probabilities = predict_with_threshold(
        final_model, X_test, threshold
    )
    uncertainty = bootstrap_confidence_intervals(
        y_test, test_predictions, test_probabilities, bootstrap_samples
    )

    model_path = save_model(final_model)
    model_card = {
        "target": TARGET_COLUMN,
        "unit": "one eligible resolved asteroid",
        "prediction_time": "current serving-layer snapshot; not an impact forecast",
        "built_from_run_id": run_id,
        "training_window": "current serving_asteroid snapshot, training partition",
        "test_window": "stratified held-out partition of the same snapshot",
        "features": {
            "numeric": NUMERIC_FEATURES,
            "categorical": CATEGORICAL_FEATURES,
            "excluded_for_leakage": [
                "absolute_magnitude_h", "moid_au", "diameter", "closest_earth_km"
            ],
        },
        "model": "LogisticRegression inside a fitted preprocessing Pipeline",
        "settings": {
            "random_state": RANDOM_STATE,
            "test_size": test_size,
            "cv_folds": CV_FOLDS,
            "selection_metric": "average_precision",
            "classification_threshold": threshold,
            "best_parameters": json_safe(search.best_params_),
            "train_rows": int(len(X_train)),
            "test_rows": int(len(X_test)),
            "class_counts": json_safe(y.value_counts().sort_index().to_dict()),
        },
        "settings_chosen_by": "5-fold stratified CV on training data only; probability threshold maximises training-only out-of-fold F1",
        "baselines": baselines,
        "metrics": final_metrics,
        "uncertainty": {
            "method": "1,000 deterministic bootstrap resamples of the held-out test set"
            if bootstrap_samples == 1000 else
            f"{bootstrap_samples} deterministic bootstrap resamples of the held-out test set",
            "confidence_intervals_95": uncertainty,
            "scope": "sampling uncertainty of final test metrics; not population or temporal uncertainty",
        },
        "known_limits": [
            "NASA hazardous is a screening label defined using excluded H and MOID, not an impact forecast.",
            "The sample is not a random population sample of all near-Earth asteroids.",
            "The held-out split is not a temporal validation because the serving layer is a current snapshot.",
            "Orbit class can confound associations with the label.",
        ],
    }
    card_path = save_model_card(model_card)

    return {
        "model_path": model_path,
        "card_path": card_path,
        "best_parameters": json_safe(search.best_params_),
        "baselines": baselines,
        "metrics": final_metrics,
    }


# ==================================================
# MODEL SAVING
# ==================================================

def save_model(model, model_name=MODEL_NAME):
    """
    Save the fitted model as a joblib artifact.
    """

    model_path = MODELS_DIR / f"{model_name}.joblib"

    joblib.dump(model, model_path)

    print(f"Model saved: {model_path}")

    return model_path


# ==================================================
# MODEL CARD
# ==================================================

def save_model_card(
    model_card,
    model_name=MODEL_NAME,
):
    """
    Save reproducibility and evaluation metadata.

    The caller must provide the actual pipeline RUN_ID.
    """

    required_fields = [
        "target",
        "unit",
        "prediction_time",
        "built_from_run_id",
        "training_window",
        "test_window",
        "features",
        "model",
        "settings",
        "settings_chosen_by",
        "baselines",
        "metrics",
        "uncertainty",
        "known_limits",
    ]

    missing_fields = [
        field
        for field in required_fields
        if field not in model_card
    ]

    if missing_fields:
        raise ValueError(
            f"Missing model card fields: {missing_fields}"
        )

    if not model_card["built_from_run_id"]:
        raise ValueError(
            "A real pipeline RUN_ID is required."
        )

    model_card["generated_at"] = (
        datetime.now(timezone.utc).isoformat()
    )

    card_path = MODELS_DIR / f"{model_name}.json"

    with card_path.open("w", encoding="utf-8") as file:
        json.dump(
            model_card,
            file,
            indent=4,
            ensure_ascii=False,
        )

    print(f"Model card saved: {card_path}")

    return card_path


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Train and evaluate the M7 asteroid hazard classifier."
    )
    parser.add_argument(
        "--run-id", default=os.environ.get("PIPELINE_RUN_ID"),
        help="pipeline RUN_ID (provided automatically by run_pipeline.py)",
    )
    # Kept for the shared pipeline-step interface. The model uses the current
    # serving snapshot, so no time decision is made from this value here.
    parser.add_argument("--run-time", help=argparse.SUPPRESS)
    parser.add_argument(
        "--test-size", type=float, default=TEST_SIZE,
        help=f"stratified held-out test proportion (default: {TEST_SIZE})",
    )
    parser.add_argument(
        "--bootstrap-samples", type=int, default=DEFAULT_BOOTSTRAP_SAMPLES,
        help=f"test-set bootstrap resamples (default: {DEFAULT_BOOTSTRAP_SAMPLES})",
    )
    args = parser.parse_args(argv)

    try:
        results = train_and_evaluate(
            args.run_id, args.test_size, args.bootstrap_samples
        )
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}")
        print(f"SUMMARY error={type(exc).__name__!r} ok=0")
        return 1

    print("\nFinal held-out test metrics:")
    for name, value in results["metrics"].items():
        print(f"  {name}: {value}")
    print(f"Best parameters: {results['best_parameters']}")
    print(f"SUMMARY model={results['model_path'].name} card={results['card_path'].name} ok=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

