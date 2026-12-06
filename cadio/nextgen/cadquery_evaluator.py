from __future__ import annotations

"""CadQuery evaluator connecting NextGen tasks to the existing Universal B-Rep core.

This module intentionally delegates source rewriting, trusted-code execution,
section extraction and sampled clearance to the established ``cadio.universal``
implementation. It does not duplicate those algorithms or claim to perform FEA.
"""

import math
from typing import Any, Mapping, Sequence

from .problem import Evaluation
from .task_spec import DesignVariableSpec, TaskSpec


_PLANE_NORMAL_AXIS = {"XY": "Z", "XZ": "Y", "YZ": "X"}


def _finite_positive(value: Any, label: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not math.isfinite(number) or (number < 0 if allow_zero else number <= 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{label} must be finite and {qualifier}.")
    return number


def design_variables_for_features(adapter: Any, features: Sequence[Mapping[str, Any]]) -> tuple[DesignVariableSpec, ...]:
    """Collect, validate and de-duplicate adapter variables for a feature set."""
    if not callable(getattr(adapter, "design_variables", None)):
        raise TypeError("adapter must provide design_variables(feature).")
    definitions: dict[str, DesignVariableSpec] = {}
    for feature in features:
        for raw in adapter.design_variables(feature):
            spec = raw if isinstance(raw, DesignVariableSpec) else DesignVariableSpec(**dict(raw))
            previous = definitions.get(spec.name)
            if previous is not None and previous != spec:
                raise ValueError(f"Conflicting definitions for design variable {spec.name!r}.")
            definitions[spec.name] = spec
    return tuple(definitions[name] for name in sorted(definitions))


class CadQuerySectionEvaluator:
    """Rebuild real CadQuery candidates and measure section properties.

    Parameters
    ----------
    source:
        Original, trusted CadQuery Python source. It is executed when the
        evaluator is constructed and for each candidate; this is not a sandbox.
    features:
        Static feature records returned by ``UniversalCutFeatureAdapter`` for
        exactly this source revision.
    adapter:
        The adapter that can apply all feature variables in one source rewrite.
    task:
        Validated NextGen TaskSpec. Its objective axis and constraint metric
        names drive the measurements returned to OptimizationProblem.

    The evaluator reports inertia at each measured station, aggregate aliases,
    sampled clearance, volume change and bounding-box deviation. Hard geometry
    contracts (valid B-Rep, solid count, optional volume/bounds preservation)
    reject the candidate before it can enter the feasible best-candidate set.
    """

    def __init__(
        self,
        source: str,
        features: Sequence[Mapping[str, Any]],
        adapter: Any,
        task: TaskSpec,
        *,
        section_axis: str | None = None,
        objective_stations: int = 5,
        clearance_stations: int = 21,
        require_single_solid: bool | None = None,
        preserve_volume: bool | None = None,
        volume_tolerance: float | None = None,
        preserve_outer_bounds: bool | None = None,
        bbox_tolerance_mm: float | None = None,
    ) -> None:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("A non-empty CadQuery source string is required.")
        if not isinstance(task, TaskSpec):
            raise TypeError("task must be a TaskSpec.")
        if not callable(getattr(adapter, "apply_all", None)):
            raise TypeError("adapter must provide apply_all(source, features, values).")
        if not isinstance(features, (list, tuple)) or not features:
            raise ValueError("At least one discovered cut feature is required.")
        if isinstance(objective_stations, bool) or not isinstance(objective_stations, int) or not 3 <= objective_stations <= 21:
            raise ValueError("objective_stations must be an integer in [3, 21].")
        if isinstance(clearance_stations, bool) or not isinstance(clearance_stations, int) or not 3 <= clearance_stations <= 101:
            raise ValueError("clearance_stations must be an integer in [3, 101].")
        validation_records = []
        for item in features:
            raw_validation = item.get("validation", {})
            if not isinstance(raw_validation, Mapping):
                raise ValueError("Feature validation settings must be mappings.")
            validation_records.append(dict(raw_validation))
        validation_defaults = {
            "require_single_solid": True,
            "preserve_volume": True,
            "volume_tolerance": 5e-4,
            "preserve_outer_bounds": True,
            "bbox_tolerance_mm": 0.05,
        }
        validation_settings = dict(validation_defaults)
        if validation_records:
            for name in validation_defaults:
                supplied = {record[name] for record in validation_records if name in record}
                if len(supplied) > 1:
                    raise ValueError(f"Feature records contain conflicting {name} validation settings.")
                if supplied:
                    validation_settings[name] = next(iter(supplied))

        def choose_bool(override: bool | None, key: str) -> bool:
            value = validation_settings[key] if override is None else override
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean.")
            return value

        require_single_solid = choose_bool(require_single_solid, "require_single_solid")
        preserve_volume = choose_bool(preserve_volume, "preserve_volume")
        preserve_outer_bounds = choose_bool(preserve_outer_bounds, "preserve_outer_bounds")
        volume_tolerance = _finite_positive(
            validation_settings["volume_tolerance"] if volume_tolerance is None else volume_tolerance,
            "volume_tolerance", allow_zero=True,
        )
        bbox_tolerance_mm = _finite_positive(
            validation_settings["bbox_tolerance_mm"] if bbox_tolerance_mm is None else bbox_tolerance_mm,
            "bbox_tolerance_mm", allow_zero=True,
        )
        if volume_tolerance > 0.05:
            raise ValueError("volume_tolerance must not exceed 0.05.")

        planes = sorted({str(item.get("plane", "")).upper() for item in features})
        if any(plane not in _PLANE_NORMAL_AXIS for plane in planes):
            raise ValueError("Feature records must provide recognized XY/XZ/YZ workplanes.")
        if section_axis is None:
            if task.objective.section_axis is not None:
                section_axis = task.objective.section_axis
            elif len(planes) == 1:
                section_axis = _PLANE_NORMAL_AXIS[planes[0]]
            else:
                raise ValueError("Features span multiple planes; specify section_axis explicitly.")
        section_axis = str(section_axis).upper()
        bending_axis = task.objective.axis
        if section_axis not in {"X", "Y", "Z"} or section_axis == bending_axis:
            raise ValueError("section_axis must be X/Y/Z and differ from the bending axis.")

        self.source = source
        self.features = tuple(dict(item) for item in features)
        self.adapter = adapter
        self.task = task
        self.section_axis = section_axis
        self.bending_axis = bending_axis
        self.objective_stations = objective_stations
        self.clearance_stations = clearance_stations
        self.require_single_solid = bool(require_single_solid)
        self.preserve_volume = bool(preserve_volume)
        self.volume_tolerance = volume_tolerance
        self.preserve_outer_bounds = bool(preserve_outer_bounds)
        self.bbox_tolerance_mm = bbox_tolerance_mm
        self._clearance_required = any(
            item.hard and item.metric in {"min_sampled_clearance_mm", "clearance_mm", "clearance"}
            for item in self.task.constraints
        )

        from cadio.universal import _execute, _section_measure_detailed
        from cadio.math_core.geometry_snapshot import GeometrySnapshot

        self._execute = _execute
        self._section_measure_detailed = _section_measure_detailed
        self._snapshot_type = GeometrySnapshot
        self._baseline_shape = self._execute(self.source)
        self._baseline_snapshot = GeometrySnapshot.capture(self._baseline_shape)
        if self.require_single_solid and self._baseline_snapshot.solid_count != 1:
            raise ValueError(
                f"Baseline must contain exactly one solid; found {self._baseline_snapshot.solid_count}."
            )
        baseline_bbox = self._baseline_snapshot.bbox
        baseline_size = (
            baseline_bbox[1] - baseline_bbox[0],
            baseline_bbox[3] - baseline_bbox[2],
            baseline_bbox[5] - baseline_bbox[4],
        )
        for feature in self.features:
            if feature.get("allow_position_change", False):
                declared_size = feature.get("bbox_size_mm")
                if not isinstance(declared_size, (list, tuple)) or len(declared_size) != 3:
                    raise ValueError("Position optimization feature is missing bbox_size_mm.")
                if any(abs(float(a) - float(b)) > max(self.bbox_tolerance_mm, 1e-4)
                       for a, b in zip(declared_size, baseline_size)):
                    raise ValueError("bbox_size_mm in position feature context does not match the verified baseline B-Rep.")
        self._baseline_measurement = self._section_measure_detailed(
            self._baseline_shape, self.section_axis, self.bending_axis,
            stations=self.objective_stations, clearance_stations=self.clearance_stations,
        )
        self._baseline_inertia = self._baseline_measurement.inertia_mm4
        self._baseline_sections = list(self._baseline_measurement.objective_records)
        self._baseline_clearance = self._baseline_measurement.minimum_clearance_mm
        if self._baseline_inertia is None or not math.isfinite(float(self._baseline_inertia)) or self._baseline_inertia <= 0:
            raise ValueError("Baseline objective section coverage is incomplete or inertia is not positive.")
        if self._clearance_required:
            coverage = self._baseline_measurement.clearance_coverage
            if coverage.get("evaluated") != coverage.get("requested"):
                raise ValueError(f"Baseline clearance coverage is incomplete: {dict(coverage)}")

    @property
    def baseline_snapshot(self):
        return self._baseline_snapshot

    def build_shape(self, design: Mapping[str, float]):
        """Build a candidate Shape from the original source and one design map."""
        candidate_source = self.adapter.apply_all(self.source, list(self.features), design)
        return self._execute(candidate_source)

    def _station_metric_map(self, records: Sequence[Mapping[str, Any]]) -> dict[str, float]:
        values = [float(item["inertia_mm4"]) for item in records]
        if not values or any(not math.isfinite(value) or value <= 0 for value in values):
            raise ValueError("Section evaluator returned no finite, positive station inertias.")
        axis_key = f"I{self.bending_axis}"
        metrics: dict[str, float] = {}
        mean_value = sum(values) / len(values)
        min_value, max_value = min(values), max(values)
        aggregate = self.task.objective.aggregation
        if aggregate == "minimum":
            aggregate_value = min_value
        elif aggregate == "maximum":
            aggregate_value = max_value
        elif aggregate == "weighted_mean":
            aggregate_value = mean_value  # weighted_mean consumes station keys below
        else:
            aggregate_value = mean_value

        areas = [float(item["area_mm2"]) for item in records if "area_mm2" in item]
        if areas and any(not math.isfinite(value) or value <= 0 for value in areas):
            raise ValueError("Section evaluator returned an invalid section area.")
        metrics.update({
            "area_moment_of_inertia": aggregate_value,
            "section_inertia_mm4": aggregate_value,
            "mean_section_inertia_mm4": mean_value,
            "min_section_inertia_mm4": min_value,
            "max_section_inertia_mm4": max_value,
            axis_key: aggregate_value,
            f"{axis_key}_mean_mm4": mean_value,
            f"{axis_key}_min_mm4": min_value,
            f"{axis_key}_max_mm4": max_value,
        })
        for index, record in enumerate(records, start=1):
            value = float(record["inertia_mm4"])
            metrics[f"station_{index}_{axis_key}_mm4"] = value
            metrics[f"station_{index}_inertia_mm4"] = value
            if "area_mm2" in record:
                metrics[f"station_{index}_area_mm2"] = float(record["area_mm2"])
            fraction = float(record.get("station_fraction", index))
            metrics[f"station_at_{fraction:.6f}_{axis_key}_mm4"] = value
        return metrics

    def __call__(self, design: Mapping[str, float]) -> Evaluation:
        candidate = self.build_shape(design)
        snapshot = self._snapshot_type.capture(candidate)
        if self.require_single_solid and snapshot.solid_count != 1:
            raise ValueError(f"Candidate has {snapshot.solid_count} solids; exactly one is required.")

        volume_delta = self._baseline_snapshot.volume_relative_delta(snapshot)
        bbox_delta = self._baseline_snapshot.max_bbox_delta(snapshot)
        if self.preserve_volume and volume_delta > self.volume_tolerance:
            raise ValueError(
                f"Candidate volume changed by {volume_delta * 100:.6g}% "
                f"(limit {self.volume_tolerance * 100:.6g}%)."
            )
        if self.preserve_outer_bounds and bbox_delta > self.bbox_tolerance_mm:
            raise ValueError(
                f"Candidate bounding box changed by {bbox_delta:.6g} mm "
                f"(limit {self.bbox_tolerance_mm:.6g} mm)."
            )

        measurement = self._section_measure_detailed(
            candidate, self.section_axis, self.bending_axis,
            stations=self.objective_stations, clearance_stations=self.clearance_stations,
        )
        if measurement.inertia_mm4 is None:
            raise ValueError(f"Candidate objective section coverage is incomplete: {dict(measurement.objective_coverage)}")
        if self._clearance_required and measurement.clearance_coverage.get("evaluated") != measurement.clearance_coverage.get("requested"):
            raise ValueError(f"Candidate clearance coverage is incomplete: {dict(measurement.clearance_coverage)}")
        inertia, records, clearance = measurement
        metrics = self._station_metric_map(records)
        # Task metrics are explicit contracts. Known aliases are measured;
        # unknown requested metrics remain absent and are rejected by the
        # generic optimizer rather than being silently mapped to inertia.
        constraints: dict[str, float] = {
            "volume_mm3": snapshot.volume_mm3,
            "volume_relative_delta": volume_delta,
            "volume_change_percent": (snapshot.volume_mm3 / self._baseline_snapshot.volume_mm3 - 1.0) * 100.0,
            "bbox_max_deviation_mm": bbox_delta,
            "solid_count": float(snapshot.solid_count),
        }
        if clearance is not None and math.isfinite(float(clearance)):
            constraints["min_sampled_clearance_mm"] = float(clearance)
            constraints["clearance_mm"] = float(clearance)

        requested = set(self.task.objective.metric_names)
        if requested - set(metrics):
            # Keep diagnostics explicit; OptimizationProblem will reject the
            # evaluation because required metrics are missing.
            missing_metrics = sorted(requested - set(metrics))
        else:
            missing_metrics = []
        required_constraints = {item.metric for item in self.task.constraints}
        missing_constraints = sorted(required_constraints - set(constraints))
        diagnostics = {
            "geometry": snapshot.diagnostics(),
            "section_axis": self.section_axis,
            "bending_axis": self.bending_axis,
            "section_records": [dict(item) for item in records],
            "section_measurement_coverage": {"objective": dict(measurement.objective_coverage), "clearance": dict(measurement.clearance_coverage)},
            "sampled_clearance_mm": clearance,
            "volume_relative_delta": volume_delta,
            "bbox_max_deviation_mm": bbox_delta,
            "missing_requested_metrics": missing_metrics,
            "missing_requested_constraints": missing_constraints,
            "geometry_validation": "not_run",
            "geometry_validation_status": "not_run",
            "geometry_validation_scope": "new_validation_pipeline_not_invoked",
            "legacy_geometry_constraints": "passed" if not missing_metrics and not missing_constraints else "incomplete",
            "analysis_type": "sampled_geometric_section_inertia_not_FEA",
        }
        return Evaluation(
            metrics=metrics,
            constraints=constraints,
            valid=not missing_metrics and not missing_constraints,
            diagnostics=diagnostics,
        )

    def baseline_evaluation(self) -> Evaluation:
        """Return the unmodified model's measured metrics for comparison."""
        metrics = self._station_metric_map(self._baseline_sections)
        constraints = {
            "volume_mm3": self._baseline_snapshot.volume_mm3,
            "volume_relative_delta": 0.0,
            "volume_change_percent": 0.0,
            "bbox_max_deviation_mm": 0.0,
            "solid_count": float(self._baseline_snapshot.solid_count),
        }
        if self._baseline_clearance is not None and math.isfinite(float(self._baseline_clearance)):
            constraints["min_sampled_clearance_mm"] = float(self._baseline_clearance)
            constraints["clearance_mm"] = float(self._baseline_clearance)
        missing_metrics = sorted(set(self.task.objective.metric_names) - set(metrics))
        missing_constraints = sorted({item.metric for item in self.task.constraints} - set(constraints))
        return Evaluation(
            metrics=metrics,
            constraints=constraints,
            valid=not missing_metrics and not missing_constraints,
            diagnostics={
                "geometry": self._baseline_snapshot.diagnostics(),
                "section_axis": self.section_axis,
                "bending_axis": self.bending_axis,
                "section_records": [dict(item) for item in self._baseline_sections],
                "section_measurement_coverage": {"objective": dict(self._baseline_measurement.objective_coverage), "clearance": dict(self._baseline_measurement.clearance_coverage)},
                "sampled_clearance_mm": self._baseline_clearance,
                "missing_requested_metrics": missing_metrics,
                "missing_requested_constraints": missing_constraints,
                "geometry_validation": "baseline",
                "analysis_type": "sampled_geometric_section_inertia_not_FEA",
            },
        )
