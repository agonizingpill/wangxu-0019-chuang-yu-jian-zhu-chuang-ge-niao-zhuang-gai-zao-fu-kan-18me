"""Estimate observed counts at a stated effort using a Poisson boosting model.

Model hyper-parameters are owned by a registered ``model_versions`` row so the
production baseline and candidate versions can be fitted with identical code
but different settings. Training only ever receives the reference cohort;
blind-test records are never passed into :func:`fit_model` or :func:`estimate`.
"""
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from domain.catalog import Glazing

# Baseline production parameters. Monotonic constraints are fixed domain rules
# (reflectance and effort raise risk, greenery distance lowers it) and are not
# overridable by candidate parameters.
BASELINE_PARAMS = {"max_iter": 70, "max_leaf_nodes": 8, "min_samples_leaf": 6}
MONOTONIC = [1, -1, 1, 0, 0, 0]


def features(record, minutes):
    return [
        record["reflectance"], record["greenery_distance_m"], minutes,
        *[int(record["glazing"] == material.value) for material in Glazing],
    ]


def _matrix(records):
    return np.array([features(row, row["exposure_minutes"]) for row in records])


def fit_model(records, counts, params):
    return HistGradientBoostingRegressor(
        loss="poisson",
        max_iter=int(params["max_iter"]),
        max_leaf_nodes=int(params["max_leaf_nodes"]),
        min_samples_leaf=int(params["min_samples_leaf"]),
        monotonic_cst=MONOTONIC,
        random_state=31,
    ).fit(_matrix(records), counts)


def predict(model, pane, minutes):
    return float(model.predict([features(pane, minutes)])[0])


def estimate(pane, minutes, records):
    """Fit and predict with the baseline parameters (legacy single-model path)."""
    counts = [row["incidents"] for row in records]
    return predict(fit_model(records, counts, BASELINE_PARAMS), pane, minutes)
