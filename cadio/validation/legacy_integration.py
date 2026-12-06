"""Strict section coverage and per-candidate validation for Legacy Universal.

This module deliberately reuses CADio's existing check functions and
GeometryValidationPipeline. It performs no FEA and no mesh-thickness work in
an optimizer iteration.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import statistics
from typing import Any, Callable, Mapping, Sequence

from .checks import (
    bbox_preservation_check,
    brep_integrity_check,
    sampled_clearance_check,
    volume_preservation_check,
    thickness_report_check,
)
from .model import ValidationCheckResult, ValidationReport, ValidationStatus
from .pipeline import GeometryValidationPipeline, ValidationCheck, aggregate_status


@dataclass(frozen=True)
class SectionMeasurement:
    inertia_mm4: float | None
    objective_records: tuple[dict[str, Any], ...]
    clearance_samples_mm: tuple[float | None, ...]
    station_records: tuple[dict[str, Any], ...]
    objective_coverage: Mapping[str, int | float]
    clearance_coverage: Mapping[str, int | float]
    minimum_clearance_mm: float | None

    def __iter__(self):
        # Preserve the historical _section_measure() tuple contract.
        yield self.inertia_mm4
        yield list(self.objective_records)
        yield self.minimum_clearance_mm

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective_coverage": dict(self.objective_coverage),
            "clearance_coverage": dict(self.clearance_coverage),
            "clearance_samples_mm": list(self.clearance_samples_mm),
            "station_records": list(self.station_records),
            "objective_records": list(self.objective_records),
            "inertia_mm4": self.inertia_mm4,
            "minimum_sampled_clearance_mm": self.minimum_clearance_mm,
        }


def measure_sections_detailed(
    shape: Any,
    section_axis: str,
    bending_axis: str,
    *,
    stations: int = 5,
    clearance_stations: int | None = None,
    classify_section_wires: Callable[..., tuple[list[Any], float | None]],
    axis_vector: Mapping[str, tuple[float, float, float]],
    axis_index: Mapping[str, int],
) -> SectionMeasurement:
    """Measure every requested station; missing stations are explicit.

    Incomplete objective/clearance coverage is returned as data for the
    validation pipeline to reject as inconclusive (or failed when a measured
    value violates its threshold). No missing sample is converted to 0/Inf.
    """
    import cadquery as cq
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp

    if section_axis not in axis_vector or bending_axis not in axis_index:
        raise ValueError("Unsupported section or bending axis.")
    if isinstance(stations, bool) or not isinstance(stations, int) or stations < 3:
        raise ValueError("stations must be an integer >= 3.")
    clearance_count = stations if clearance_stations is None else clearance_stations
    if isinstance(clearance_count, bool) or not isinstance(clearance_count, int) or clearance_count < 3:
        raise ValueError("clearance_stations must be an integer >= 3.")

    bb = shape.BoundingBox()
    axis_attr = {
        "X": ("xmin", "xmax", 0),
        "Y": ("ymin", "ymax", 1),
        "Z": ("zmin", "zmax", 2),
    }
    lo_name, hi_name, coord = axis_attr[section_axis]
    lo, hi = float(getattr(bb, lo_name)), float(getattr(bb, hi_name))
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi - lo <= 1e-7:
        raise ValueError(f"Model has zero/non-finite extent along section axis {section_axis}.")

    bbox_center = [
        (float(bb.xmin) + float(bb.xmax)) / 2.0,
        (float(bb.ymin) + float(bb.ymax)) / 2.0,
        (float(bb.zmin) + float(bb.zmax)) / 2.0,
    ]
    objective_fractions = [float(x) for x in __import__("numpy").linspace(0.12, 0.88, stations)]
    clearance_fractions = [float(x) for x in __import__("numpy").linspace(0.04, 0.96, clearance_count)]
    objective_keys = {round(x, 12) for x in objective_fractions}
    clearance_keys = {round(x, 12) for x in clearance_fractions}
    fractions = sorted(objective_keys | clearance_keys)

    objective_records: list[dict[str, Any]] = []
    clearance_samples: list[float | None] = []
    station_records: list[dict[str, Any]] = []
    for fraction in fractions:
        is_objective = round(fraction, 12) in objective_keys
        is_clearance = round(fraction, 12) in clearance_keys
        point = list(bbox_center)
        point[coord] = lo + fraction * (hi - lo)
        section = cq.Workplane(cq.Plane(origin=tuple(point), normal=axis_vector[section_axis])).add(shape).section()
        wires = section.wires().vals()
        row: dict[str, Any] = {
            "station_fraction": fraction,
            "objective_requested": is_objective,
            "clearance_requested": is_clearance,
            "status": "measured" if wires else "missing_section",
            "wire_count": len(wires),
            "clearance_mm": None,
            "objective_status": "missing_section" if is_objective and not wires else None,
            "clearance_status": "missing_section" if is_clearance and not wires else None,
        }
        if not wires:
            if is_clearance:
                clearance_samples.append(None)
            station_records.append(row)
            continue

        try:
            regions, clearance = classify_section_wires(
                wires,
                measure_clearance=is_clearance,
                build_regions=is_objective,
            )
        except Exception as exc:
            row["status"] = "measurement_error"
            row["measurement_error"] = f"{type(exc).__name__}: {exc}"
            if is_clearance:
                clearance_samples.append(None)
                row["clearance_status"] = "measurement_error"
            if is_objective:
                row["objective_status"] = "measurement_error"
            station_records.append(row)
            continue
        if is_clearance:
            if clearance is not None:
                try:
                    if isinstance(clearance, bool):
                        raise TypeError("bool is not a clearance distance")
                    numeric_clearance = float(clearance)
                except (TypeError, ValueError, OverflowError):
                    numeric_clearance = float("nan")
                if math.isfinite(numeric_clearance) and numeric_clearance >= 0:
                    clearance_samples.append(numeric_clearance)
                    row["clearance_mm"] = numeric_clearance
                    row["clearance_status"] = "measured"
                else:
                    clearance_samples.append(None)
                    row["status"] = "invalid_clearance"
                    row["clearance_status"] = "invalid"
            else:
                clearance_samples.append(None)
                row["status"] = "missing_clearance"
                row["clearance_status"] = "missing"

        if is_objective:
            try:
                if regions:
                    compound = cq.Compound.makeCompound(regions)
                    props = GProp_GProps()
                    BRepGProp.SurfaceProperties_s(compound.wrapped, props)
                    matrix = props.MatrixOfInertia()
                    inertia = float(matrix.Value(axis_index[bending_axis], axis_index[bending_axis]))
                    area = float(props.Mass())
                else:
                    inertia, area = float("nan"), float("nan")
            except Exception as exc:
                inertia, area = float("nan"), float("nan")
                row["objective_error"] = f"{type(exc).__name__}: {exc}"
                row["status"] = "measurement_error"
                row["objective_status"] = "measurement_error"
            if math.isfinite(inertia) and inertia > 0 and math.isfinite(area) and area > 0:
                objective_records.append({
                    "station_fraction": fraction,
                    "axis": bending_axis,
                    "inertia_mm4": inertia,
                    "area_mm2": area,
                    "loop_count": len(wires),
                })
                row["inertia_mm4"] = inertia
                row["area_mm2"] = area
                row["objective_status"] = "measured"
            else:
                row["status"] = row.get("status") if row.get("objective_status") == "measurement_error" else "invalid_objective_measurement"
                if row.get("objective_status") != "measurement_error":
                    row["objective_status"] = "invalid"
        station_records.append(row)

    objective_evaluated = len(objective_records)
    objective_requested = len(objective_fractions)
    objective_missing = objective_requested - objective_evaluated
    clearance_evaluated = sum(value is not None for value in clearance_samples)
    clearance_requested = len(clearance_fractions)
    clearance_missing = clearance_requested - clearance_evaluated
    inertia_mean = (
        statistics.fmean(item["inertia_mm4"] for item in objective_records)
        if objective_missing == 0 else None
    )
    valid_clearances = [value for value in clearance_samples if value is not None]
    minimum_clearance = min(valid_clearances) if valid_clearances else None
    return SectionMeasurement(
        inertia_mm4=inertia_mean,
        objective_records=tuple(objective_records),
        clearance_samples_mm=tuple(clearance_samples),
        station_records=tuple(station_records),
        objective_coverage={
            "requested": objective_requested,
            "evaluated": objective_evaluated,
            "missing": objective_missing,
            "failed": sum(row.get("objective_status") == "invalid" for row in station_records),
            "measurement_errors": sum(row.get("objective_status") == "measurement_error" for row in station_records),
            "coverage_ratio": objective_evaluated / objective_requested if objective_requested else 0.0,
        },
        clearance_coverage={
            "requested": clearance_requested,
            "evaluated": clearance_evaluated,
            "missing": clearance_missing,
            "failed": sum(row.get("clearance_status") == "invalid" for row in station_records),
            "measurement_errors": sum(row.get("clearance_status") == "measurement_error" for row in station_records),
            "coverage_ratio": clearance_evaluated / clearance_requested if clearance_requested else 0.0,
        },
        minimum_clearance_mm=minimum_clearance,
    )


def _objective_coverage_check(measurement: SectionMeasurement, *, check_name: str = "objective_coverage") -> ValidationCheckResult:
    coverage = dict(measurement.objective_coverage)
    requested = int(coverage.get("requested", 0))
    evaluated = int(coverage.get("evaluated", 0))
    failed = int(coverage.get("failed", 0))
    status = (
        ValidationStatus.FAILED if failed else
        ValidationStatus.PASSED if requested > 0 and evaluated == requested else
        ValidationStatus.INCONCLUSIVE
    )
    return ValidationCheckResult(
        check_name, status,
        "Every requested objective section was measured." if status is ValidationStatus.PASSED else
        "One or more objective sections produced invalid measurements." if status is ValidationStatus.FAILED else
        "Objective section coverage is incomplete.",
        value=evaluated, limit=requested, unit="stations",
        metrics=coverage,
        details={"missing_station_records": [
            row for row in measurement.station_records
            if row.get("objective_requested") and row.get("objective_status") != "measured"
        ]},
    )


def _clearance_coverage_result(measurement: SectionMeasurement, minimum_mm: float, *, check_name: str) -> ValidationCheckResult:
    raw = list(measurement.clearance_samples_mm)
    coverage = dict(measurement.clearance_coverage)
    requested = int(coverage.get("requested", len(raw)))
    failed_samples = int(coverage.get("failed", 0))
    valid: list[float] = []
    invalid_numeric = failed_samples > 0
    for value in raw:
        if value is None:
            continue
        if isinstance(value, bool):
            invalid_numeric = True
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            invalid_numeric = True
            continue
        if not math.isfinite(number) or number < 0:
            invalid_numeric = True
            continue
        valid.append(number)

    # Reuse the canonical clearance check for finite, measured values. The
    # detailed wrapper below adds explicit missing-station accounting.
    canonical = sampled_clearance_check(
        valid,
        minimum_mm=minimum_mm,
        expected_samples=requested,
        check_name=check_name,
    )
    if invalid_numeric:
        status = ValidationStatus.FAILED
        message = "A clearance station returned an invalid negative/non-finite distance."
    elif canonical.status is ValidationStatus.FAILED:
        status = ValidationStatus.FAILED
        message = "At least one sampled clearance is below the required minimum."
    elif requested <= 0 or len(valid) != requested or len(raw) != requested or canonical.status is ValidationStatus.INCONCLUSIVE:
        status = ValidationStatus.INCONCLUSIVE
        message = "Clearance station coverage is incomplete."
    else:
        status = ValidationStatus.PASSED
        message = "Every requested clearance station satisfies the minimum."
    return ValidationCheckResult(
        check_name, status, message,
        value=min(valid) if valid else None,
        limit=minimum_mm, unit="mm",
        metrics={**coverage, "minimum_sampled_clearance_mm": min(valid) if valid else None},
        details={
            "samples_mm": raw,
            "canonical_check_status": canonical.status.value,
            "sampling_is_not_a_global_3d_thickness_certificate": True,
        },
    )


def _as_cadquery_shape(value: Any) -> Any:
    """Normalize a CadQuery Shape/Workplane to the actual underlying Shape."""
    if callable(getattr(value, "isValid", None)) and callable(getattr(value, "Solids", None)):
        return value
    values_method = getattr(value, "vals", None)
    if callable(values_method):
        values = list(values_method())
        if not values:
            raise ValueError("CadQuery Workplane is empty; no Shape is available for validation.")
        if len(values) == 1:
            return values[0]
        import cadquery as cq
        return cq.Compound.makeCompound(values)
    value_method = getattr(value, "val", None)
    if callable(value_method):
        shape = value_method()
        if callable(getattr(shape, "isValid", None)) and callable(getattr(shape, "Solids", None)):
            return shape
    return value



def build_brep_integrity_result(shape: Any, *, expected_solids: int | None) -> ValidationCheckResult:
    """Run the B-Rep gate once, before section measurement or expensive checks."""
    shape = _as_cadquery_shape(shape)
    if expected_solids is not None:
        return brep_integrity_check(shape, expected_solids=expected_solids)
    try:
        valid = bool(shape.isValid())
        solids = len(shape.Solids())
    except Exception as exc:
        return ValidationCheckResult(
            "brep_integrity", ValidationStatus.INCONCLUSIVE,
            f"Could not inspect B-Rep validity: {type(exc).__name__}: {exc}",
            details={"exception_type": type(exc).__name__},
        )
    if not valid or solids < 1:
        return ValidationCheckResult(
            "brep_integrity", ValidationStatus.FAILED,
            "OpenCascade reports an invalid B-Rep or no solid is present.",
            value=solids, limit=1, unit="solids",
        )
    return ValidationCheckResult(
        "brep_integrity", ValidationStatus.PASSED,
        "B-Rep is valid and contains at least one solid.",
        value=solids, limit=1, unit="solids",
    )


def brep_only_validation_report(
    result: ValidationCheckResult, *, metadata: Mapping[str, Any] | None = None
) -> ValidationReport:
    """Preserve an early B-Rep gate result when later measurements are unsafe."""
    if result.name != "brep_integrity":
        raise ValueError("Expected the brep_integrity check result.")
    return ValidationReport(
        status=result.status,
        checks=(result,),
        coverage={"registered_checks": 1, "executed_checks": 1, "early_exit": True},
        metadata=dict(metadata or {}),
    )

def build_candidate_validation_report(
    shape: Any,
    baseline_shape: Any,
    measurement: SectionMeasurement,
    *,
    expected_solids: int | None,
    max_relative_volume_change: float,
    max_bbox_delta_mm: float,
    minimum_clearance_mm: float,
    metadata: Mapping[str, Any] | None = None,
    brep_result: ValidationCheckResult | None = None,
) -> ValidationReport:
    """Build the single canonical report used to gate Legacy candidates."""
    shape = _as_cadquery_shape(shape)
    baseline_shape = _as_cadquery_shape(baseline_shape)
    checks: list[ValidationCheck] = []
    resolved_brep_result = brep_result or build_brep_integrity_result(
        shape, expected_solids=expected_solids
    )
    if resolved_brep_result.name != "brep_integrity":
        raise ValueError("brep_result must be named 'brep_integrity'.")
    checks.append(ValidationCheck(
        "brep_integrity", lambda _: resolved_brep_result,
    ))
    checks.extend([
        ValidationCheck("volume_preservation", lambda ctx: volume_preservation_check(
            ctx["shape"], baseline_shape,
            max_relative_change=max_relative_volume_change,
        )),
        ValidationCheck("bbox_preservation", lambda ctx: bbox_preservation_check(
            ctx["shape"], baseline_shape, max_delta_mm=max_bbox_delta_mm,
        )),
        ValidationCheck("objective_coverage", lambda _: _objective_coverage_check(measurement)),
        ValidationCheck(
            "sampled_clearance",
            lambda _: _clearance_coverage_result(measurement, minimum_clearance_mm, check_name="sampled_clearance"),
            required=minimum_clearance_mm > 0,
        ),
    ])
    pipeline = GeometryValidationPipeline(checks)
    expected_checks = [
        "brep_integrity",
        "volume_preservation",
        "bbox_preservation",
        "objective_coverage",
    ]
    # Clearance sampling remains visible in advisory mode when min_wall is
    # disabled; explicitly requiring it here would silently promote its
    # INCONCLUSIVE status into a candidate gate.
    if minimum_clearance_mm > 0:
        expected_checks.append("sampled_clearance")
    return pipeline.run(
        {"shape": shape},
        metadata=dict(metadata or {}),
        expected_check_names=tuple(expected_checks),
    )


class CandidateValidationError(ValueError):
    def __init__(self, report: ValidationReport):
        self.report = report
        super().__init__(
            f"Candidate rejected by engineering validation: "
            f"{report.candidate_status.value}; {', '.join(c.name + '=' + c.status.value for c in report.checks)}"
        )


def inconclusive_candidate_report(message: str, *, metadata: Mapping[str, Any] | None = None) -> ValidationReport:
    check = ValidationCheckResult(
        "candidate_build", ValidationStatus.INCONCLUSIVE,
        str(message), details={"reason": "candidate_build_or_measurement_exception"}, required=True,
    )
    return ValidationReport(
        status=ValidationStatus.INCONCLUSIVE,
        checks=(check,),
        coverage={"registered_checks": 1, "executed_checks": 1},
        metadata=dict(metadata or {}),
    )


def append_thickness_diagnostic(report: ValidationReport, thickness_report: Any) -> ValidationReport:
    """Attach optional mesh-thickness diagnostic; confirmed failures still gate."""
    result = thickness_report_check(thickness_report)
    from dataclasses import replace
    result = replace(result, required=False)
    checks = tuple(report.checks) + (result,)
    return ValidationReport(
        status=aggregate_status(list(checks)),
        checks=checks,
        coverage=dict(report.coverage),
        metadata={**dict(report.metadata), "thickness_diagnostic": "experimental_mesh_sampling_not_global_certificate"},
    )


def assert_measurement_equivalent(reference: SectionMeasurement | Mapping[str, Any], rebuilt: SectionMeasurement | Mapping[str, Any], *, relative_tolerance: float = 1e-8, absolute_tolerance: float = 1e-7) -> None:
    """Reject a saved-source rebuild that differs from the selected candidate."""
    if isinstance(reference, Mapping):
        reference = SectionMeasurement(
            inertia_mm4=reference.get("inertia_mm4"), objective_records=tuple(reference.get("objective_records", ())),
            clearance_samples_mm=tuple(reference.get("clearance_samples_mm", ())), station_records=tuple(reference.get("station_records", ())),
            objective_coverage=dict(reference.get("objective_coverage", {})), clearance_coverage=dict(reference.get("clearance_coverage", {})),
            minimum_clearance_mm=reference.get("minimum_sampled_clearance_mm"),
        )
    if isinstance(rebuilt, Mapping):
        rebuilt = SectionMeasurement(
            inertia_mm4=rebuilt.get("inertia_mm4"), objective_records=tuple(rebuilt.get("objective_records", ())),
            clearance_samples_mm=tuple(rebuilt.get("clearance_samples_mm", ())), station_records=tuple(rebuilt.get("station_records", ())),
            objective_coverage=dict(rebuilt.get("objective_coverage", {})), clearance_coverage=dict(rebuilt.get("clearance_coverage", {})),
            minimum_clearance_mm=rebuilt.get("minimum_sampled_clearance_mm"),
        )
    if reference.inertia_mm4 is None or rebuilt.inertia_mm4 is None:
        raise ValueError("Final rebuild has incomplete objective section coverage.")
    if not math.isclose(reference.inertia_mm4, rebuilt.inertia_mm4, rel_tol=relative_tolerance, abs_tol=absolute_tolerance):
        raise ValueError("Final best.py rebuild changed the section-inertia objective beyond tolerance.")
    if len(reference.objective_records) != len(rebuilt.objective_records):
        raise ValueError("Final best.py rebuild changed the number of objective stations.")
    for index, (before, after) in enumerate(zip(reference.objective_records, rebuilt.objective_records), start=1):
        for key in ("station_fraction", "inertia_mm4", "area_mm2"):
            if not math.isclose(float(before[key]), float(after[key]), rel_tol=relative_tolerance, abs_tol=absolute_tolerance):
                raise ValueError(f"Final best.py rebuild changed objective station {index} ({key}).")
    if len(reference.clearance_samples_mm) != len(rebuilt.clearance_samples_mm):
        raise ValueError("Final best.py rebuild changed the number of clearance stations.")
    for index, (before, after) in enumerate(zip(reference.clearance_samples_mm, rebuilt.clearance_samples_mm), start=1):
        if before is None or after is None:
            if before is not after:
                raise ValueError(f"Final best.py rebuild changed clearance availability at station {index}.")
        elif not math.isclose(float(before), float(after), rel_tol=relative_tolerance, abs_tol=absolute_tolerance):
            raise ValueError(f"Final best.py rebuild changed clearance at station {index}.")


def saved_best_rebuild_check(
    reference_measurement: SectionMeasurement | Mapping[str, Any],
    rebuilt_measurement: SectionMeasurement,
    *,
    reference_volume_mm3: float,
    rebuilt_volume_mm3: float,
    reference_bbox_mm: Sequence[float],
    rebuilt_bbox_mm: Sequence[float],
    volume_relative_tolerance: float = 1e-8,
    bbox_tolerance_mm: float = 1e-7,
) -> ValidationCheckResult:
    """Compare a freshly rebuilt saved best.py with the selected candidate."""
    try:
        assert_measurement_equivalent(reference_measurement, rebuilt_measurement)
        before_volume = float(reference_volume_mm3)
        after_volume = float(rebuilt_volume_mm3)
        if not (math.isfinite(before_volume) and math.isfinite(after_volume) and before_volume > 0 and after_volume > 0):
            raise ValueError("Saved best.py rebuild produced a non-finite or non-positive volume.")
        volume_relative_delta = abs(after_volume - before_volume) / max(abs(before_volume), 1e-30)
        if volume_relative_delta > volume_relative_tolerance:
            raise ValueError("Final best.py rebuild changed volume relative to the selected candidate.")
        before_bbox = tuple(float(value) for value in reference_bbox_mm)
        after_bbox = tuple(float(value) for value in rebuilt_bbox_mm)
        if len(before_bbox) != 6 or len(after_bbox) != 6 or not all(math.isfinite(value) for value in before_bbox + after_bbox):
            raise ValueError("Saved best.py rebuild returned an invalid six-extrema AABB.")
        bbox_delta = max(abs(a - b) for a, b in zip(before_bbox, after_bbox))
        if bbox_delta > bbox_tolerance_mm:
            raise ValueError("Final best.py rebuild changed AABB relative to the selected candidate.")
        return ValidationCheckResult(
            "saved_best_rebuild_equivalence", ValidationStatus.PASSED,
            "Saved best.py rebuild matches the selected candidate within strict equivalence tolerances.",
            value=max(volume_relative_delta, bbox_delta), limit=max(volume_relative_tolerance, bbox_tolerance_mm),
            metrics={"volume_relative_delta": volume_relative_delta, "bbox_max_delta_mm": bbox_delta},
        )
    except Exception as exc:
        return ValidationCheckResult(
            "saved_best_rebuild_equivalence", ValidationStatus.FAILED,
            f"Saved best.py rebuild differs from the selected candidate: {type(exc).__name__}: {exc}",
            details={"reason": "saved_rebuild_mismatch", "exception_type": type(exc).__name__},
        )


def append_validation_check(report: ValidationReport, result: ValidationCheckResult) -> ValidationReport:
    """Return a new consistent report with one additional validation result."""
    if not isinstance(result, ValidationCheckResult):
        raise TypeError("result must be a ValidationCheckResult.")
    if any(item.name == result.name for item in report.checks):
        raise ValueError(f"Validation check already exists: {result.name!r}.")
    checks = tuple(report.checks) + (result,)
    return ValidationReport(
        status=aggregate_status(list(checks)),
        checks=checks,
        coverage=dict(report.coverage),
        metadata=dict(report.metadata),
    )
