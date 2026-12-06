"""Composable geometry validation pipeline with mandatory/diagnostic policy."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from .model import ValidationCheckResult, ValidationReport, ValidationStatus


CheckFunction = Callable[[Mapping[str, Any]], ValidationCheckResult]


def aggregate_status(results: tuple[ValidationCheckResult, ...] | list[ValidationCheckResult]) -> ValidationStatus:
    statuses = [item.status for item in results]
    if any(item is ValidationStatus.FAILED for item in statuses):
        return ValidationStatus.FAILED
    if not statuses or any(item is ValidationStatus.INCONCLUSIVE for item in statuses):
        return ValidationStatus.INCONCLUSIVE
    return ValidationStatus.PASSED


@dataclass(frozen=True)
class ValidationCheck:
    name: str
    function: CheckFunction
    required: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Check name must be non-empty.")
        if not callable(self.function):
            raise TypeError("Check function must be callable.")
        if not isinstance(self.required, bool):
            raise TypeError("Check required flag must be bool.")
        object.__setattr__(self, "name", self.name.strip())


class GeometryValidationPipeline:
    """Run named checks; exceptions are inconclusive, never passes.

    The report status includes all checks. ``report.candidate_status`` gates on
    required checks and any confirmed failure, while permitting optional
    diagnostics to remain inconclusive without hiding them from the report.
    """

    def __init__(self, checks: tuple[ValidationCheck, ...] | list[ValidationCheck] = ()):
        self._checks: list[ValidationCheck] = []
        for check in checks:
            self.add_check(check)

    @property
    def checks(self) -> tuple[ValidationCheck, ...]:
        return tuple(self._checks)

    def add_check(self, check: ValidationCheck) -> None:
        if not isinstance(check, ValidationCheck):
            raise TypeError("check must be a ValidationCheck.")
        if any(existing.name == check.name for existing in self._checks):
            raise ValueError(f"Duplicate validation check name: {check.name!r}.")
        self._checks.append(check)

    def run(
        self,
        context: Mapping[str, Any],
        *,
        metadata: Mapping[str, Any] | None = None,
        expected_check_names: tuple[str, ...] | list[str] | None = None,
    ) -> ValidationReport:
        if not isinstance(context, Mapping):
            raise TypeError("Validation context must be a mapping.")
        results: list[ValidationCheckResult] = []
        available = {check.name for check in self._checks}
        expected = tuple(expected_check_names or ())
        if len(expected) != len(set(expected)):
            raise ValueError("Expected validation check names must be unique.")

        for missing in expected:
            if missing not in available:
                results.append(ValidationCheckResult(
                    name=missing,
                    status=ValidationStatus.INCONCLUSIVE,
                    message="Required validation check is not registered.",
                    details={"reason": "missing_check"},
                    required=True,
                ))

        for check in self._checks:
            try:
                result = check.function(context)
                if not isinstance(result, ValidationCheckResult):
                    raise TypeError("Check did not return ValidationCheckResult.")
                if result.name != check.name:
                    raise ValueError(
                        f"Check returned name {result.name!r}; expected {check.name!r}."
                    )
                # Explicit expected names are mandatory even if a check was
                # registered as advisory by mistake.
                result = replace(result, required=(check.required or check.name in expected))
            except Exception as exc:
                result = ValidationCheckResult(
                    name=check.name,
                    status=ValidationStatus.INCONCLUSIVE,
                    message=f"Validation check could not complete: {type(exc).__name__}: {exc}",
                    details={"reason": "check_exception", "exception_type": type(exc).__name__},
                    required=(check.required or check.name in expected),
                )
            results.append(result)

        status = aggregate_status(results)
        coverage = {
            "registered_checks": len(self._checks),
            "executed_checks": len(self._checks),
            "expected_checks": len(expected),
            "missing_expected_checks": [name for name in expected if name not in available],
        }
        return ValidationReport(
            status=status,
            checks=tuple(results),
            coverage=coverage,
            metadata=dict(metadata or {}),
        )
