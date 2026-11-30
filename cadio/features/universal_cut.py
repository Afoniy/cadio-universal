from __future__ import annotations

import ast
import hashlib
import math
from typing import Any, Mapping

from .registry import FeatureAdapter, FeatureRegistry, feature_registry


class UniversalCutFeatureAdapter(FeatureAdapter):
    """Bridge the existing AST cut recognizer to the NextGen adapter contract.

    Discovery is static: it calls ``extract_cut_features`` and does not execute
    the user's model. ``apply`` uses the existing safe parameterizer and emits
    literal-valued CadQuery source. Actual B-Rep verification must still be
    performed by a CAD evaluator after the returned source is explicitly run.
    """

    feature_type = "cut_profile"

    @staticmethod
    def _context(context: Mapping[str, Any] | None) -> dict[str, Any]:
        if context is not None and not isinstance(context, Mapping):
            raise TypeError("geometry_context must be a mapping.")
        raw = dict(context or {})

        def read_bool(name: str, default: bool) -> bool:
            value = raw.get(name, default)
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be a boolean.")
            return value

        def read_number(name: str, default: float) -> float:
            value = raw.get(name, default)
            if isinstance(value, bool):
                raise ValueError(f"{name} must be a finite number.")
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} must be a finite number.") from exc
            if not math.isfinite(number):
                raise ValueError(f"{name} must be a finite number.")
            return number

        max_aspect = read_number("max_aspect_ratio", 2.0)
        if not 1.0 < max_aspect <= 5.0:
            raise ValueError("max_aspect_ratio must be in (1, 5].")
        max_size = read_number("max_size_scale", 1.5)
        if not 1.0 < max_size <= 3.0:
            raise ValueError("max_size_scale must be in (1, 3].")

        allow_position = read_bool("allow_position_change", False)
        bbox_size = raw.get("bbox_size_mm")
        if allow_position:
            if not isinstance(bbox_size, (list, tuple)) or len(bbox_size) != 3:
                raise ValueError("Position optimization requires bbox_size_mm=[X, Y, Z] from a verified baseline B-Rep.")
            checked_bbox = []
            for value in bbox_size:
                if isinstance(value, bool):
                    raise ValueError("bbox_size_mm must contain three positive finite dimensions.")
                try:
                    dimension = float(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError("bbox_size_mm must contain three positive finite dimensions.") from exc
                if not math.isfinite(dimension) or dimension <= 0:
                    raise ValueError("bbox_size_mm must contain three positive finite dimensions.")
                checked_bbox.append(dimension)
            bbox_size = tuple(checked_bbox)

        volume_tolerance = read_number("volume_tolerance", 5e-4)
        bbox_tolerance = read_number("bbox_tolerance_mm", 0.05)
        if not 0 <= volume_tolerance <= 0.05:
            raise ValueError("volume_tolerance must be in [0, 0.05].")
        if bbox_tolerance < 0:
            raise ValueError("bbox_tolerance_mm must be finite and non-negative.")

        return {
            "allow_size_change": read_bool("allow_size_change", False),
            "allow_position_change": allow_position,
            "max_aspect_ratio": max_aspect,
            "max_size_scale": max_size,
            "bbox_size_mm": list(bbox_size) if bbox_size is not None else None,
            "validation": {
                "require_single_solid": read_bool("require_single_solid", True),
                "preserve_volume": read_bool("preserve_volume", True),
                "volume_tolerance": volume_tolerance,
                "preserve_outer_bounds": read_bool("preserve_outer_bounds", True),
                "bbox_tolerance_mm": bbox_tolerance,
            },
        }

    @staticmethod
    def _profile_ids(public_feature: Mapping[str, Any]) -> tuple[int, ...]:
        profiles = public_feature.get("profiles", [])
        ids = []
        for profile in profiles:
            if not isinstance(profile, Mapping):
                continue
            profile_id = profile.get("profile_id")
            if profile_id is not None:
                ids.append(int(profile_id))
        return tuple(sorted(set(ids)))

    def discover(self, source: str,
                 geometry_context: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Source code must be a non-empty string.")
        from cadio.universal import extract_cut_features

        context = self._context(geometry_context)
        found = extract_cut_features(source)
        source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
        position_supported = bool(found) and all(item.parameter_kind == "tool" for item in found)
        if context["allow_position_change"] and not position_supported:
            raise ValueError("Position optimization currently requires every recognized cutter to be cut(tool).")

        records = []
        for item in found:
            public = item.public()
            profile_ids = self._profile_ids(public)
            if not profile_ids:
                continue
            public.update({
                "feature_id": f"cut:{source_hash[:16]}:{item.index}:{item.line}:{item.column}",
                "feature_type": self.feature_type,
                # This confidence is about the AST pattern only, not B-Rep validity.
                "recognition_confidence": 1.0,
                "recognition_mode": "static_python_ast",
                "geometry_verified": False,
                "source_sha256": source_hash,
                "profile_ids": list(profile_ids),
                "allow_size_change": context["allow_size_change"],
                "allow_position_change": context["allow_position_change"],
                "position_optimization_supported": position_supported,
                "max_aspect_ratio": context["max_aspect_ratio"],
                "max_size_scale": context["max_size_scale"],
                "bbox_size_mm": context["bbox_size_mm"],
                "validation": dict(context["validation"]),
            })
            records.append(public)
        return records

    def design_variables(self, feature: Mapping[str, Any]) -> list[dict[str, Any]]:
        feature_id = str(feature.get("feature_id", "feature"))
        index = int(feature.get("index", 0))
        max_aspect = float(feature.get("max_aspect_ratio", 2.0))
        aspect_bound = math.log(max_aspect)
        max_size = float(feature.get("max_size_scale", 1.5))
        size_bound = math.log(max_size)
        variables: list[dict[str, Any]] = []

        profile_ids = tuple(sorted(set(int(value) for value in feature.get("profile_ids", []))))
        for profile_id in profile_ids:
            target = f"profile:{profile_id}"
            variables.append({
                "name": f"cut_profile_{profile_id}_aspect_log",
                "target": target,
                "parameter": "aspect_log",
                "lower": -aspect_bound,
                "upper": aspect_bound,
                "initial": 0.0,
                "kind": "continuous",
                "unit": "log-ratio",
                "description": f"Анизотропное изменение формы профиля {profile_id}; площадь профиля сохраняется",
            })
            if feature.get("allow_size_change", False):
                variables.append({
                    "name": f"cut_profile_{profile_id}_size_log",
                    "target": target,
                    "parameter": "size_log",
                    "lower": -size_bound,
                    "upper": size_bound,
                    "initial": 0.0,
                    "kind": "continuous",
                    "unit": "log-scale",
                    "description": f"Изменение общего масштаба профиля {profile_id}; требует проверки объёма/материала",
                })

        if feature.get("allow_position_change", False):
            if not feature.get("position_optimization_supported", False):
                raise ValueError("Position optimization is not supported for this cut-feature set.")
            bbox_size = feature.get("bbox_size_mm")
            if not isinstance(bbox_size, (list, tuple)) or len(bbox_size) != 3:
                raise ValueError("Missing verified bbox_size_mm for position variables.")
            plane_axes = {"XY": (0, 1), "XZ": (0, 2), "YZ": (1, 2)}
            u_axis, v_axis = plane_axes[str(feature["plane"]).upper()]
            u_limit = max(0.5, float(bbox_size[u_axis]) * 0.12)
            v_limit = max(0.5, float(bbox_size[v_axis]) * 0.12)
            for parameter, limit, unit in (
                ("shift_u_mm", u_limit, "mm"),
                ("shift_v_mm", v_limit, "mm"),
            ):
                variables.append({
                    "name": f"cut_{index}_{parameter}",
                    "target": f"cut:{index}",
                    "parameter": parameter,
                    "lower": -limit,
                    "upper": limit,
                    "initial": 0.0,
                    "kind": "continuous",
                    "unit": unit,
                    "description": f"Смещение cut-инструмента {index} в локальной плоскости {feature['plane']}",
                })
        return variables

    @staticmethod
    def _literalize_parameters(source: str, values: Mapping[str, float]) -> str:
        tree = ast.parse(source)
        lines = source.splitlines(keepends=True)
        offsets = []
        offset = 0
        for line in lines:
            offsets.append(offset)
            offset += len(line)
        edits = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Load):
                continue
            if node.id not in values:
                continue
            line = lines[node.lineno - 1]
            char_column = len(line.encode("utf-8")[:node.col_offset].decode("utf-8"))
            start = offsets[node.lineno - 1] + char_column
            edits.append((start, start + len(node.id), repr(float(values[node.id]))))
        result = source
        for start, end, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
            result = result[:start] + replacement + result[end:]
        compile(result, "<cadio-nextgen-parameterized-model>", "exec")
        return result

    @staticmethod
    def _verify_feature_revision(source: str, feature: Mapping[str, Any]) -> None:
        expected_hash = str(feature.get("source_sha256", ""))
        actual_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
        if not expected_hash or expected_hash != actual_hash:
            raise ValueError(
                "Feature record belongs to a different source revision; "
                "rediscover features before applying changes."
            )

    def apply_all(
        self,
        source: str,
        features: list[Mapping[str, Any]],
        values: Mapping[str, float],
    ) -> str:
        """Apply variables for several discovered cut features in one rewrite.

        This avoids sequentially rewriting source code with stale AST feature
        records. All records must come from the same immutable source revision.
        Unspecified recognized variables are set to their neutral values.
        """
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Source code must be a non-empty string.")
        if not isinstance(features, (list, tuple)) or not features:
            raise ValueError("At least one discovered cut feature is required.")
        if not isinstance(values, Mapping):
            raise TypeError("Design values must be a mapping.")

        for feature in features:
            if not isinstance(feature, Mapping):
                raise TypeError("Every feature record must be a mapping.")
            self._verify_feature_revision(source, feature)

        from cadio.universal import _parameterize, extract_cut_features

        all_features = extract_cut_features(source)
        by_index = {int(item.index): item for item in all_features}
        selected_indices: set[int] = set()
        for record in features:
            index = int(record.get("index", -1))
            if index < 0 or index not in by_index:
                raise ValueError("Selected cut feature no longer exists in the source.")
            selected = by_index[index]
            if (selected.line != int(record.get("line", -1))
                    or selected.column != int(record.get("column", -1))
                    or selected.operation != str(record.get("operation", ""))):
                raise ValueError("Selected cut feature location or operation changed; rediscover features.")
            selected_indices.add(index)
        if len(selected_indices) != len(features):
            raise ValueError("Duplicate cut feature records were supplied.")

        # All variables are collected against the same source revision. Shared
        # profile IDs appear once; conflicts are rejected rather than guessed.
        known_variables: dict[str, dict[str, Any]] = {}
        for record in features:
            for definition in self.design_variables(record):
                previous = known_variables.get(definition["name"])
                if previous is not None and previous != definition:
                    raise ValueError(f"Conflicting definitions for design variable {definition['name']!r}.")
                known_variables[definition["name"]] = definition
        unknown = set(values) - set(known_variables)
        if unknown:
            raise ValueError(f"Unknown design variables: {sorted(unknown)}")

        normalized_values: dict[str, float] = {}
        for name, raw in values.items():
            if isinstance(raw, bool):
                raise ValueError(f"Design variable {name!r} must be finite and numeric, not bool.")
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Design variable {name!r} must be finite and numeric.") from exc
            if not math.isfinite(value):
                raise ValueError(f"Design variable {name!r} must be finite and numeric.")
            definition = known_variables[name]
            lower, upper = float(definition["lower"]), float(definition["upper"])
            if value < lower - 1e-12 or value > upper + 1e-12:
                raise ValueError(f"Design variable {name!r}={value:g} is outside [{lower:g}, {upper:g}].")
            normalized_values[name] = min(upper, max(lower, value))

        optimize_sizes = any(item["parameter"] == "size_log" for item in known_variables.values())
        optimize_positions = any(item["parameter"] in {"shift_u_mm", "shift_v_mm"}
                                 for item in known_variables.values())
        if optimize_positions and not all(item.parameter_kind == "tool" for item in all_features):
            raise ValueError("Position optimization requires every recognized feature to be cut(tool).")

        parameterized = _parameterize(
            source, all_features,
            optimize_positions=optimize_positions,
            optimize_sizes=optimize_sizes,
        )
        profile_ids = sorted({
            int(profile_id)
            for item in all_features
            for profile_id in item.profile_ids.values()
        })
        parameter_values: dict[str, float] = {}
        for profile_id in profile_ids:
            parameter_values[f"cadio_aspect_{profile_id}"] = 0.0
            if optimize_sizes:
                parameter_values[f"cadio_size_{profile_id}"] = 0.0
        if optimize_positions:
            for item in all_features:
                parameter_values[f"cadio_shift_u_{item.index}"] = 0.0
                parameter_values[f"cadio_shift_v_{item.index}"] = 0.0

        for variable_name, value in normalized_values.items():
            definition = known_variables[variable_name]
            target = str(definition["target"])
            parameter = str(definition["parameter"])
            if target.startswith("profile:"):
                profile_id = int(target.split(":", 1)[1])
                if parameter == "aspect_log":
                    internal_name = f"cadio_aspect_{profile_id}"
                elif parameter == "size_log":
                    internal_name = f"cadio_size_{profile_id}"
                else:
                    raise ValueError(f"Unsupported profile parameter {parameter!r}.")
            elif target.startswith("cut:"):
                feature_index = int(target.split(":", 1)[1])
                if parameter == "shift_u_mm":
                    internal_name = f"cadio_shift_u_{feature_index}"
                elif parameter == "shift_v_mm":
                    internal_name = f"cadio_shift_v_{feature_index}"
                else:
                    raise ValueError(f"Unsupported cut parameter {parameter!r}.")
            else:
                raise ValueError(f"Unsupported design-variable target {target!r}.")
            if internal_name not in parameter_values:
                raise ValueError(f"Design variable {variable_name!r} does not map to a parameterized source variable.")
            parameter_values[internal_name] = value

        return self._literalize_parameters(parameterized, parameter_values)

    def apply(self, source: str, feature: Mapping[str, Any], values: Mapping[str, float]) -> str:
        """Apply one feature; use :meth:`apply_all` for coordinated edits."""
        return self.apply_all(source, [feature], values)

    def validate(self, before: Any, after: Any, feature: Mapping[str, Any]) -> list[str]:
        from cadio.math_core.geometry_snapshot import GeometrySnapshot

        errors: list[str] = []
        try:
            before_snapshot = before if isinstance(before, GeometrySnapshot) else GeometrySnapshot.capture(before)
        except Exception as exc:
            return [f"Initial geometry snapshot failed: {type(exc).__name__}: {exc}"]
        try:
            after_snapshot = after if isinstance(after, GeometrySnapshot) else GeometrySnapshot.capture(after)
        except Exception as exc:
            return [f"Candidate geometry snapshot failed: {type(exc).__name__}: {exc}"]

        settings = feature.get("validation", {})
        if not isinstance(settings, Mapping):
            settings = {}
        if settings.get("require_single_solid", True) and after_snapshot.solid_count != 1:
            errors.append(f"Candidate has {after_snapshot.solid_count} solids; exactly one is required.")
        if settings.get("preserve_volume", True):
            tolerance = float(settings.get("volume_tolerance", 5e-4))
            delta = before_snapshot.volume_relative_delta(after_snapshot)
            if delta > tolerance:
                errors.append(f"Volume changed by {delta * 100:.6g}% (limit {tolerance * 100:.6g}%).")
        if settings.get("preserve_outer_bounds", True):
            tolerance = float(settings.get("bbox_tolerance_mm", 0.05))
            delta = before_snapshot.max_bbox_delta(after_snapshot)
            if delta > tolerance:
                errors.append(f"Outer bounding box changed by {delta:.6g} mm (limit {tolerance:.6g} mm).")
        return errors


def register_universal_cut_adapter(registry: FeatureRegistry | None = None) -> FeatureRegistry:
    """Register the Universal cut-profile bridge once and return the registry."""
    target = registry if registry is not None else feature_registry
    if "cut_profile" not in target:
        target.register(UniversalCutFeatureAdapter())
    return target
