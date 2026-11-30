from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Callable, Mapping

from .task_spec import TaskSpec, ConstraintSpec


@dataclass
class Evaluation:
    metrics: dict[str, float]
    constraints: dict[str, float] = field(default_factory=dict)
    valid: bool = True
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass
class OptimizationResult:
    success: bool
    feasible: bool
    design: dict[str, float]
    evaluation: Evaluation | None
    objective_value: float | None
    method: str
    message: str
    iterations: int = 0
    evaluations: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)
    baseline_objective_value: float | None = None
    improvement_percent: float | None = None
    selected_from: str = "search"

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "feasible": self.feasible,
            "design": dict(self.design),
            "metrics": dict(self.evaluation.metrics) if self.evaluation else {},
            "constraint_values": dict(self.evaluation.constraints) if self.evaluation else {},
            "objective_value": self.objective_value,
            "baseline_objective_value": self.baseline_objective_value,
            "improvement_percent": self.improvement_percent,
            "selected_from": self.selected_from,
            "method": self.method,
            "message": self.message,
            "iterations": self.iterations,
            "evaluations": self.evaluations,
            "history": list(self.history),
            "diagnostics": dict(self.evaluation.diagnostics) if self.evaluation else {},
        }


Evaluator = Callable[[Mapping[str, float]], Evaluation | Mapping[str, Any]]


