"""Fitting a Duration to its runs (execution-model.md 17.11): a Value whole, a Formula's Learnable parameters the runs
determine; robust, recent runs weighing more, within physical bounds (a parameter stays positive)."""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
from scipy.optimize import least_squares

from aas_model.submodel_templates.learned_durations import MIN_TAILS

HALF_LIFE_DAYS = 14.0
MAX_ERROR = 0.25   # a parameter whose standard error is a larger share of it is not determined: its authored value stands
QUANTILES = {"P05": 0.05, "P25": 0.25, "P50": 0.5, "P75": 0.75, "P95": 0.95}


@dataclass
class Fit:
    residual: str                      # Duration, Difference or Ratio
    quantiles: dict                    # P50 always; the others from MIN_TAILS runs on
    mean: float
    std: float
    count: int
    parameters: dict = field(default_factory=dict)   # argument index -> fitted value
    notes: list = field(default_factory=list)        # what the checks found (a residual against an input, ...)


def weights(starts_ns: np.ndarray, half_life_days: float = HALF_LIFE_DAYS) -> np.ndarray:
    age_days = (starts_ns.max() - starts_ns) / 86400e9
    return 0.5 ** (age_days / half_life_days)


def weighted_quantile(values: np.ndarray, w: np.ndarray, q: float) -> float:
    order = np.argsort(values)
    v, cw = values[order], np.cumsum(w[order])
    return float(np.interp(q * cw[-1], cw - w[order] / 2, v))


def summary(values: np.ndarray, w: np.ndarray) -> tuple[dict, float, float]:
    quantiles = {name: weighted_quantile(values, w, q) for name, q in QUANTILES.items()
                 if name == "P50" or len(values) >= MIN_TAILS}
    mean = float(np.average(values, weights=w))
    std = float(np.sqrt(np.average((values - mean) ** 2, weights=w)))
    return quantiles, mean, std


def fit_value(seconds: np.ndarray, starts_ns: np.ndarray) -> Fit:
    w = weights(starts_ns)
    quantiles, mean, std = summary(seconds, w)
    return Fit("Duration", quantiles, mean, std, len(seconds))


def precise(result, authored: np.ndarray, runs: int) -> bool:
    """Whether every fitted parameter's standard error is within MAX_ERROR of it (of its authored value where that is
    larger: one near zero need not be known to a share of itself)."""
    if runs <= len(result.x):
        return False
    variance = 2 * result.cost / (runs - len(result.x))
    errors = np.sqrt(np.diag(np.linalg.inv(result.jac.T @ result.jac)) * variance)
    return bool(np.all(errors <= MAX_ERROR * np.maximum(np.abs(result.x), np.abs(authored))))


def rest(evaluate, arguments: list[np.ndarray], fitted: Fit, seconds: np.ndarray, starts_ns: np.ndarray) -> Fit:
    """`fitted`'s parameters kept, its residual that of these runs: one resource's own, on what it shares with others."""
    args = list(arguments)
    for i, value in fitted.parameters.items():
        args[i] = value
    predicted = np.broadcast_to(evaluate(args), seconds.shape)
    values = seconds / np.maximum(predicted, 1e-9) if fitted.residual == "Ratio" else seconds - predicted
    quantiles, mean, std = summary(values, weights(starts_ns))
    return Fit(fitted.residual, quantiles, mean, std, len(seconds), fitted.parameters, list(fitted.notes))


def fit_formula(evaluate, arguments: list[np.ndarray], learnable: list[int], seconds: np.ndarray,
                starts_ns: np.ndarray, rtol: float = 1e-6) -> Fit:
    """`evaluate(args)` is the Formula; `arguments` its values per run (constants broadcast); `learnable` the indices
    of the arguments that may be fitted (their authored values the start). The largest set of them the runs determine
    is fitted (the Jacobian's rank, and each parameter's standard error within MAX_ERROR: few noisy runs over like
    distances trade a speed against an overhead); the residual's kind follows its spread."""
    w = weights(starts_ns)
    sw = np.sqrt(w)
    authored = {i: float(np.atleast_1d(arguments[i])[0]) for i in learnable}

    def model(theta, free):
        args = list(arguments)
        for i, value in zip(free, theta):
            args[i] = value
        return np.broadcast_to(evaluate(args), seconds.shape)

    best = None
    for k in range(len(learnable), 0, -1):
        for free in combinations(learnable, k):
            x0 = np.array([authored[i] for i in free])
            result = least_squares(lambda t: sw * (model(t, free) - seconds), x0, loss="soft_l1",
                                   f_scale=max(float(np.std(seconds)), 1e-3), bounds=(1e-9, np.inf),
                                   x_scale=np.abs(x0) + 1e-9)
            singular = np.linalg.svd(result.jac * (np.abs(result.x) + 1e-12), compute_uv=False)  # relative
            if singular.size and singular.min() > rtol * singular.max() and result.success and precise(result, x0, len(seconds)):
                cost = float(result.cost)
                if best is None or cost < best[0] - 1e-12:
                    best = (cost, free, result.x)
        if best is not None:
            break
    notes = []
    parameters = {}
    if best is None:
        notes.append("no parameter is determined by the runs: the authored values stand")
        predicted = model(np.array([]), ())
    else:
        _, free, theta = best
        parameters = {i: float(v) for i, v in zip(free, theta)}
        predicted = model(theta, free)
        for i in learnable:
            if i not in parameters:
                notes.append(f"argument {i} is not determined by the runs: its authored value stands")
    difference = seconds - predicted
    order = np.argsort(predicted)
    low, high = difference[order[: len(order) // 2]], difference[order[len(order) // 2:]]
    ratio_kind = len(seconds) >= 10 and np.ptp(predicted) > 1e-9 and np.std(high) > 1.5 * max(np.std(low), 1e-9)
    if ratio_kind:
        residual, values = "Ratio", seconds / np.maximum(predicted, 1e-9)
    else:
        residual, values = "Difference", difference
    quantiles, mean, std = summary(values, w)
    return Fit(residual, quantiles, mean, std, len(seconds), parameters, notes)


def correlations(residuals: np.ndarray, features: dict[str, np.ndarray]) -> list[str]:
    """The level-2 check: which recorded input or state the residual follows (|r| above 0.5), for the author to read."""
    found = []
    for name, values in features.items():
        if len(values) >= 5 and np.ptp(values) > 0 and np.ptp(residuals) > 0:
            r = float(np.corrcoef(values, residuals)[0, 1])
            if abs(r) > 0.5:
                found.append(f"the residual follows {name} (r = {r:.2f})")
    return found
