"""Reusable checks for CadQuery/OpenCascade geometry and station coverage."""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from .model import ValidationCheckResult, ValidationStatus
from .pipeline import GeometryValidationPipeline, ValidationCheck


def _call_or_value(obj: Any, name: str) -> Any:
    value = getattr(obj, name)
    return value() if callable(value) else value


def _solid_count(shape: Any) -> int:
    solids = _call_or_value(shape, "Solids")
    return len(solids)


def _volume(shape: Any) -> float:
    return float(_call_or_value(shape, "Volume"))


def _bbox_tuple(shape: Any) -> tuple[float, float, float, float, float, float]:
    bbox = _call_or_value(shape, "BoundingBox")
    fields = ("xmin", "xmax", "ymin", "ymax", "zmin", "zmax")
    values = tuple(float(getattr(bbox, field)) for field in fields)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Bounding box contains a non-finite value.")
    return values  # type: ignore[return-value]


def brep_integrity_check(
    shape: Any,
    *,
    expected_solids: int = 1,
    check_name: str = "brep_integrity",
) -> ValidationCheckResult:
    try:
        valid = bool(_call_or_value(shape, "isValid"))
        solids = _solid_count(shape)
    except Exception as exc:
        return ValidationCheckResult(
            check_name, ValidationStatus.INCONCLUSIVE,
            f"Could not inspect B-Rep validity: {exc}",
            details={"exception_type": type(exc).__name__},
        )
    if not valid:
        return ValidationCheckResult(
            check_name, ValidationStatus.FAILED,
            "OpenCascade reports an invalid B-Rep.",
            value=solids, limit=expected_solids, unit="solids",
        )
    if solids != expected_solids:
        return ValidationCheckResult(
            check_name, ValidationStatus.FAILED,
            f"Expected {expected_solids} solid(s), found {solids}.",
            value=solids, limit=expected_solids, unit="solids",
        )
    return ValidationCheckResult(
        check_name, ValidationStatus.PASSED,
        "B-Rep is valid and solid-count contract is satisfied.",
        value=solids, limit=expected_solids, unit="solids",
    )


def volume_preservation_check(
    shape: Any,
    baseline_shape: Any,
    *,
    max_relative_change: float = 5e-4,
    check_name: str = "volume_preservation",
) -> ValidationCheckResult:
    if not math.isfinite(max_relative_change) or max_relative_change < 0:
        raise ValueError("max_relative_change must be finite and non-negative.")
    try:
        before = _volume(baseline_shape)
        after = _volume(shape)
        if before <= 0 or after < 0:
            raise ValueError("Volume must be positive for the preservation check.")
        relative = abs(after - before) / max(abs(before), 1e-30)
    except Exception as exc:
        return ValidationCheckResult(
            check_name, ValidationStatus.INCONCLUSIVE,
            f"Could not compare B-Rep volume: {exc}",
            details={"exception_type": type(exc).__name__},
        )
    status = ValidationStatus.PASSED if relative <= max_relative_change else ValidationStatus.FAILED
    return ValidationCheckResult(
        check_name, status,
        "Volume change is within tolerance." if status is ValidationStatus.PASSED else
        "Volume change exceeds the preservation tolerance.",
        value=relative, limit=max_relative_change, unit="relative",
        metrics={"baseline_volume_mm3": before, "candidate_volume_mm3": after,
                 "relative_change": relative},
    )


def bbox_preservation_check(
    shape: Any,
    baseline_shape: Any,
    *,
    max_delta_mm: float = 0.05,
    check_name: str = "bbox_preservation",
) -> ValidationCheckResult:
    if not math.isfinite(max_delta_mm) or max_delta_mm < 0:
        raise ValueError("max_delta_mm must be finite and non-negative.")
    try:
        before = _bbox_tuple(baseline_shape)
        after = _bbox_tuple(shape)
        deltas = [abs(a - b) for a, b in zip(before, after)]
        maximum = max(deltas)
    except Exception as exc:
        return ValidationCheckResult(
            check_name, ValidationStatus.INCONCLUSIVE,
            f"Could not compare bounding boxes: {exc}",
            details={"exception_type": type(exc).__name__},
        )
    status = ValidationStatus.PASSED if maximum <= max_delta_mm else ValidationStatus.FAILED
    return ValidationCheckResult(
        check_name, status,
        "Bounding-box extrema are within tolerance." if status is ValidationStatus.PASSED else
        "Bounding-box extrema changed beyond tolerance.",
        value=maximum, limit=max_delta_mm, unit="mm",
        metrics={"axis_extrema_delta_mm": deltas},
        details={"scope": "six AABB extrema only; not a full external-surface comparison"},
    )


