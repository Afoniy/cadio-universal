from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from collections.abc import Mapping
from typing import Any, Literal


VariableKind = Literal["continuous", "integer", "binary"]
Relation = Literal["<=", ">=", "=="]
Direction = Literal["maximize", "minimize"]


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number, not bool.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number.")
    return number


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    return value.strip()


@dataclass(frozen=True)
class ObjectiveSpec:
    metric: str = "area_moment_of_inertia"
    direction: Direction = "maximize"
    axis: str = "Y"
    section_axis: str | None = None
    aggregation: str = "minimum"
    weights: dict[str, float] = field(default_factory=dict)
    metrics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "metric", _required_text(self.metric, "Objective metric"))
        if self.direction not in ("maximize", "minimize"):
            raise ValueError("Objective direction must be maximize or minimize.")

        axis = _required_text(self.axis, "Objective axis").upper()
        if axis not in ("X", "Y", "Z"):
            raise ValueError("Objective axis must be X, Y or Z.")
        object.__setattr__(self, "axis", axis)

        if self.section_axis is not None:
            section_axis = _required_text(self.section_axis, "section_axis").upper()
            if section_axis not in ("X", "Y", "Z"):
                raise ValueError("section_axis must be X, Y, Z or None.")
            if section_axis == axis:
                raise ValueError("The bending axis and section axis must be different.")
            object.__setattr__(self, "section_axis", section_axis)

        if self.aggregation not in ("minimum", "mean", "maximum", "weighted_mean", "single"):
            raise ValueError(f"Unsupported aggregation: {self.aggregation!r}")
        if not isinstance(self.weights, Mapping):
            raise ValueError("Objective weights must be a mapping of metric names to weights.")
        normalized: dict[str, float] = {}
        for name, raw_weight in self.weights.items():
            key = _required_text(name, "Objective weight metric name")
            if key in normalized:
                raise ValueError(f"Duplicate objective weight metric: {key!r}.")
            weight = _finite_number(raw_weight, f"Objective weight {key!r}")
            if weight < 0:
                raise ValueError("Objective weights must be non-negative.")
            normalized[key] = weight
        object.__setattr__(self, "weights", normalized)

        raw_metrics = self.metrics
        if isinstance(raw_metrics, str):
            raw_metrics = (raw_metrics,)
        try:
            metric_names = tuple(_required_text(name, "Objective metric name") for name in raw_metrics)
        except TypeError as exc:
            raise ValueError("Objective metrics must be a sequence of metric names.") from exc
        if len(metric_names) != len(set(metric_names)):
            raise ValueError("Objective metric names must be unique.")
        if self.aggregation == "single" and len(metric_names or (self.metric,)) != 1:
            raise ValueError("single aggregation requires exactly one objective metric.")
        if self.aggregation == "weighted_mean" and metric_names and set(metric_names) != set(normalized):
            raise ValueError("For weighted_mean, metrics must match the weight keys exactly when metrics are specified.")
        object.__setattr__(self, "metrics", metric_names)

    @property
    def metric_names(self) -> tuple[str, ...]:
        """The concrete evaluator metrics consumed by this objective."""
        if self.aggregation == "weighted_mean":
            return tuple(self.weights)
        return self.metrics or (self.metric,)


@dataclass(frozen=True)
class DesignVariableSpec:
    name: str
    target: str
    parameter: str
    lower: float
    upper: float
    initial: float
    kind: VariableKind = "continuous"
    unit: str | None = "mm"
    description: str = ""

    def __post_init__(self) -> None:
        for field_name in ("name", "target", "parameter"):
            object.__setattr__(self, field_name, _required_text(getattr(self, field_name), f"Variable {field_name}"))
        if self.kind not in ("continuous", "integer", "binary"):
            raise ValueError(f"Unsupported variable kind: {self.kind!r}")
        lower = _finite_number(self.lower, f"Variable {self.name!r} lower bound")
        upper = _finite_number(self.upper, f"Variable {self.name!r} upper bound")
        initial = _finite_number(self.initial, f"Variable {self.name!r} initial value")
        if lower > upper:
            raise ValueError(f"Variable {self.name!r}: lower bound exceeds upper bound.")
        if not lower <= initial <= upper:
            raise ValueError(f"Variable {self.name!r}: initial value is outside its bounds.")
        if self.kind in ("integer", "binary"):
            integer_values = (lower, upper, initial)
            if any(not value.is_integer() for value in integer_values):
                raise ValueError(f"Variable {self.name!r}: integer/binary bounds and initial value must be integral.")
        if self.kind == "binary" and (lower, upper) != (0.0, 1.0):
            raise ValueError("Binary variables must have bounds [0, 1].")
        if self.unit is not None and not isinstance(self.unit, str):
            raise ValueError(f"Variable {self.name!r} unit must be a string or None.")
        if not isinstance(self.description, str):
            raise ValueError(f"Variable {self.name!r} description must be a string.")
        object.__setattr__(self, "lower", lower)
        object.__setattr__(self, "upper", upper)
        object.__setattr__(self, "initial", initial)


