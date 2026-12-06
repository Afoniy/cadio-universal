"""Shared result models for CADio geometry validation.

The status model is deliberately three-valued:
- passed: every required check completed and passed;
- failed: at least one check found a confirmed violation;
- inconclusive: no confirmed violation was found, but evidence/coverage is incomplete.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Any, Mapping


class ValidationStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"


def _json_safe(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


@dataclass(frozen=True)
class ValidationCheckResult:
    name: str
    status: ValidationStatus
    message: str
    value: float | int | str | None = None
    limit: float | int | str | None = None
    unit: str | None = None
    metrics: Mapping[str, Any] = field(default_factory=dict)
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Validation check name must be non-empty.")
        if not isinstance(self.status, ValidationStatus):
            object.__setattr__(self, "status", ValidationStatus(self.status))
        if not isinstance(self.message, str):
            raise ValueError("Validation check message must be a string.")
        if not isinstance(self.metrics, Mapping) or not isinstance(self.details, Mapping):
            raise ValueError("Validation metrics/details must be mappings.")
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "metrics", dict(self.metrics))
        object.__setattr__(self, "details", dict(self.details))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "message": self.message,
            "value": _json_safe(self.value),
            "limit": _json_safe(self.limit),
            "unit": self.unit,
            "metrics": _json_safe(self.metrics),
            "details": _json_safe(self.details),
        }


@dataclass(frozen=True)
class ValidationReport:
    status: ValidationStatus
    checks: tuple[ValidationCheckResult, ...]
    coverage: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    schema_version: str = "1.0"

    def __post_init__(self) -> None:
        if not isinstance(self.status, ValidationStatus):
            object.__setattr__(self, "status", ValidationStatus(self.status))
        checks = tuple(self.checks)
        if any(not isinstance(item, ValidationCheckResult) for item in checks):
            raise ValueError("ValidationReport checks must be ValidationCheckResult objects.")
        names = [item.name for item in checks]
        if len(names) != len(set(names)):
            raise ValueError("Validation check names must be unique.")
        if not isinstance(self.coverage, Mapping) or not isinstance(self.metadata, Mapping):
            raise ValueError("Validation report coverage/metadata must be mappings.")
        object.__setattr__(self, "checks", checks)
        object.__setattr__(self, "coverage", dict(self.coverage))
        object.__setattr__(self, "metadata", dict(self.metadata))

    @property
    def passed_count(self) -> int:
        return sum(item.status is ValidationStatus.PASSED for item in self.checks)

    @property
    def failed_count(self) -> int:
        return sum(item.status is ValidationStatus.FAILED for item in self.checks)

    @property
    def inconclusive_count(self) -> int:
        return sum(item.status is ValidationStatus.INCONCLUSIVE for item in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status.value,
            "summary": {
                "checks_total": len(self.checks),
                "passed": self.passed_count,
                "failed": self.failed_count,
                "inconclusive": self.inconclusive_count,
            },
            "coverage": _json_safe(self.coverage),
            "metadata": _json_safe(self.metadata),
            "checks": [item.to_dict() for item in self.checks],
        }
