"""Immutable snapshot of the original CadQuery solid.

This module deliberately does not import CadQuery at module-import time.
It accepts CadQuery Shape objects through their public API.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


@dataclass(frozen=True)
class GeometrySnapshot:
    bbox: tuple[float, float, float, float, float, float]
    volume_mm3: float
    solid_count: int
    shell_count: int
    face_count: int
    edge_count: int
    vertex_count: int
    is_valid: bool

    @classmethod
    def capture(cls, shape: Any) -> "GeometrySnapshot":
        if shape is None:
            raise ValueError("Cannot capture an empty shape.")

        try:
            bb = shape.BoundingBox()
            bbox = (
                float(bb.xmin), float(bb.xmax),
                float(bb.ymin), float(bb.ymax),
                float(bb.zmin), float(bb.zmax),
            )
            volume = float(shape.Volume())
            solids = len(shape.Solids())
            shells = len(shape.Shells())
            faces = len(shape.Faces())
            edges = len(shape.Edges())
            vertices = len(shape.Vertices())
            valid = bool(shape.isValid())
        except Exception as exc:
            raise ValueError(f"Unable to capture shape geometry: {exc}") from exc

        values = (*bbox, volume)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("Shape contains non-finite geometric values.")
        if any(bbox[i] > bbox[i + 1] for i in (0, 2, 4)):
            raise ValueError("Invalid bounding box.")
        if volume <= 0:
            raise ValueError("Shape volume must be positive.")
        if solids < 1:
            raise ValueError("Shape must contain at least one solid.")
        if not valid:
            raise ValueError("Shape is not a valid B-Rep.")

        return cls(
            bbox=bbox,
            volume_mm3=volume,
            solid_count=solids,
            shell_count=shells,
            face_count=faces,
            edge_count=edges,
            vertex_count=vertices,
            is_valid=valid,
        )

    def bbox_delta(self, other: "GeometrySnapshot") -> tuple[float, ...]:
        """Absolute delta for xmin, xmax, ymin, ymax, zmin, zmax."""
        return tuple(abs(a - b) for a, b in zip(self.bbox, other.bbox))

    def max_bbox_delta(self, other: "GeometrySnapshot") -> float:
        return max(self.bbox_delta(other))

    def matches_outer_bounds(
        self, other: "GeometrySnapshot", tolerance_mm: float
    ) -> bool:
        if tolerance_mm < 0:
            raise ValueError("Tolerance cannot be negative.")
        return self.max_bbox_delta(other) <= tolerance_mm

    def volume_relative_delta(self, other: "GeometrySnapshot") -> float:
        denominator = abs(self.volume_mm3)
        if denominator == 0:
            raise ValueError("Reference volume is zero.")
        return abs(other.volume_mm3 - self.volume_mm3) / denominator

    def topology_compatible(self, other: "GeometrySnapshot") -> bool:
        """Conservative preliminary check, not a semantic topology proof.

        Face/edge/vertex counts are diagnostic only: OpenCascade may split
        or merge B-Rep entities without changing the physical construction.
        """
        return (
            self.solid_count == other.solid_count
            and self.shell_count == other.shell_count
        )

    def diagnostics(self) -> dict[str, Any]:
        return {
            "bbox": list(self.bbox),
            "volume_mm3": self.volume_mm3,
            "solid_count": self.solid_count,
            "shell_count": self.shell_count,
            "face_count": self.face_count,
            "edge_count": self.edge_count,
            "vertex_count": self.vertex_count,
            "is_valid": self.is_valid,
        }