@dataclass(frozen=True)
class ConstraintSpec:
    name: str
    metric: str
    relation: Relation
    value: float
    tolerance: float = 0.0
    hard: bool = True
    unit: str | None = None
    description: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _required_text(self.name, "Constraint name"))
        object.__setattr__(self, "metric", _required_text(self.metric, "Constraint metric"))
        if self.relation not in ("<=", ">=", "=="):
            raise ValueError(f"Unsupported constraint relation: {self.relation!r}")
        value = _finite_number(self.value, f"Constraint {self.name!r} value")
        tolerance = _finite_number(self.tolerance, f"Constraint {self.name!r} tolerance")
        if tolerance < 0:
            raise ValueError("Constraint tolerance must be non-negative.")
        if not isinstance(self.hard, bool):
            raise ValueError("Constraint hard flag must be bool.")
        if self.unit is not None and not isinstance(self.unit, str):
            raise ValueError("Constraint unit must be a string or None.")
        if not isinstance(self.description, str):
            raise ValueError("Constraint description must be a string.")
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "tolerance", tolerance)


@dataclass(frozen=True)
class TaskSpec:
    """Validated, serializable engineering optimization request.

    TaskSpec is the contract between natural-language interpretation,
    geometry adapters, objective functions and the optimizer. It is not itself
    proof that a requested feature can be recognized or modified.
    """

    objective: ObjectiveSpec = field(default_factory=ObjectiveSpec)
    variables: tuple[DesignVariableSpec, ...] = ()
    constraints: tuple[ConstraintSpec, ...] = ()
    permitted_operations: tuple[str, ...] = ("modify_existing",)
    source_prompt: str = ""
    assumptions: tuple[str, ...] = ()
    unsupported_requirements: tuple[str, ...] = ()
    schema_version: str = "1.0"

    def __post_init__(self) -> None:
        if not isinstance(self.objective, ObjectiveSpec):
            raise ValueError("Task objective must be an ObjectiveSpec.")
        variables = tuple(self.variables)
        constraints = tuple(self.constraints)
        if any(not isinstance(item, DesignVariableSpec) for item in variables):
            raise ValueError("Task variables must contain only DesignVariableSpec objects.")
        if any(not isinstance(item, ConstraintSpec) for item in constraints):
            raise ValueError("Task constraints must contain only ConstraintSpec objects.")
        names = [v.name for v in variables]
        if len(names) != len(set(names)):
            raise ValueError("Design variable names must be unique.")
        constraint_names = [c.name for c in constraints]
        if len(constraint_names) != len(set(constraint_names)):
            raise ValueError("Constraint names must be unique.")

        allowed = {
            "modify_existing", "add_elements", "remove_elements",
            "move_elements", "change_topology",
        }
        operations = tuple(_required_text(item, "Permitted operation") for item in self.permitted_operations)
        unknown = set(operations) - allowed
        if unknown:
            raise ValueError(f"Unknown permitted operations: {sorted(unknown)}")
        if len(operations) != len(set(operations)):
            raise ValueError("Permitted operations must be unique.")

        assumptions = tuple(_required_text(item, "Task assumption") for item in self.assumptions)
        unsupported = tuple(_required_text(item, "Unsupported requirement") for item in self.unsupported_requirements)
        if not isinstance(self.source_prompt, str):
            raise ValueError("source_prompt must be a string.")
        version = _required_text(self.schema_version, "Task schema version")
        object.__setattr__(self, "variables", variables)
        object.__setattr__(self, "constraints", constraints)
        object.__setattr__(self, "permitted_operations", operations)
        object.__setattr__(self, "assumptions", assumptions)
        object.__setattr__(self, "unsupported_requirements", unsupported)
        object.__setattr__(self, "schema_version", version)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskSpec":
        if not isinstance(data, Mapping):
            raise ValueError("TaskSpec JSON root must be an object.")
        objective_data = data.get("objective") or {}
        if not isinstance(objective_data, Mapping):
            raise ValueError("TaskSpec objective must be an object.")
        variables_data = data.get("variables", [])
        constraints_data = data.get("constraints", [])
        if not isinstance(variables_data, (list, tuple)) or not isinstance(constraints_data, (list, tuple)):
            raise ValueError("TaskSpec variables and constraints must be arrays.")
        return cls(
            objective=ObjectiveSpec(**dict(objective_data)),
            variables=tuple(DesignVariableSpec(**item) for item in variables_data),
            constraints=tuple(ConstraintSpec(**item) for item in constraints_data),
            permitted_operations=tuple(data.get("permitted_operations", ("modify_existing",))),
            source_prompt=str(data.get("source_prompt", "")),
            assumptions=tuple(data.get("assumptions", ())),
            unsupported_requirements=tuple(data.get("unsupported_requirements", ())),
            schema_version=str(data.get("schema_version", "1.0")),
        )

    @classmethod
    def from_json(cls, source: str) -> "TaskSpec":
        try:
            data = json.loads(source)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid TaskSpec JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("TaskSpec JSON root must be an object.")
        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, allow_nan=False)

    def validate_for_execution(self) -> list[str]:
        """Return blockers that prevent a safe optimization run."""
        blockers = list(self.unsupported_requirements)
        if not self.variables:
            blockers.append("No design variables have been defined.")
        if self.objective.aggregation == "weighted_mean":
            if not self.objective.weights:
                blockers.append("weighted_mean aggregation requires explicit weights.")
            elif sum(self.objective.weights.values()) <= 0:
                blockers.append("weighted_mean aggregation requires a positive total weight.")
        elif self.objective.weights:
            blockers.append("Objective weights are only applied when aggregation='weighted_mean'.")
        return blockers
