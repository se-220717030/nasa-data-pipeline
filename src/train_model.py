
"""
M7 - Honest Model Development and Evaluation
NASA Near-Earth Asteroid Data Pipeline

One penalized linear classifier (L2 Logistic Regression), training-only
hyperparameter/threshold selection, sensible baselines, evaluation on a
previously inspected held-out test partition, paired uncertainty, and
a reproducible model card.

IMPORTANT:
The held-out test partition was inspected during earlier candidate-model
experiments. Therefore, the reported test metrics must not be interpreted
as an untouched final test evaluation.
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
    balanced_accuracy_score,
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
from sklearn.preprocessing import OneHotEncoder, StandardScaler


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = PROJECT_ROOT / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

TARGET_COLUMN = "hazardous"
ID_COLUMN = "asteroid_key"
MODEL_NAME = "asteroid_hazard_classifier"

RANDOM_STATE = 42
TEST_SIZE = 0.20
CV_FOLDS = 5
DEFAULT_BOOTSTRAP_SAMPLES = 2000

NUMERIC_FEATURES = [
    "eccentricity",
    "inclination_deg",
    "semi_major_axis_au",
    "perihelion_au",
    "n_earth_past",
    "mean_earth_velocity_past_km_s",
]

CATEGORICAL_FEATURES = ["orbit_class"]
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES

TRAINING_QUERY = PROJECT_ROOT / "sql" / "queries" / "training_q1_model_input.sql"


# ---------------------------------------------------------------------
# Data loading and contract validation
# ---------------------------------------------------------------------

def load_training_table():
    """Read the approved M7 training query from the project SQLite DB."""
    from db import DB_PATH, connect

    if not TRAINING_QUERY.exists():
        raise FileNotFoundError(f"Training query not found: {TRAINING_QUERY}")

    with connect(DB_PATH) as connection:
        return pd.read_sql_query(
            TRAINING_QUERY.read_text(encoding="utf-8"),
            connection,
        )


def validate_training_data(df):
    if not isinstance(df, pd.DataFrame):
        raise TypeError("Input must be a pandas DataFrame.")

    if df.empty:
        raise ValueError("Training table is empty.")

    required = [ID_COLUMN, TARGET_COLUMN, *FEATURES]
    missing = [column for column in required if column not in df.columns]

    if missing:
        raise ValueError(f"Missing required columns: {missing}")

    if df[ID_COLUMN].isna().any() or df[ID_COLUMN].duplicated().any():
        raise ValueError("Asteroid keys must be present and unique.")

    if df[TARGET_COLUMN].isna().any():
        raise ValueError("Target contains missing values.")

    values = set(df[TARGET_COLUMN].unique())

    if values != {0, 1}:
        raise ValueError(
            f"Target must contain both binary classes 0 and 1; got {values}."
        )

    for column in NUMERIC_FEATURES:
        if not pd.api.types.is_numeric_dtype(df[column]):
            raise TypeError(
                f"Numeric feature {column!r} has a non-numeric dtype."
            )

        if np.isinf(df[column].dropna()).any():
            raise ValueError(
                f"Numeric feature {column!r} contains infinity."
            )

    print("Training data validation passed.")
    print(f"Rows: {len(df)}")

    print("Class distribution:")
    print(df[TARGET_COLUMN].value_counts().sort_index().to_string())

    print("Missing feature values:")
    print(df[FEATURES].isna().sum().to_string())


def prepare_features(df):
    validate_training_data(df)

    return (
        df[FEATURES].copy(),
        df[TARGET_COLUMN].astype(int).copy(),
    )


# ---------------------------------------------------------------------
# Pipeline and baselines
# ---------------------------------------------------------------------

def build_preprocessor(
    numeric_features=None,
    categorical_features=None,
):
    numeric_features = (
        NUMERIC_FEATURES
        if numeric_features is None
        else numeric_features
    )

    categorical_features = (
        CATEGORICAL_FEATURES
        if categorical_features is None
        else categorical_features
    )

    transformers = []

    if numeric_features:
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

        transformers.append(
            ("numeric", numeric_pipeline, numeric_features)
        )

    if categorical_features:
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
                    OneHotEncoder(handle_unknown="ignore"),
                ),
            ]
        )

        transformers.append(
            ("categorical", categorical_pipeline, categorical_features)
        )

    return ColumnTransformer(
        transformers=transformers,
        remainder="drop",
    )


def build_model():
    """Week 11-style penalized linear classifier: L2 Logistic Regression."""

    return Pipeline(
        steps=[
            ("preprocessor", build_preprocessor()),
            (
                "classifier",
                LogisticRegression(
                    alpha=1.0,
                    max_iter=3000,
                    random_state=RANDOM_STATE,
                ),
            ),
        ]
    )


def build_orbit_class_baseline():
    """Meaningful one-rule-family baseline: orbit class only."""

    return Pipeline(
        steps=[
            (
                "preprocessor",
                build_preprocessor(
                    numeric_features=[],
                    categorical_features=["orbit_class"],
                ),
            ),
            (
                "classifier",
                LogisticRegression(
                    alpha=1.0,
                    class_weight="balanced",
                    max_iter=3000,
                    random_state=RANDOM_STATE,
                ),
            ),
        ]
    )


def build_dummy_baselines():
    return {
        "majority_class": DummyClassifier(
            strategy="most_frequent"
        ),
        "stratified": DummyClassifier(
            strategy="stratified",
            random_state=RANDOM_STATE,
        ),
    }


def make_cv():
    return StratifiedKFold(
        n_splits=CV_FOLDS,
        shuffle=True,
        random_state=RANDOM_STATE,
    )


# ---------------------------------------------------------------------
# Training-only tuning and threshold selection
# ---------------------------------------------------------------------

def tune_model(X_train, y_train):
    """
    Select inverse regularization strength (alpha) and class weighting
    by training-only stratified CV average precision.
    """

    search = GridSearchCV(
        estimator=build_model(),
        param_grid={
            "classifier__alpha": [
                0.01,
                0.1,
                1.0,
                10.0,
                33.333333,
            ],
            "classifier__class_weight": [
                None,
                "balanced",
            ],
        },
        scoring="average_precision",
        cv=make_cv(),
        n_jobs=-1,
        refit=True,
        return_train_score=True,
    )

    search.fit(X_train, y_train)

    return search


def select_threshold_on_training_oof(
    best_estimator,
    X_train,
    y_train,
):
    """
    Select a decision threshold using OOF probabilities from training rows.
    The final test partition is not used for threshold selection.
    """

    oof_probabilities = cross_val_predict(
        best_estimator,
        X_train,
        y_train,
        cv=make_cv(),
        method="predict_proba",
        n_jobs=-1,
    )[:, 1]

    # Candidate thresholds are derived only from training OOF predictions.
    thresholds = np.unique(
        np.concatenate(([0.0], oof_probabilities, [1.0]))
    )

    scored = [
        (
            balanced_accuracy_score(
                y_train,
                oof_probabilities >= threshold,
            ),
            threshold,
        )
        for threshold in thresholds
    ]

    best_score = max(score for score, _ in scored)

    tied = [
        threshold
        for score, threshold in scored
        if np.isclose(score, best_score)
    ]

    # Prefer the threshold closest to 0.5 when balanced accuracy ties.
    threshold = min(
        tied,
        key=lambda value: abs(float(value) - 0.5),
    )

    return float(threshold), float(best_score)


# ---------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------

def predict_at_threshold(model, X, threshold):
    probabilities = model.predict_proba(X)[:, 1]
    predictions = (probabilities >= threshold).astype(int)

    return predictions, probabilities


def calculate_metrics(
    y_true,
    predictions,
    probabilities,
):
    y_true = np.asarray(y_true, dtype=int)
    predictions = np.asarray(predictions, dtype=int)
    probabilities = np.asarray(probabilities, dtype=float)

    return {
        "accuracy": float(
            accuracy_score(y_true, predictions)
        ),
        "balanced_accuracy": float(
            balanced_accuracy_score(y_true, predictions)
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
            roc_auc_score(y_true, probabilities)
        ),
        "pr_auc": float(
            average_precision_score(y_true, probabilities)
        ),
        "confusion_matrix": confusion_matrix(
            y_true,
            predictions,
            labels=[0, 1],
        ).tolist(),
    }


def evaluate(model, X, y, threshold):
    predictions, probabilities = predict_at_threshold(
        model,
        X,
        threshold,
    )

    metrics = calculate_metrics(
        y,
        predictions,
        probabilities,
    )

    metrics["threshold"] = float(threshold)

    return metrics, predictions, probabilities


def paired_bootstrap_difference(
    y_true,
    model_scores,
    baseline_scores,
    model_predictions,
    baseline_predictions,
    n_resamples=DEFAULT_BOOTSTRAP_SAMPLES,
):
    """
    Paired bootstrap over asteroid entities (one row per asteroid).
    Returns intervals for model-minus-baseline PR-AUC, F1, precision, recall.
    """

    y = np.asarray(y_true, dtype=int)
    ms = np.asarray(model_scores, dtype=float)
    bs = np.asarray(baseline_scores, dtype=float)
    mp = np.asarray(model_predictions, dtype=int)
    bp = np.asarray(baseline_predictions, dtype=int)

    rng = np.random.default_rng(RANDOM_STATE)

    metric_functions = {
        "pr_auc": lambda yy, pp, ss: average_precision_score(yy, ss),
        "f1": lambda yy, pp, ss: f1_score(
            yy,
            pp,
            zero_division=0,
        ),
        "precision": lambda yy, pp, ss: precision_score(
            yy,
            pp,
            zero_division=0,
        ),
        "recall": lambda yy, pp, ss: recall_score(
            yy,
            pp,
            zero_division=0,
        ),
    }

    observed = {}
    samples = {
        name: []
        for name in metric_functions
    }

    for name, function in metric_functions.items():
        observed[name] = float(
            function(y, mp, ms) - function(y, bp, bs)
        )

    for _ in range(n_resamples):
        indices = rng.integers(
            0,
            len(y),
            size=len(y),
        )

        if len(np.unique(y[indices])) < 2:
            continue

        for name, function in metric_functions.items():
            difference = (
                function(
                    y[indices],
                    mp[indices],
                    ms[indices],
                )
                -
                function(
                    y[indices],
                    bp[indices],
                    bs[indices],
                )
            )

            samples[name].append(float(difference))

    result = {}

    for name, values in samples.items():
        if not values:
            result[name] = {
                "difference": observed[name],
                "lower_95": None,
                "upper_95": None,
                "valid_resamples": 0,
            }
        else:
            result[name] = {
                "difference": observed[name],
                "lower_95": float(
                    np.percentile(values, 2.5)
                ),
                "upper_95": float(
                    np.percentile(values, 97.5)
                ),
                "valid_resamples": len(values),
            }

    return result


# ---------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------

def json_safe(value):
    if isinstance(value, dict):
        return {
            str(k): json_safe(v)
            for k, v in value.items()
        }

    if isinstance(value, (list, tuple)):
        return [
            json_safe(v)
            for v in value
        ]

    if isinstance(value, np.ndarray):
        return value.tolist()

    if isinstance(value, np.generic):
        return value.item()

    return value


def save_model(model):
    path = MODELS_DIR / f"{MODEL_NAME}.joblib"

    joblib.dump(model, path)

    print(f"Model saved: {path}")

    return path


def save_model_card(card):
    required_fields = [
        "target",
        "unit",
        "prediction_time",
        "built_from_run_id",
        "training_window",
        "training_entities",
        "test_window",
        "test_entities",
        "features",
        "model",
        "settings",
        "settings_chosen_by",
        "baselines",
        "metrics",
        "uncertainty",
        "known_limits",
    ]

    missing = [
        field
        for field in required_fields
        if field not in card
    ]

    if missing:
        raise ValueError(
            f"Missing model card fields: {missing}"
        )

    if not card["built_from_run_id"]:
        raise ValueError(
            "A real pipeline RUN_ID is required."
        )

    card["generated_at"] = datetime.now(
        timezone.utc
    ).isoformat()

    path = MODELS_DIR / f"{MODEL_NAME}.json"

    with path.open("w", encoding="utf-8") as handle:
        json.dump(
            json_safe(card),
            handle,
            indent=2,
            ensure_ascii=False,
        )

    print(f"Model card saved: {path}")

    return path


def save_test_predictions(
    test_ids,
    y_test,
    model_pred,
    model_score,
    baseline_outputs,
):
    frame = pd.DataFrame(
        {
            ID_COLUMN: np.asarray(test_ids),
            "y_true": np.asarray(y_test, dtype=int),
            "model_score": np.asarray(model_score, dtype=float),
            "model_pred": np.asarray(model_pred, dtype=int),
        }
    )

    for name, (predictions, scores) in baseline_outputs.items():
        frame[f"{name}_score"] = np.asarray(
            scores,
            dtype=float,
        )

        frame[f"{name}_pred"] = np.asarray(
            predictions,
            dtype=int,
        )

    path = MODELS_DIR / f"{MODEL_NAME}_test_predictions.csv"

    frame.to_csv(path, index=False)

    print(f"Test predictions saved: {path}")

    return path


# ---------------------------------------------------------------------
# One complete M7 model run
# ---------------------------------------------------------------------

def train_and_evaluate(
    run_id,
    test_size=TEST_SIZE,
    bootstrap_samples=DEFAULT_BOOTSTRAP_SAMPLES,
):
    if not run_id:
        raise ValueError(
            "A pipeline RUN_ID is required. Use --run-id or PIPELINE_RUN_ID."
        )

    if not 0 < test_size < 1:
        raise ValueError("test_size must be between 0 and 1.")

    if bootstrap_samples < 100:
        raise ValueError("Use at least 100 bootstrap resamples.")

    table = load_training_table()

    X, y = prepare_features(table)

    # One row per asteroid is guaranteed by the data contract.
    # A stratified row split therefore also holds out complete asteroid entities.
    train_idx, test_idx = train_test_split(
        np.arange(len(table)),
        test_size=test_size,
        stratify=y,
        random_state=RANDOM_STATE,
    )

    X_train = X.iloc[train_idx]
    X_test = X.iloc[test_idx]

    y_train = y.iloc[train_idx]
    y_test = y.iloc[test_idx]

    train_ids = (
        table.iloc[train_idx][ID_COLUMN]
        .astype(str)
        .tolist()
    )

    test_ids = (
        table.iloc[test_idx][ID_COLUMN]
        .astype(str)
        .tolist()
    )

    # Baselines are fitted on training rows and evaluated on the same
    # held-out test partition as the model.
    baseline_metrics = {}
    baseline_outputs = {}
    baseline_train_metrics = {}

    for name, baseline in build_dummy_baselines().items():
        baseline.fit(X_train, y_train)

        train_pred = baseline.predict(X_train)
        test_pred = baseline.predict(X_test)

        train_score = baseline.predict_proba(X_train)[:, 1]
        test_score = baseline.predict_proba(X_test)[:, 1]

        baseline_train_metrics[name] = calculate_metrics(
            y_train,
            train_pred,
            train_score,
        )

        baseline_metrics[name] = calculate_metrics(
            y_test,
            test_pred,
            test_score,
        )

        baseline_outputs[name] = (
            test_pred,
            test_score,
        )

    orbit_baseline = build_orbit_class_baseline()

    orbit_baseline.fit(X_train, y_train)

    orbit_train_pred = orbit_baseline.predict(X_train)
    orbit_train_score = orbit_baseline.predict_proba(X_train)[:, 1]

    orbit_test_pred = orbit_baseline.predict(X_test)
    orbit_test_score = orbit_baseline.predict_proba(X_test)[:, 1]

    baseline_train_metrics["orbit_class_only"] = calculate_metrics(
        y_train,
        orbit_train_pred,
        orbit_train_score,
    )

    baseline_metrics["orbit_class_only"] = calculate_metrics(
        y_test,
        orbit_test_pred,
        orbit_test_score,
    )

    baseline_outputs["orbit_class_only"] = (
        orbit_test_pred,
        orbit_test_score,
    )

    # Hyperparameter and threshold selection use training data only.
    # The held-out test partition was inspected during earlier candidate-model
    # experiments, so its metrics are not an untouched final test evaluation.
    search = tune_model(X_train, y_train)

    final_model = search.best_estimator_

    threshold, oof_balanced_accuracy = select_threshold_on_training_oof(
        final_model,
        X_train,
        y_train,
    )

    train_metrics, train_predictions, train_probabilities = evaluate(
        final_model,
        X_train,
        y_train,
        threshold,
    )

    test_metrics, test_predictions, test_probabilities = evaluate(
        final_model,
        X_test,
        y_test,
        threshold,
    )

    # Paired interval against the meaningful orbit_class-only baseline.
    paired_uncertainty = paired_bootstrap_difference(
        y_test,
        test_probabilities,
        orbit_test_score,
        test_predictions,
        orbit_test_pred,
        n_resamples=bootstrap_samples,
    )

    predictions_path = save_test_predictions(
        test_ids,
        y_test,
        test_predictions,
        test_probabilities,
        baseline_outputs,
    )

    model_path = save_model(final_model)

    class_counts = y.value_counts().sort_index().to_dict()

    card = {
        "target": (
            "hazardous binary screening label from the M6 serving layer; "
            "not an impact-probability or impact-time forecast"
        ),

        "unit": "one eligible resolved asteroid; one row per asteroid_key",

        "prediction_time": (
            "pipeline run time; predictors are restricted to the approved "
            "training-table fields available under the M7 prediction-time audit"
        ),

        "built_from_run_id": run_id,

        "training_window": (
            "current training_asteroid snapshot; no temporal window is available "
            "because this is a cross-sectional snapshot"
        ),

        "training_entities": {
            "count": len(train_ids),
            "asteroid_keys": train_ids,
        },

        "test_window": (
            "one stratified held-out entity partition from the same snapshot; "
            "not a future-time test"
        ),

        "test_entities": {
            "count": len(test_ids),
            "asteroid_keys": test_ids,
            "prediction_file": str(
                predictions_path.relative_to(PROJECT_ROOT)
            ),
        },

        "features": {
            "numeric": NUMERIC_FEATURES,
            "categorical": CATEGORICAL_FEATURES,

            "excluded_for_leakage": [
                "absolute_magnitude_h",
                "moid_au",
                "diameter",
                "closest_*",
                "listing_limit_au",
                "is_sentry",
                "n_earth",
                "n_earth_predicted",
            ],

            "fitted_statistics": {
                "numeric_imputation": (
                    "median, fitted separately within training folds"
                ),
                "missing_indicators": "fitted within training folds",
                "scaling": "StandardScaler, fitted within training folds",
                "categorical_imputation": (
                    "most_frequent, fitted within training folds"
                ),
                "categorical_encoding": (
                    "OneHotEncoder, fitted within training folds"
                ),
                "classifier_coefficients": (
                    "fitted on training partition only"
                ),
                "classification_threshold": (
                    "selected from training-only OOF predictions"
                ),
            },
        },

        "model": (
            "L2-regularized LogisticRegression inside a scikit-learn Pipeline"
        ),

        "settings": {
            "random_state": RANDOM_STATE,
            "test_size": test_size,
            "cv_folds": CV_FOLDS,
            "primary_selection_metric": "average_precision (PR-AUC)",
            "threshold_selection_metric": (
                "balanced_accuracy on training-only OOF predictions"
            ),
            "threshold": threshold,
            "training_oof_balanced_accuracy_at_threshold": (
                oof_balanced_accuracy
            ),
            "best_parameters": json_safe(search.best_params_),
            "best_training_cv_average_precision": float(search.best_score_),
            "training_rows": len(train_idx),
            "test_rows": len(test_idx),
            "class_counts_all_rows": json_safe(class_counts),
            "seed": RANDOM_STATE,
        },

        "settings_chosen_by": (
            "5-fold stratified CV average precision on training rows selects "
            "L2 regularization strength (alpha) and class_weight. The decision "
            "threshold is selected by balanced accuracy on training-only OOF "
            "probabilities. No setting is selected on test rows."
        ),

        "baselines": {
            name: {
                "training_metrics": baseline_train_metrics[name],
                "test_metrics": baseline_metrics[name],
            }
            for name in baseline_metrics
        },

        "metrics": {
            "primary_test_metric": "PR-AUC",
            "training": train_metrics,
            "test": test_metrics,
        },

        "diagnosis": {
            "training_metrics": train_metrics,
            "test_metrics": test_metrics,
            "interpretation_note": (
                "Compare training and test metrics; the training metrics are "
                "in-sample diagnostics and may be optimistic."
            ),
        },

        "uncertainty": {
            "method": (
                f"paired bootstrap with {bootstrap_samples} resamples; "
                "resampling unit is asteroid_key (one independent row per asteroid)"
            ),
            "comparison": (
                "full L2 Logistic Regression model minus orbit_class_only baseline"
            ),
            "paired_differences_95": paired_uncertainty,
            "scope": (
                "uncertainty conditional on this held-out snapshot split; "
                "does not establish temporal or population-wide uncertainty"
            ),
        },

        "known_limits": [
            "NASA hazardous is a screening label, not an impact forecast.",
            "The dataset is a current snapshot, not a temporal validation sample.",
            "The target is imbalanced; accuracy alone is not an adequate primary metric.",
            "The held-out test set is a stratified entity holdout because there is one row per asteroid.",
            "The held-out test partition was inspected during earlier candidate-model experiments; results are not an untouched final test evaluation.",
            "Orbit class may confound associations with the target.",
            "Features cannot represent information absent from the approved training table.",
        ],
    }

    card_path = save_model_card(card)

    return {
        "model_path": model_path,
        "card_path": card_path,
        "predictions_path": predictions_path,
        "best_parameters": json_safe(search.best_params_),
        "cv_pr_auc": float(search.best_score_),
        "threshold": threshold,
        "training_metrics": train_metrics,
        "test_metrics": test_metrics,
        "baseline_metrics": baseline_metrics,
        "paired_uncertainty": paired_uncertainty,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the M7 leakage-aware asteroid hazard classifier."
    )

    parser.add_argument(
        "--run-id",
        default=os.environ.get("PIPELINE_RUN_ID"),
        help="Actual pipeline RUN_ID; supplied automatically by run_pipeline.py.",
    )

    parser.add_argument(
        "--run-time",
        help=argparse.SUPPRESS,
    )

    parser.add_argument(
        "--test-size",
        type=float,
        default=TEST_SIZE,
    )

    parser.add_argument(
        "--bootstrap-samples",
        type=int,
        default=DEFAULT_BOOTSTRAP_SAMPLES,
    )

    args = parser.parse_args(argv)

    try:
        result = train_and_evaluate(
            args.run_id,
            test_size=args.test_size,
            bootstrap_samples=args.bootstrap_samples,
        )

    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}")
        print(f"SUMMARY error={type(exc).__name__!r} ok=0")
        return 1

    print("\nTraining metrics (in-sample diagnostic):")

    for key, value in result["training_metrics"].items():
        print(f"  {key}: {value}")

    print(
        "\nHeld-out test metrics "
        "(partition inspected in earlier experiments):"
    )

    for key, value in result["test_metrics"].items():
        print(f"  {key}: {value}")

    print("\nBaseline test metrics:")

    for name, metrics in result["baseline_metrics"].items():
        print(f"  {name}: {metrics}")

    print(f"\nBest training CV PR-AUC: {result['cv_pr_auc']:.4f}")
    print(f"Chosen training-only threshold: {result['threshold']:.6f}")

    print("\nPaired bootstrap: model - orbit_class_only")

    for metric, values in result["paired_uncertainty"].items():
        print(
            f"  {metric}: {values['difference']:+.4f} "
            f"[{values['lower_95']}, {values['upper_95']}]"
        )

    print(
        "SUMMARY "
        f"model={result['model_path'].name} "
        f"card={result['card_path'].name} "
        f"predictions={result['predictions_path'].name} ok=1"
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
