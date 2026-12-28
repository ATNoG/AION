"""Unit tests for the explainability helpers (shap KernelSHAP + sklearn permutation importance)."""

import numpy as np
import pytest

from src.services.explainability import kernel_shap, permutation_importance

FEATURES = ["a", "b", "c"]


def _linear(X: np.ndarray) -> np.ndarray:
    # b is irrelevant; a matters most
    return 3.0 * X[:, 0] + 0.0 * X[:, 1] + 1.0 * X[:, 2]


def _neg_mse(y_true, y_pred):
    return -float(np.mean((y_true - y_pred) ** 2))


class TestKernelShap:
    def test_values_match_linear_model_exactly(self):
        rng = np.random.default_rng(0)
        background = rng.normal(size=(30, 3))
        x = np.array([[2.0, 5.0, -1.0]])

        values, expected = kernel_shap(_linear, background, x, n_samples=100)

        # For a linear model, SHAP value = coef * (x - mean(background))
        mean = background.mean(axis=0)
        np.testing.assert_allclose(values, [3.0 * (2.0 - mean[0]), 0.0, 1.0 * (-1.0 - mean[2])], atol=1e-6)
        assert expected == pytest.approx(_linear(background).mean())
        assert values.sum() + expected == pytest.approx(_linear(x)[0])

    def test_does_not_drop_features_beyond_ten(self):
        """shap's default l1_reg keeps only 10 features; all must get attributions."""
        n = 14
        coefs = np.arange(1, n + 1, dtype=float)
        background = np.zeros((10, n))
        x = np.ones((1, n))

        values, _ = kernel_shap(lambda X: X @ coefs, background, x, n_samples=500)

        assert np.all(np.abs(values) > 0)
        np.testing.assert_allclose(values, coefs, rtol=0.05)


class TestPermutationImportance:
    def test_ranks_relevant_features_and_ignores_irrelevant(self):
        rng = np.random.default_rng(0)
        X = rng.normal(size=(200, 3))
        y = _linear(X)

        result = permutation_importance(_linear, X, y, _neg_mse, FEATURES, n_repeats=5)

        # importance = baseline score - permuted score (higher = more important)
        assert result["a"]["mean"] > result["c"]["mean"] > 0
        assert result["b"]["mean"] == pytest.approx(0.0, abs=1e-9)

    def test_score_ignoring_y_true_works(self):
        """Anomaly path: score depends only on predictions (y is a dummy).

        Also guards argument order: if y_true/y_pred were swapped, the scorer
        would average the dummy zeros and every importance would be 0.
        """
        rng = np.random.default_rng(0)
        a = rng.normal(size=40)
        X = np.column_stack([a, rng.normal(size=40), a + 0.01 * rng.normal(size=40)])

        def recon_error(X_):
            # Like an autoencoder: error grows when the learned a~c relationship breaks.
            # Shuffling a or c breaks it; b plays no part.
            return (X_[:, 0] - X_[:, 2]) ** 2

        def scorer(y_true, y_pred):
            return -float(np.mean(y_pred))

        result = permutation_importance(recon_error, X, np.zeros(len(X)), scorer, FEATURES, n_repeats=3)

        assert result["a"]["mean"] > 0
        assert result["c"]["mean"] > 0
        assert result["b"]["mean"] == pytest.approx(0.0, abs=1e-9)

    def test_is_deterministic(self):
        rng = np.random.default_rng(0)
        X = rng.normal(size=(50, 3))
        y = _linear(X)

        r1 = permutation_importance(_linear, X, y, _neg_mse, FEATURES, n_repeats=3)
        r2 = permutation_importance(_linear, X, y, _neg_mse, FEATURES, n_repeats=3)
        assert r1 == r2