def sampled_clearance_check(
    samples_mm: Sequence[float] | None,
    *,
    minimum_mm: float,
    expected_samples: int,
    check_name: str = "sampled_clearance",
    comparison_tolerance_mm: float = 1e-9,
) -> ValidationCheckResult:
    """Check all requested sampled 3D/section clearance values.

    A scalar minimum without per-sample values is intentionally insufficient:
    callers must provide the full sample list and the expected count.
    """
    if not math.isfinite(minimum_mm) or minimum_mm < 0:
        raise ValueError("minimum_mm must be finite and non-negative.")
    if not isinstance(expected_samples, int) or expected_samples <= 0:
        raise ValueError("expected_samples must be a positive integer.")
    if not math.isfinite(comparison_tolerance_mm) or comparison_tolerance_mm < 0:
        raise ValueError("comparison_tolerance_mm must be finite and non-negative.")
    if samples_mm is None:
        return ValidationCheckResult(
            check_name, ValidationStatus.INCONCLUSIVE,
            "Only a scalar/legacy clearance result was supplied; station coverage is unknown.",
            limit=minimum_mm, unit="mm",
            details={"expected_samples": expected_samples, "evaluated_samples": 0,
                     "reason": "per_sample_clearance_required"},
        )
    values: list[float] = []
    for value in samples_mm:
        number = float(value)
        if not math.isfinite(number) or number < 0:
            return ValidationCheckResult(
                check_name, ValidationStatus.INCONCLUSIVE,
                "Clearance sample list contains an invalid value.",
                limit=minimum_mm, unit="mm",
                details={"reason": "invalid_sample"},
            )
        values.append(number)
    measured = min(values) if values else None
    if measured is not None and measured < minimum_mm - comparison_tolerance_mm:
        status = ValidationStatus.FAILED
        message = "At least one sampled clearance is below the required minimum."
    elif len(values) != expected_samples:
        status = ValidationStatus.INCONCLUSIVE
        message = "Clearance samples are incomplete; the requested coverage was not reached."
    else:
        status = ValidationStatus.PASSED
        message = "Every requested clearance sample satisfies the minimum."
    return ValidationCheckResult(
        check_name, status, message, value=measured, limit=minimum_mm, unit="mm",
        metrics={"minimum_sampled_clearance_mm": measured,
                 "expected_samples": expected_samples, "evaluated_samples": len(values)},
        details={"sampling_is_not_a_global_3d_thickness_certificate": True},
    )



def thickness_report_check(
    report: Any | None,
    *,
    check_name: str = "wall_thickness_3d",
) -> ValidationCheckResult:
    """Adapt a ThicknessReport into the common three-state validation model."""
    if report is None:
        return ValidationCheckResult(
            check_name, ValidationStatus.INCONCLUSIVE,
            "3D wall-thickness report was not supplied.",
            details={"reason": "missing_thickness_report"},
        )
    try:
        status = ValidationStatus(report.status)
        minimum = report.minimum_sampled_mm
        threshold = report.minimum_required_mm
        sample_count = int(report.sample_count)
        hit_count = int(report.ray_hit_count)
        no_hit_count = int(report.no_hit_count)
        coverage = float(report.sample_coverage)
        warnings = tuple(report.warnings)
    except Exception as exc:
        return ValidationCheckResult(
            check_name, ValidationStatus.INCONCLUSIVE,
            f"Could not interpret 3D wall-thickness report: {exc}",
            details={"exception_type": type(exc).__name__},
        )
    return ValidationCheckResult(
        check_name, status,
        "3D sampling found a wall below the minimum." if status is ValidationStatus.FAILED else
        "3D sampling did not certify the global wall-thickness minimum."
        if status is ValidationStatus.INCONCLUSIVE else
        "3D wall-thickness check passed.",
        value=minimum, limit=threshold, unit="mm",
        metrics={
            "minimum_sampled_mm": minimum,
            "sample_count": sample_count,
            "ray_hit_count": hit_count,
            "no_hit_count": no_hit_count,
            "sample_coverage": coverage,
        },
        details={"warnings": list(warnings), "certification": "not_certified"},
    )

def make_basic_cadquery_pipeline(
    *,
    expected_solids: int = 1,
    baseline_shape: Any | None = None,
    preserve_volume: bool = False,
    max_relative_volume_change: float = 5e-4,
    preserve_bbox: bool = False,
    max_bbox_delta_mm: float = 0.05,
    minimum_sampled_clearance_mm: float | None = None,
    expected_clearance_samples: int | None = None,
    require_3d_thickness: bool = False,
) -> GeometryValidationPipeline:
    """Create the common validation set without changing legacy optimizer behavior.

    Context keys expected by the resulting pipeline:
      shape: candidate CadQuery Shape
      clearance_samples_mm: sequence of per-station distances (when requested)
    """
    checks = [
        ValidationCheck(
            "brep_integrity",
            lambda ctx: brep_integrity_check(ctx["shape"], expected_solids=expected_solids),
        )
    ]
    if preserve_volume:
        if baseline_shape is None:
            raise ValueError("baseline_shape is required when preserve_volume=True.")
        checks.append(ValidationCheck(
            "volume_preservation",
            lambda ctx: volume_preservation_check(
                ctx["shape"], baseline_shape,
                max_relative_change=max_relative_volume_change,
            ),
        ))
    if preserve_bbox:
        if baseline_shape is None:
            raise ValueError("baseline_shape is required when preserve_bbox=True.")
        checks.append(ValidationCheck(
            "bbox_preservation",
            lambda ctx: bbox_preservation_check(
                ctx["shape"], baseline_shape, max_delta_mm=max_bbox_delta_mm,
            ),
        ))
    if minimum_sampled_clearance_mm is not None:
        if expected_clearance_samples is None:
            raise ValueError("expected_clearance_samples is required for a clearance check.")
        checks.append(ValidationCheck(
            "sampled_clearance",
            lambda ctx: sampled_clearance_check(
                ctx.get("clearance_samples_mm"),
                minimum_mm=minimum_sampled_clearance_mm,
                expected_samples=expected_clearance_samples,
            ),
        ))
    if require_3d_thickness:
        checks.append(ValidationCheck(
            "wall_thickness_3d",
            lambda ctx: thickness_report_check(ctx.get("thickness_report")),
        ))
    return GeometryValidationPipeline(checks)
