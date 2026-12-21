"""
Model-agnostic explainability helpers.

Thin wrappers over open-source libraries so the rest of the service does not
depend on a specific explainer API:
  - KernelSHAP local attributions      -> shap (MIT)
  - Permutation feature importance     -> scikit-learn (BSD-3)

All functions treat the model as a black box: predict_fn maps a 2D numpy array
(n_samples, n_features) to a 1D array of scalar outputs.
"""

from collections.abc import Callable, Sequence

import numpy as np

PredictFn = Callable[[np.ndarray], np.ndarray]
ScoreFn = Callable[[np.ndarray, np.ndarray], float]


def kernel_shap(
    predict_fn: PredictFn,
    background: np.ndarray,
    x: np.ndarray,
    n_samples: int = 200,
) -> tuple[np.ndarray, float]:
    """
    Explain one instance with KernelSHAP.

    Args:
        predict_fn: Black-box model, (n, n_features) -> (n,).
        background: Reference data, (n_background, n_features).
        x: Instance to explain, (n_features,) or (1, n_features).
        n_samples: Number of model evaluations (coalitions) to sample.

    Returns:
        (shap_values of shape (n_features,), expected_value).
        shap_values.sum() + expected_value == predict_fn(x).
    """
    import shap

    x = np.atleast_2d(x)
    explainer = shap.KernelExplainer(predict_fn, background)
    # l1_reg=False: no feature selection. shap's default ("num_features(10)")
    # would silently zero all but 10 features for models with more inputs.
    values = explainer.shap_values(x, nsamples=n_samples, l1_reg=False, silent=True)
    values = np.asarray(values, dtype=float).reshape(-1)
    expected_value = float(np.ravel(explainer.expected_value)[0])
    return values, expected_value


class _BlackBoxEstimator:
    """Minimal estimator shim so sklearn's permutation_importance accepts a predict function."""

    def __init__(self, predict_fn: PredictFn):
        self.predict_fn = predict_fn

    def fit(self, X, y=None):
        return self

    def predict(self, X):
        return self.predict_fn(np.asarray(X))


def permutation_importance(
    predict_fn: PredictFn,
    X: np.ndarray,
    y: np.ndarray,
    score_fn: ScoreFn,
    feature_names: Sequence[str],
    n_repeats: int = 5,
    random_state: int | None = 0,
) -> dict[str, dict[str, float]]:
    """
    Permutation feature importance.

    importance = score(original) - score(feature column shuffled), so with a
    higher-is-better score_fn, larger values mean more important features.

    Args:
        predict_fn: Black-box model, (n, n_features) -> (n,).
        X: Evaluation inputs, (n, n_features).
        y: Targets, (n,). May be a dummy if score_fn ignores it.
        score_fn: score_fn(y_true, y_pred) -> float, higher is better.
        feature_names: One name per column of X.
        n_repeats: Shuffles per feature.
        random_state: Seed for reproducible shuffles.

    Returns:
        {feature_name: {"mean": float, "std": float}}
    """
    from sklearn.inspection import permutation_importance as _sk_permutation_importance

    def scoring(estimator, X_, y_):
        return score_fn(np.asarray(y_), np.asarray(estimator.predict(X_)))

    result = _sk_permutation_importance(
        _BlackBoxEstimator(predict_fn),
        np.asarray(X),
        np.asarray(y),
        scoring=scoring,
        n_repeats=n_repeats,
        random_state=random_state,
    )
    return {
        name: {"mean": float(m), "std": float(s)}
        for name, m, s in zip(feature_names, result.importances_mean, result.importances_std)
    }
