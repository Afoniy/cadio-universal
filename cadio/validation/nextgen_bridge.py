"""Opt-in bridge from geometry validation reports to the existing NextGen evaluator."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from .model import ValidationReport, ValidationStatus


ReportFactory = Callable[[Mapping[str, float], Any], ValidationReport]


def attach_validation_report(
    evaluation: Any,
    report: ValidationReport,
    *,
    reject_inconclusive: bool = True,
):
    """Return a NextGen Evaluation with validation provenance attached.

    This is opt-in. It does not monkey-patch the existing Universal evaluator.
    For engineering constraints, keep reject_inconclusive=True (fail closed).
    Set it to False only for advisory diagnostics that must not gate feasibility.
    """
    if not isinstance(report, ValidationReport):
        raise TypeError("report must be a ValidationReport.")
    from cadio.nextgen.problem import Evaluation

    if isinstance(evaluation, Evaluation):
        metrics = dict(evaluation.metrics)
        constraints = dict(evaluation.constraints)
        diagnostics = dict(evaluation.diagnostics)
        original_valid = bool(evaluation.valid)
    elif isinstance(evaluation, Mapping):
        metrics = dict(evaluation.get("metrics", {}))
        constraints = dict(evaluation.get("constraints", {}))
        diagnostics = dict(evaluation.get("diagnostics", {}))
        original_valid = bool(evaluation.get("valid", True))
    else:
        raise TypeError("evaluation must be a NextGen Evaluation or mapping.")

    report_dict = report.to_dict()
    diagnostics["geometry_validation"] = report_dict
    diagnostics["geometry_validation_status"] = report.status.value
    diagnostics["geometry_validation_candidate_status"] = report.candidate_status.value
    report_allows = (
        report.candidate_status is ValidationStatus.PASSED
        or (report.candidate_status is ValidationStatus.INCONCLUSIVE and not reject_inconclusive)
    )
    return Evaluation(
        metrics=metrics,
        constraints=constraints,
        valid=original_valid and report_allows,
        diagnostics=diagnostics,
    )


class ValidationAwareEvaluator:
    """Wrap an existing evaluator without changing its feature adapter."""

    def __init__(
        self,
        evaluator: Callable[[Mapping[str, float]], Any],
        report_factory: ReportFactory,
        *,
        reject_inconclusive: bool = True,
    ):
        if not callable(evaluator) or not callable(report_factory):
            raise TypeError("evaluator and report_factory must be callable.")
        if not isinstance(reject_inconclusive, bool):
            raise TypeError("reject_inconclusive must be a boolean.")
        self.evaluator = evaluator
        self.report_factory = report_factory
        self.reject_inconclusive = reject_inconclusive

    def __call__(self, design: Mapping[str, float]):
        raw = self.evaluator(design)
        report = self.report_factory(design, raw)
        return attach_validation_report(
            raw, report, reject_inconclusive=self.reject_inconclusive
        )