class OptimizationProblem:
    """Generic constrained optimizer around a CAD geometry evaluator.

    The evaluator rebuilds a CAD candidate and returns measured metrics. The
    optimizer never assumes a specific CAD feature type and never treats an
    invalid geometry as a feasible candidate. The best feasible candidate seen
    during the entire search (including the baseline) is returned, not blindly
    the optimizer's last vector.
    """

    def __init__(self, task: TaskSpec, evaluator: Evaluator):
        if not isinstance(task, TaskSpec):
            raise TypeError("task must be a TaskSpec.")
        if not callable(evaluator):
            raise TypeError("evaluator must be callable.")
        self.task = task
        self.evaluator = evaluator
        self.variables = tuple(task.variables)
        self._cache: dict[tuple[tuple[str, float], ...], Evaluation] = {}
        self._history: list[dict[str, Any]] = []
        self._calls = 0
        self._required_metrics: set[str] = set()
        self._required_constraints: set[str] = set()
        self._objective_direction = -1.0 if task.objective.direction == "maximize" else 1.0
        self._best_feasible: tuple[float, dict[str, float], Evaluation] | None = None

    def _decode(self, vector) -> dict[str, float]:
        if len(vector) != len(self.variables):
            raise ValueError(f"Expected {len(self.variables)} optimization values, got {len(vector)}.")
        design: dict[str, float] = {}
        for spec, raw in zip(self.variables, vector):
            try:
                number = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Variable {spec.name!r} has a non-numeric candidate value.") from exc
            if not math.isfinite(number):
                raise ValueError(f"Variable {spec.name!r} has a non-finite candidate value.")
            value = min(spec.upper, max(spec.lower, number))
            if spec.kind in ("integer", "binary"):
                value = float(min(int(spec.upper), max(int(spec.lower), round(value))))
            design[spec.name] = float(value)
        return design

    def _cache_key(self, design: Mapping[str, float]) -> tuple[tuple[str, float], ...]:
        return tuple(
            (spec.name, float(design[spec.name]) if spec.kind != "continuous" else round(float(design[spec.name]), 12))
            for spec in self.variables
        )

    @staticmethod
    def _normalize_numeric_map(raw: Any, label: str) -> dict[str, float]:
        if not isinstance(raw, Mapping):
            raise ValueError(f"Evaluator {label} must be a mapping.")
        normalized: dict[str, float] = {}
        for key, value in raw.items():
            name = str(key).strip()
            if not name:
                raise ValueError(f"Evaluator returned an empty {label} key.")
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Evaluator returned a non-numeric {label} value for {name!r}.") from exc
            if not math.isfinite(number):
                raise ValueError(f"Evaluator returned a non-finite {label} value for {name!r}.")
            normalized[name] = number
        return normalized

    def _evaluate(self, vector) -> Evaluation:
        design = self._decode(vector)
        key = self._cache_key(design)
        if key in self._cache:
            return self._cache[key]

        try:
            raw = self.evaluator(design)
            if isinstance(raw, Evaluation):
                metrics = self._normalize_numeric_map(raw.metrics, "metrics")
                constraints = self._normalize_numeric_map(raw.constraints, "constraints")
                valid = bool(raw.valid)
                diagnostics = dict(raw.diagnostics) if isinstance(raw.diagnostics, Mapping) else {
                    "diagnostic_warning": "Evaluator diagnostics were not a mapping."
                }
            elif isinstance(raw, Mapping):
                metrics = self._normalize_numeric_map(raw.get("metrics", {}), "metrics")
                constraints = self._normalize_numeric_map(raw.get("constraints", {}), "constraints")
                valid = bool(raw.get("valid", True))
                raw_diagnostics = raw.get("diagnostics", {})
                diagnostics = dict(raw_diagnostics) if isinstance(raw_diagnostics, Mapping) else {
                    "diagnostic_warning": "Evaluator diagnostics were not a mapping."
                }
            else:
                raise TypeError("Evaluator must return Evaluation or a mapping.")

            missing_metrics = sorted(self._required_metrics - set(metrics))
            missing_constraints = sorted(self._required_constraints - set(constraints))
            if missing_metrics or missing_constraints:
                valid = False
                diagnostics["missing_evaluation_fields"] = {
                    "metrics": missing_metrics,
                    "constraints": missing_constraints,
                }
            result = Evaluation(metrics, constraints, valid, diagnostics)
        except Exception as exc:
            # CAD rebuilds often fail for geometrically invalid candidates.
            # Convert that into a rejected candidate, not a crashed search.
            result = Evaluation(
                metrics={}, constraints={}, valid=False,
                diagnostics={"evaluation_error": f"{type(exc).__name__}: {exc}"},
            )

        self._cache[key] = result
        self._calls += 1
        self._history.append({
            "evaluation": self._calls,
            "design": dict(design),
            "metrics": dict(result.metrics),
            "constraints": dict(result.constraints),
            "valid": result.valid,
            "diagnostics": dict(result.diagnostics),
        })
        self._consider_feasible(design, result)
        return result

    def _objective_value(self, evaluation: Evaluation) -> float | None:
        objective = self.task.objective
        if objective.aggregation == "weighted_mean":
            weights = objective.weights
            if not weights or any(name not in evaluation.metrics for name in weights):
                return None
            total_weight = sum(weights.values())
            if total_weight <= 0:
                return None
            value = sum(weight * evaluation.metrics[name] for name, weight in weights.items()) / total_weight
        else:
            names = objective.metric_names
            if any(name not in evaluation.metrics for name in names):
                return None
            values = [evaluation.metrics[name] for name in names]
            if objective.aggregation == "minimum":
                value = min(values)
            elif objective.aggregation == "maximum":
                value = max(values)
            elif objective.aggregation == "mean":
                value = sum(values) / len(values)
            elif objective.aggregation == "single":
                if len(values) != 1:
                    return None
                value = values[0]
            else:  # defensive: ObjectiveSpec already validates this
                return None
        if value is None or not math.isfinite(float(value)):
            return None
        return float(value)

    def _constraint_residual(self, spec: ConstraintSpec, evaluation: Evaluation) -> float:
        if spec.metric not in evaluation.constraints:
            raise KeyError(
                f"Evaluator did not return constraint metric {spec.metric!r} "
                f"required by constraint {spec.name!r}."
            )
        actual = evaluation.constraints[spec.metric]
        if spec.relation == "<=":
            return spec.value - actual + spec.tolerance
        if spec.relation == ">=":
            return actual - spec.value + spec.tolerance
        return spec.tolerance - abs(actual - spec.value)

    def _feasible(self, evaluation: Evaluation) -> bool:
        if not evaluation.valid or self._objective_value(evaluation) is None:
            return False
        for spec in self.task.constraints:
            if not spec.hard:
                continue
            try:
                if self._constraint_residual(spec, evaluation) < -1e-8:
                    return False
            except KeyError:
                return False
        return True

    def _consider_feasible(self, design: Mapping[str, float], evaluation: Evaluation) -> None:
        if not self._feasible(evaluation):
            return
        value = self._objective_value(evaluation)
        if value is None:
            return
        score = self._objective_direction * value
        if self._best_feasible is None or score < self._best_feasible[0] - 1e-12:
            self._best_feasible = (score, dict(design), evaluation)

    def solve(
        self,
        *,
        method: str = "SLSQP",
        max_iterations: int = 200,
        seed: int = 42,
        population_size: int = 12,
    ) -> OptimizationResult:
        blockers = self.task.validate_for_execution()
        if blockers:
            raise ValueError("TaskSpec is not executable: " + "; ".join(blockers))
        if isinstance(max_iterations, bool) or not isinstance(max_iterations, int) or max_iterations < 1:
            raise ValueError("max_iterations must be a positive integer.")
        if isinstance(population_size, bool) or not isinstance(population_size, int) or population_size < 1:
            raise ValueError("population_size must be a positive integer.")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer.")
        if method not in ("SLSQP", "differential_evolution"):
            raise ValueError("method must be SLSQP or differential_evolution.")
        if method == "SLSQP" and any(v.kind != "continuous" for v in self.variables):
            raise ValueError("SLSQP cannot safely optimize integer/binary variables; use differential_evolution.")

        try:
            from scipy.optimize import NonlinearConstraint, differential_evolution, minimize
        except ImportError as exc:
            raise RuntimeError("SciPy is required for optimization.") from exc

        self._cache.clear()
        self._history.clear()
        self._calls = 0
        self._best_feasible = None
        objective = self.task.objective
        self._objective_direction = -1.0 if objective.direction == "maximize" else 1.0
        self._required_metrics = set(objective.metric_names)
        self._required_constraints = {item.metric for item in self.task.constraints}

        bounds = [(v.lower, v.upper) for v in self.variables]
        x0 = [v.initial for v in self.variables]

        # Fail before entering SciPy if the baseline cannot be measured. A
        # geometrically valid but constraint-infeasible baseline may still be
        # repaired by the optimizer, so it is not rejected here.
        baseline = self._evaluate(x0)
        if not baseline.valid:
            raise ValueError(
                "Initial CAD design failed evaluation or is missing required measurements; "
                f"refusing to optimize an unverified baseline. Diagnostics: {baseline.diagnostics}"
            )
        if self._objective_value(baseline) is None:
            raise ValueError("Evaluator did not return the objective metric(s) required by TaskSpec.")

        direction = self._objective_direction
        baseline_value_for_scale = self._objective_value(baseline)
        objective_scale = max(abs(float(baseline_value_for_scale)), 1.0)

        def scalar_objective(vector):
            ev = self._evaluate(vector)
            value = self._objective_value(ev)
            if not ev.valid or value is None:
                return 1e30
            penalty = 0.0
            for constraint in self.task.constraints:
                try:
                    violation = max(0.0, -self._constraint_residual(constraint, ev))
                except KeyError:
                    violation = 1e6
                scale = max(1.0, abs(constraint.value))
                penalty_factor = 1e8 if constraint.hard else 1e4
                penalty += scale * violation * violation * penalty_factor
            # Normalize the objective so hard/soft constraint penalties do not
            # become meaningless merely because the measured unit is mm^4,
            # Pa, kg or another large/small-scale engineering quantity.
            return direction * (value / objective_scale) + penalty

        def constraint_fun(spec: ConstraintSpec):
            def evaluate_residual(vector):
                ev = self._evaluate(vector)
                if not ev.valid:
                    return -1e12
                try:
                    return self._constraint_residual(spec, ev)
                except KeyError:
                    return -1e12
            return evaluate_residual

        hard_constraints = [
            {"type": "ineq", "fun": constraint_fun(c)}
            for c in self.task.constraints if c.hard
        ]

        if method == "SLSQP":
            result = minimize(
                scalar_objective, x0, method="SLSQP", bounds=bounds,
                constraints=hard_constraints,
                options={"maxiter": max_iterations, "ftol": 1e-9, "disp": False},
            )
            vector = result.x
        else:
            # Differential evolution must receive hard constraints explicitly.
            # A fixed scalar penalty alone is not reliable for engineering
            # metrics whose natural scale may vary by many orders of magnitude.
            de_constraints = tuple(
                NonlinearConstraint(constraint_fun(c), 0.0, float("inf"))
                for c in self.task.constraints if c.hard
            )
            result = differential_evolution(
                scalar_objective, bounds, seed=seed, maxiter=max_iterations,
                popsize=population_size, polish=False, updating="immediate",
                workers=1, tol=1e-7, constraints=de_constraints,
                x0=x0,
            )
            vector = result.x

        final_evaluation = self._evaluate(vector)
        baseline_value = self._objective_value(baseline)
        feasible = self._best_feasible is not None
        selected_from = "search"

        if feasible:
            _, selected_design, selected_evaluation = self._best_feasible
            selected_from = "baseline" if all(
                abs(selected_design[item.name] - item.initial) <= 1e-12
                for item in self.variables
            ) else "search"
        else:
            selected_design = self._decode(vector)
            selected_evaluation = final_evaluation

        selected_value = self._objective_value(selected_evaluation)
        improvement = None
        if baseline_value is not None and selected_value is not None and abs(baseline_value) > 1e-15:
            improvement = (
                (selected_value - baseline_value) / abs(baseline_value) * 100.0
                if objective.direction == "maximize"
                else (baseline_value - selected_value) / abs(baseline_value) * 100.0
            )

        converged = bool(getattr(result, "success", False))
        iterations = int(getattr(result, "nit", 0))
        message = str(getattr(result, "message", "Optimization completed."))
        if feasible and selected_from == "baseline":
            message += "; returned the best feasible candidate, which is the original baseline"
        elif feasible and selected_value is not None and baseline_value is not None and improvement is not None and improvement <= 1e-9:
            message += "; no feasible improvement over the baseline was found"
        if not feasible:
            message += "; no feasible candidate was found, final candidate is returned for diagnosis only"

        return OptimizationResult(
            success=converged and feasible,
            feasible=feasible,
            design=dict(selected_design),
            evaluation=selected_evaluation,
            objective_value=selected_value,
            method=method,
            message=message,
            iterations=iterations,
            evaluations=self._calls,
            history=list(self._history),
            baseline_objective_value=baseline_value,
            improvement_percent=improvement,
            selected_from=selected_from,
        )
