"""Registry of explicitly recognized and permitted cut features.

No dependency on cadio.universal is imported here, avoiding circular imports.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping


_PLANES = {"XY", "XZ", "YZ"}
_AXES = {"X", "Y", "Z"}


def _read(obj: Any, name: str, default=None):
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_tuple(value) -> tuple:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Mapping):
        return tuple(value.keys())
    try:
        return tuple(value)
    except TypeError:
        return (value,)


@dataclass(frozen=True)
class RegisteredFeature:
    index: int
    operation: str
    plane: str
    section_axis: str | None
    profile_types: tuple[str, ...]
    line: int | None
    variable_chain: tuple[str, ...]
    parameter_kind: str | None
    boolean_composition: Any
    profile_ids: tuple[Any, ...]

    @classmethod
    def from_feature(cls, feature: Any) -> "RegisteredFeature":
        if not isinstance(feature, Mapping) and hasattr(feature, "public"):
            public_data = feature.public()
            if isinstance(public_data, Mapping):
                source = dict(public_data)
                # Preserve attributes not included in public().
                for key in (
                    "index", "operation", "plane", "section_axis",
                    "profile_types", "line", "variable_chain",
                    "parameter_kind", "boolean_tool", "profile_ids",
                ):
                    if key not in source and hasattr(feature, key):
                        source[key] = getattr(feature, key)
            else:
                source = feature
        else:
            source = feature

        index = _read(source, "index")
        if index is None:
            raise ValueError("Feature is missing its index.")
        index = int(index)
        if index < 0:
            raise ValueError("Feature index cannot be negative.")

        plane = str(_read(source, "plane", "")).upper()
        if plane not in _PLANES:
            raise ValueError(f"Unsupported or missing feature plane: {plane!r}")

        axis = _read(source, "section_axis")
        if axis is not None:
            axis = str(axis).upper()
            if axis not in _AXES:
                raise ValueError(f"Unsupported section axis: {axis!r}")

        profile_ids = _read(source, "profile_ids", ())
        if isinstance(profile_ids, Mapping):
            profile_ids = tuple(profile_ids.values())
        else:
            profile_ids = _as_tuple(profile_ids)

        line = _read(source, "line")
        if line is not None:
            line = int(line)

        return cls(
            index=index,
            operation=str(_read(source, "operation", "unknown")),
            plane=plane,
            section_axis=axis,
            profile_types=tuple(str(x) for x in _as_tuple(
                _read(source, "profile_types", ())
            )),
            line=line,
            variable_chain=tuple(str(x) for x in _as_tuple(
                _read(source, "variable_chain", ())
            )),
            parameter_kind=(
                None if _read(source, "parameter_kind") is None
                else str(_read(source, "parameter_kind"))
            ),
            boolean_composition=_read(
                source, "boolean_composition",
                _read(source, "boolean_tool")
            ),
            profile_ids=profile_ids,
        )

    def public(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "operation": self.operation,
            "plane": self.plane,
            "section_axis": self.section_axis,
            "profile_types": list(self.profile_types),
            "line": self.line,
            "variable_chain": list(self.variable_chain),
            "parameter_kind": self.parameter_kind,
            "boolean_composition": self.boolean_composition,
            "profile_ids": list(self.profile_ids),
        }


class FeatureRegistry:
    def __init__(self, features: Iterable[RegisteredFeature]):
        items = tuple(sorted(features, key=lambda item: item.index))
        indices = [item.index for item in items]
        if len(indices) != len(set(indices)):
            raise ValueError("Duplicate feature indices are not allowed.")
        self._features = items
        self._by_id = {item.index: item for item in items}

    @classmethod
    def from_features(cls, features: Iterable[Any]) -> "FeatureRegistry":
        return cls(RegisteredFeature.from_feature(item) for item in features)

    @property
    def features(self) -> tuple[RegisteredFeature, ...]:
        return self._features

    @property
    def count(self) -> int:
        return len(self._features)

    def by_id(self, index: int) -> RegisteredFeature:
        try:
            return self._by_id[int(index)]
        except KeyError as exc:
            raise KeyError(f"Unknown feature index: {index}") from exc

    def by_plane(self, plane: str) -> tuple[RegisteredFeature, ...]:
        plane = str(plane).upper()
        if plane not in _PLANES:
            raise ValueError(f"Unsupported plane: {plane!r}")
        return tuple(item for item in self._features if item.plane == plane)

    def public(self) -> list[dict[str, Any]]:
        return [item.public() for item in self._features]
