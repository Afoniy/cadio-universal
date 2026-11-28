from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence
import numpy as np


@dataclass
class AdamResult:
    x: np.ndarray
    success: bool
    status: int
    message: str
    nit: int
    nfev: int


def projected_adam(
    fun: Callable[[np.ndarray], float],
    x0: Sequence[float],
    bounds: Sequence[tuple[float, float]],
    constraints: Callable[[np.ndarray], np.ndarray],
    *,
    steps: int = 200,
    learning_rate: float = 0.04,
    beta1: float = 0.9,
    beta2: float = 0.999,
    eps: float = 1e-8,
    finite_difference_step: float = 1e-4,
    patience: int = 35,
) -> AdamResult:
    """Projected Adam with bounded central/one-sided finite differences.

    Variables are normalized to [0,1] internally. Every proposed point is
    projected onto box bounds and backtracked toward the last feasible point
    until all supplied inequality constraints are satisfied. This is the
    educational Python baseline, not a claim of global convergence.
    """
    if not bounds:
        raise ValueError("Projected Adam needs at least one parameter.")
    lower = np.asarray([b[0] for b in bounds], dtype=float)
    upper = np.asarray([b[1] for b in bounds], dtype=float)
    if np.any(~np.isfinite(lower)) or np.any(~np.isfinite(upper)) or np.any(upper < lower):
        raise ValueError("Invalid finite-difference bounds.")
    scale = np.where(upper > lower, upper - lower, 1.0)
    x0 = np.asarray(x0, dtype=float)
    if x0.shape != lower.shape:
        raise ValueError("x0 length does not match bounds.")

    def to_unit(x: np.ndarray) -> np.ndarray:
        return np.clip((x - lower) / scale, 0.0, 1.0)

    def to_physical(u: np.ndarray) -> np.ndarray:
        return lower + np.clip(u, 0.0, 1.0) * scale

    u = to_unit(x0)
    x = to_physical(u)
    c0 = np.asarray(constraints(x), dtype=float)
    if c0.size and float(np.min(c0)) < -1e-7:
        raise ValueError("Projected Adam initial point is infeasible.")

    m = np.zeros_like(u)
    v = np.zeros_like(u)
    nfev = 0
    best_u = u.copy()
    best_value = float(fun(to_physical(u))); nfev += 1
    current_value = best_value
    no_improve = 0

    for iteration in range(1, int(steps) + 1):
        grad = np.zeros_like(u)
        for j in range(len(u)):
            up = u.copy(); um = u.copy()
            up[j] = min(1.0, u[j] + finite_difference_step)
            um[j] = max(0.0, u[j] - finite_difference_step)
            if up[j] > u[j] and um[j] < u[j]:
                fp = float(fun(to_physical(up))); fm = float(fun(to_physical(um))); nfev += 2
                grad[j] = (fp - fm) / (up[j] - um[j])
            elif up[j] > u[j]:
                fp = float(fun(to_physical(up))); nfev += 1
                grad[j] = (fp - current_value) / (up[j] - u[j])
            elif um[j] < u[j]:
                fm = float(fun(to_physical(um))); nfev += 1
                grad[j] = (current_value - fm) / (u[j] - um[j])

        m = beta1 * m + (1.0 - beta1) * grad
        v = beta2 * v + (1.0 - beta2) * (grad * grad)
        mhat = m / (1.0 - beta1 ** iteration)
        vhat = v / (1.0 - beta2 ** iteration)
        proposal = np.clip(u - learning_rate * mhat / (np.sqrt(vhat) + eps), 0.0, 1.0)

        # Feasibility projection by backtracking along the proposed segment.
        accepted = None
        alpha = 1.0
        for _ in range(24):
            candidate_u = np.clip(u + alpha * (proposal - u), 0.0, 1.0)
            candidate_x = to_physical(candidate_u)
            cv = np.asarray(constraints(candidate_x), dtype=float)
            if not cv.size or float(np.min(cv)) >= -1e-7:
                accepted = candidate_u
                break
            alpha *= 0.5
        if accepted is None:
            no_improve += 1
            if no_improve >= patience:
                break
            continue
        u = accepted
        x = to_physical(u)
        value = float(fun(x)); nfev += 1
        current_value = value
        if np.isfinite(value) and value < best_value - 1e-12:
            best_value = value
            best_u = u.copy()
            no_improve = 0
        else:
            no_improve += 1
        if no_improve >= patience:
            break

    return AdamResult(
        x=to_physical(best_u), success=True, status=0,
        message="Projected Adam stopped at the best feasible point.",
        nit=iteration if steps else 0, nfev=nfev,
    )
