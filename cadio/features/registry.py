from __future__ import annotations

from abc import ABC, abstractmethod
import math
from typing import Any, Iterable, Mapping


class FeatureAdapter(ABC):
    """Contract for one family of editable CAD construction features.

    ``recognition_confidence`` describes static recognition only. It must not
    be used as evidence that the underlying B-Rep is valid or that the feature
    can be safely modified. Geometry validation remains a separate step.
    """

    feature_type: str

    @abstractmethod
    def discover(self, source: str, geometry_context: Mapping[str, Any] | None = None) -> Iterable[dict[str, Any]]:
        """Return feature records with stable ``feature_id`` and confidence."""

    @abstractmethod
    def design_variables(self, feature: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Describe editable parameters and admissible bounds."""

    @abstractmethod
    def apply(self, source: str, feature: Mapping[str, Any], values: Mapping[str, float]) -> str:
        """Return source with the requested, explicitly mapped changes."""

    @abstractmethod
    def validate(self, before: Any, after: Any, feature: Mapping[str, Any]) -> list[str]:
        """Return validation errors; an empty list means adapter checks passed."""


class FeatureRegistry:
    """Registry and validation boundary for feature-family adapters.

    This is deliberately different from ``cadio.math_core.FeatureRegistry``:
    that registry stores recognized cut-feature records; this one stores the
    code adapters that know how to discover, parameterize and validate them.
    """

    def __init__(self) -> None:
        self._adapters: dict[str, FeatureAdapter] = {}

    def register(self, adapter: FeatureAdapter, *, replace: bool = False) -> None:
        key = str(getattr(adapter, "feature_type", "")).strip().lower()
        if not key:
            raise ValueError("Feature adapter must define feature_type.")
        required = ("discover", "design_variables", "apply", "validate")
        if any(not callable(getattr(adapter, name, None)) for name in required):
            raise TypeError(f"Feature adapter {key!r} does not implement the complete adapter contract.")
        if key in self._adapters and not replace:
            raise ValueError(f"Feature adapter {key!r} is already registered.")
        self._adapters[key] = adapter

    def get(self, feature_type: str) -> FeatureAdapter:
        key = str(feature_type).strip().lower()
        try:
            return self._adapters[key]
        except KeyError as exc:
            raise KeyError(f"No adapter registered for feature type {key!r}.") from exc

    def types(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters))

    def __contains__(self, feature_type: str) -> bool:
        return str(feature_type).strip().lower() in self._adapters

    @staticmethod
    def _normalize_record(record: Any, expected_type: str) -> dict[str, Any]:
        if not isinstance(record, Mapping):
            raise TypeError(f"Adapter {expected_type!r} returned a non-mapping feature record.")
        normalized = dict(record)
        feature_id = normalized.get("feature_id", normalized.get("id"))
        if not isinstance(feature_id, str) or not feature_id.strip():
            raise ValueError(f"Adapter {expected_type!r} returned a feature without a stable string feature_id.")
        normalized["feature_id"] = feature_id.strip()
        declared_type = str(normalized.get("feature_type", expected_type)).strip().lower()
        if declared_type != expected_type:
            raise ValueError(
                f"Adapter {expected_type!r} returned mismatched feature_type {declared_type!r}."
            )
        normalized["feature_type"] = expected_type
        confidence = normalized.get("recognition_confidence")
        if isinstance(confidence, bool):
            raise ValueError("recognition_confidence must be a finite number in [0, 1].")
        try:
            confidence = float(confidence)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("recognition_confidence must be a finite number in [0, 1].") from exc
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError("recognition_confidence must be a finite number in [0, 1].")
        normalized["recognition_confidence"] = confidence
        normalized.setdefault("geometry_verified", False)
        return normalized

    def discover(self, feature_type: str, source: str,
                 geometry_context: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        if not isinstance(source, str):
            raise TypeError("Source code must be a string.")
        key = str(feature_type).strip().lower()
        adapter = self.get(key)
        records = adapter.discover(source, geometry_context)
        if records is None:
            raise ValueError(f"Adapter {key!r} returned None instead of an iterable.")
        normalized = [self._normalize_record(item, key) for item in records]
        ids = [item["feature_id"] for item in normalized]
        if len(ids) != len(set(ids)):
            raise ValueError(f"Adapter {key!r} returned duplicate feature IDs.")
        return normalized

    def discover_all(self, source: str,
                     geometry_context: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        seen: set[str] = set()
        for feature_type in self.types():
            for feature in self.discover(feature_type, source, geometry_context):
                feature_id = feature["feature_id"]
                if feature_id in seen:
                    raise ValueError(f"Duplicate feature ID across adapters: {feature_id!r}.")
                seen.add(feature_id)
                found.append(feature)
        return found

    def design_variables(self, feature: Mapping[str, Any]) -> list[dict[str, Any]]:
        if not isinstance(feature, Mapping):
            raise TypeError("Feature record must be a mapping.")
        feature_type = str(feature.get("feature_type", "")).strip().lower()
        adapter = self.get(feature_type)
        raw_variables = adapter.design_variables(feature)
        if raw_variables is None:
            raise ValueError(f"Adapter {feature_type!r} returned None for design variables.")
        if not isinstance(raw_variables, (list, tuple)):
            raise TypeError(f"Adapter {feature_type!r} design variables must be a list.")
        from cadio.nextgen.task_spec import DesignVariableSpec
        normalized = []
        names = set()
        for item in raw_variables:
            if not isinstance(item, Mapping):
                raise TypeError("Design variable definitions must be mappings.")
            spec = DesignVariableSpec(**dict(item))
            if spec.name in names:
                raise ValueError(f"Adapter {feature_type!r} returned duplicate variable {spec.name!r}.")
            names.add(spec.name)
            normalized.append({
                "name": spec.name,
                "target": spec.target,
                "parameter": spec.parameter,
                "lower": spec.lower,
                "upper": spec.upper,
                "initial": spec.initial,
                "kind": spec.kind,
                "unit": spec.unit,
                "description": spec.description,
            })
        return normalized

    def apply(self, source: str, feature: Mapping[str, Any],
              values: Mapping[str, float]) -> str:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Source code must be a non-empty string.")
        if not isinstance(feature, Mapping):
            raise TypeError("Feature record must be a mapping.")
        if not isinstance(values, Mapping):
            raise TypeError("Design values must be a mapping.")
        feature_type = str(feature.get("feature_type", "")).strip().lower()
        adapter = self.get(feature_type)
        definitions = {item["name"]: item for item in self.design_variables(feature)}
        normalized_values: dict[str, float] = {}
        unknown = set(values) - set(definitions)
        if unknown:
            raise ValueError(f"Unknown design variables for feature {feature.get('feature_id')}: {sorted(unknown)}")
        for name, raw_value in values.items():
            key = str(name).strip()
            if not key or isinstance(raw_value, bool):
                raise ValueError("Design values require non-empty names and finite numeric values.")
            try:
                value = float(raw_value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Design variable {key!r} must be finite and numeric.") from exc
            if not math.isfinite(value):
                raise ValueError(f"Design variable {key!r} must be finite and numeric.")
            if key not in definitions:
                raise ValueError(f"Unknown design variable {key!r}.")
            spec = definitions[key]
            if value < spec["lower"] - 1e-12 or value > spec["upper"] + 1e-12:
                raise ValueError(
                    f"Design variable {key!r}={value:g} is outside its bounds "
                    f"[{spec['lower']:g}, {spec['upper']:g}]."
                )
            normalized_values[key] = min(spec["upper"], max(spec["lower"], value))
        result = adapter.apply(source, feature, normalized_values)
        if not isinstance(result, str) or not result.strip():
            raise ValueError(f"Adapter {feature_type!r} did not return non-empty source code.")
        return result

    def validate(self, feature: Mapping[str, Any], before: Any, after: Any) -> list[str]:
        if not isinstance(feature, Mapping):
            raise TypeError("Feature record must be a mapping.")
        feature_type = str(feature.get("feature_type", "")).strip().lower()
        errors = self.get(feature_type).validate(before, after, feature)
        if errors is None:
            raise ValueError(f"Adapter {feature_type!r} returned None from validate().")
        if not isinstance(errors, (list, tuple)):
            raise TypeError(f"Adapter {feature_type!r} validate() must return a list of strings.")
        normalized = []
        for error in errors:
            if not isinstance(error, str) or not error.strip():
                raise ValueError(f"Adapter {feature_type!r} returned an invalid validation error.")
            normalized.append(error.strip())
        return normalized


feature_registry = FeatureRegistry()
