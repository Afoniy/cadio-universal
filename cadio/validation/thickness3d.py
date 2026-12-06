"""Experimental 3D wall-thickness estimator based on a tessellated B-Rep.

This is a diagnostic estimator, not a certified minimum-thickness proof.
It uses triangle-centroid samples and inward normal rays accelerated by a BVH.
A detected sub-limit sample is a failure. No detected violation remains
``inconclusive`` by design: finite mesh sampling cannot prove that a thinner
feature does not exist between samples.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import operator
from typing import Any, Iterable, Sequence

from .model import ValidationStatus


Vec3 = tuple[float, float, float]
Triangle = tuple[int, int, int]


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _mul(a: Vec3, scale: float) -> Vec3:
    return (a[0] * scale, a[1] * scale, a[2] * scale)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: Vec3) -> Vec3:
    length = _norm(a)
    if length <= 0 or not math.isfinite(length):
        raise ValueError("Cannot normalize a zero/non-finite vector.")
    return _mul(a, 1.0 / length)


def _as_vec3(value: Sequence[float]) -> Vec3:
    if len(value) != 3:
        raise ValueError("Mesh vertices must have exactly three coordinates.")
    result = tuple(float(item) for item in value)
    if not all(math.isfinite(item) for item in result):
        raise ValueError("Mesh vertex coordinates must be finite.")
    return result  # type: ignore[return-value]


@dataclass(frozen=True)
class SurfaceMesh:
    vertices: tuple[Vec3, ...]
    triangles: tuple[Triangle, ...]

    def __init__(self, vertices: Iterable[Sequence[float]], triangles: Iterable[Sequence[int]]):
        normalized_vertices = tuple(_as_vec3(item) for item in vertices)
        normalized_triangles: list[Triangle] = []
        for raw in triangles:
            if len(raw) != 3:
                raise ValueError("Every mesh face must be a triangle.")
            parsed = []
            for index in raw:
                if isinstance(index, bool):
                    raise ValueError("Triangle indices must be integers; bool is not accepted.")
                try:
                    parsed.append(operator.index(index))
                except TypeError as exc:
                    raise ValueError("Triangle indices must be integers; fractional values are not accepted.") from exc
            indices = tuple(parsed)
            if any(index < 0 or index >= len(normalized_vertices) for index in indices):
                raise ValueError("Triangle index is outside the vertex array.")
            if len(set(indices)) != 3:
                raise ValueError("Degenerate triangle index set.")
            normalized_triangles.append(indices)  # type: ignore[arg-type]
        if len(normalized_vertices) < 4 or len(normalized_triangles) < 4:
            raise ValueError("A closed 3D mesh requires at least four vertices and triangles.")
        object.__setattr__(self, "vertices", normalized_vertices)
        object.__setattr__(self, "triangles", tuple(normalized_triangles))


@dataclass(frozen=True)
class ThicknessOptions:
    max_samples: int = 4096
    mesh_deflection_mm: float = 0.1
    angular_tolerance_rad: float = 0.15
    ray_start_offset_mm: float | None = None
    minimum_wall_mm: float | None = None
    comparison_tolerance_mm: float = 1e-6

    def __post_init__(self) -> None:
        if isinstance(self.max_samples, bool):
            raise ValueError("max_samples must be a positive integer.")
        try:
            parsed_samples = operator.index(self.max_samples)
        except TypeError as exc:
            raise ValueError("max_samples must be a positive integer.") from exc
        if parsed_samples <= 0:
            raise ValueError("max_samples must be a positive integer.")
        object.__setattr__(self, "max_samples", parsed_samples)
        for name in ("mesh_deflection_mm", "angular_tolerance_rad", "comparison_tolerance_mm"):
            raw = getattr(self, name)
            if isinstance(raw, bool):
                raise ValueError(f"{name} must be finite and positive.")
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} must be finite and positive.") from exc
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive.")
            object.__setattr__(self, name, value)
        if self.ray_start_offset_mm is not None:
            if isinstance(self.ray_start_offset_mm, bool):
                raise ValueError("ray_start_offset_mm must be finite and positive.")
            try:
                value = float(self.ray_start_offset_mm)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("ray_start_offset_mm must be finite and positive.") from exc
            if not math.isfinite(value) or value <= 0:
                raise ValueError("ray_start_offset_mm must be finite and positive.")
            object.__setattr__(self, "ray_start_offset_mm", value)
        if self.minimum_wall_mm is not None:
            if isinstance(self.minimum_wall_mm, bool):
                raise ValueError("minimum_wall_mm must be finite and non-negative.")
            try:
                value = float(self.minimum_wall_mm)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("minimum_wall_mm must be finite and non-negative.") from exc
            if not math.isfinite(value) or value < 0:
                raise ValueError("minimum_wall_mm must be finite and non-negative.")
            object.__setattr__(self, "minimum_wall_mm", value)




@dataclass(frozen=True)
class ThicknessSample:
    triangle_index: int
    point_mm: Vec3
    inward_direction: Vec3
    thickness_mm: float


@dataclass(frozen=True)
class ThicknessReport:
    status: ValidationStatus
    minimum_sampled_mm: float | None
    percentile_10_mm: float | None
    median_sampled_mm: float | None
    maximum_sampled_mm: float | None
    sample_count: int
    ray_hit_count: int
    no_hit_count: int
    candidate_triangle_count: int
    mesh_edge_count: int
    sample_coverage: float
    minimum_required_mm: float | None
    critical_sample_count: int
    samples: tuple[ThicknessSample, ...] = ()
    warnings: tuple[str, ...] = ()
    certification: str = "not_certified"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "minimum_sampled_mm": self.minimum_sampled_mm,
            "percentile_10_mm": self.percentile_10_mm,
            "median_sampled_mm": self.median_sampled_mm,
            "maximum_sampled_mm": self.maximum_sampled_mm,
            "sample_count": self.sample_count,
            "ray_hit_count": self.ray_hit_count,
            "no_hit_count": self.no_hit_count,
            "candidate_triangle_count": self.candidate_triangle_count,
            "mesh_edge_count": self.mesh_edge_count,
            "sample_coverage": self.sample_coverage,
            "minimum_required_mm": self.minimum_required_mm,
            "critical_sample_count": self.critical_sample_count,
            "warnings": list(self.warnings),
            "certification": self.certification,
            "samples": [
                {"triangle_index": s.triangle_index, "point_mm": list(s.point_mm),
                 "inward_direction": list(s.inward_direction), "thickness_mm": s.thickness_mm}
                for s in self.samples
            ],
        }


@dataclass(frozen=True)
class _TriangleData:
    index: int
    a: Vec3
    b: Vec3
    c: Vec3
    low: Vec3
    high: Vec3
    centroid: Vec3
    normal_out: Vec3


@dataclass
class _BVHNode:
    low: Vec3
    high: Vec3
    indices: tuple[int, ...] = ()
    left: "_BVHNode | None" = None
    right: "_BVHNode | None" = None


def _bbox_diag(vertices: Sequence[Vec3]) -> float:
    lows = [min(v[i] for v in vertices) for i in range(3)]
    highs = [max(v[i] for v in vertices) for i in range(3)]
    return _norm((highs[0] - lows[0], highs[1] - lows[1], highs[2] - lows[2]))


def _prepare_triangles(mesh: SurfaceMesh) -> tuple[list[_TriangleData], list[Triangle], float]:
    diagonal = _bbox_diag(mesh.vertices)
    if diagonal <= 0 or not math.isfinite(diagonal):
        raise ValueError("Mesh has a zero/non-finite bounding-box diagonal.")
    area_floor = diagonal * diagonal * 1e-14
    data: list[_TriangleData] = []
    for index, ids in enumerate(mesh.triangles):
        a, b, c = (mesh.vertices[item] for item in ids)
        raw_normal = _cross(_sub(b, a), _sub(c, a))
        magnitude = _norm(raw_normal)
        if magnitude <= area_floor:
            raise ValueError(f"Mesh contains a degenerate triangle at index {index}.")
        low = tuple(min(a[i], b[i], c[i]) for i in range(3))
        high = tuple(max(a[i], b[i], c[i]) for i in range(3))
        centroid = _mul(_add(_add(a, b), c), 1.0 / 3.0)
        data.append(_TriangleData(
            index, a, b, c, low, high, centroid, _mul(raw_normal, 1.0 / magnitude)
        ))
    return data, list(mesh.triangles), diagonal


def _check_closed_oriented_mesh(triangles: Sequence[Triangle]) -> tuple[bool, int, str | None]:
    counts: dict[tuple[int, int], int] = {}
    orientation: dict[tuple[int, int], int] = {}
    for tri in triangles:
        for start, end in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            key = (min(start, end), max(start, end))
            counts[key] = counts.get(key, 0) + 1
            orientation[key] = orientation.get(key, 0) + (1 if start < end else -1)
    open_edges = sum(count != 2 for count in counts.values())
    inconsistent = sum(count == 2 and orientation[key] != 0 for key, count in counts.items())
    if open_edges:
        return False, len(counts), f"Mesh is open or non-manifold: {open_edges} edge(s) do not have exactly two incident triangles."
    if inconsistent:
        return False, len(counts), f"Mesh has inconsistent triangle winding at {inconsistent} edge(s)."
    return True, len(counts), None


def _signed_volume(vertices: Sequence[Vec3], triangles: Sequence[Triangle]) -> float:
    total = 0.0
    for ia, ib, ic in triangles:
        total += _dot(vertices[ia], _cross(vertices[ib], vertices[ic])) / 6.0
    return total


def _build_bvh(triangles: Sequence[_TriangleData], indices: Sequence[int], leaf_size: int = 10) -> _BVHNode:
    low = tuple(min(triangles[i].low[axis] for i in indices) for axis in range(3))
    high = tuple(max(triangles[i].high[axis] for i in indices) for axis in range(3))
    if len(indices) <= leaf_size:
        return _BVHNode(low, high, tuple(indices))
    spans = tuple(high[i] - low[i] for i in range(3))
    axis = max(range(3), key=lambda i: spans[i])
    ordered = sorted(indices, key=lambda i: triangles[i].centroid[axis])
    middle = len(ordered) // 2
    if middle == 0 or middle == len(ordered):
        return _BVHNode(low, high, tuple(indices))
    return _BVHNode(
        low, high, (),
        _build_bvh(triangles, ordered[:middle], leaf_size),
        _build_bvh(triangles, ordered[middle:], leaf_size),
    )


def _ray_box(
    origin: Vec3, direction: Vec3, low: Vec3, high: Vec3, max_t: float
) -> bool:
    t_min, t_max = 0.0, max_t
    for axis in range(3):
        d = direction[axis]
        o = origin[axis]
        if abs(d) <= 1e-15:
            if o < low[axis] or o > high[axis]:
                return False
            continue
        inv = 1.0 / d
        t1 = (low[axis] - o) * inv
        t2 = (high[axis] - o) * inv
        if t1 > t2:
            t1, t2 = t2, t1
        t_min = max(t_min, t1)
        t_max = min(t_max, t2)
        if t_max < t_min:
            return False
    return t_max >= 0.0


def _ray_triangle(
    origin: Vec3,
    direction: Vec3,
    triangle: _TriangleData,
    *,
    t_min: float,
    t_max: float,
) -> float | None:
    edge1 = _sub(triangle.b, triangle.a)
    edge2 = _sub(triangle.c, triangle.a)
    pvec = _cross(direction, edge2)
    det = _dot(edge1, pvec)
    eps = 1e-12 * max(_norm(edge1) * _norm(edge2), 1e-30)
    if abs(det) <= eps:
        return None
    inv_det = 1.0 / det
    tvec = _sub(origin, triangle.a)
    u = _dot(tvec, pvec) * inv_det
    if u < -1e-10 or u > 1.0 + 1e-10:
        return None
    qvec = _cross(tvec, edge1)
    v = _dot(direction, qvec) * inv_det
    if v < -1e-10 or u + v > 1.0 + 1e-10:
        return None
    t = _dot(edge2, qvec) * inv_det
    if t < t_min or t > t_max:
        return None
    return t


def _nearest_ray_hit(
    node: _BVHNode,
    triangles: Sequence[_TriangleData],
    origin: Vec3,
    direction: Vec3,
    *,
    t_min: float,
    best: float,
) -> float | None:
    if not _ray_box(origin, direction, node.low, node.high, best):
        return None
    hit = best
    found = False
    if node.indices:
        for index in node.indices:
            distance = _ray_triangle(
                origin, direction, triangles[index], t_min=t_min, t_max=hit
            )
            if distance is not None and distance < hit:
                hit = distance
                found = True
        return hit if found else None
    for child in (node.left, node.right):
        if child is None:
            continue
        child_hit = _nearest_ray_hit(
            child, triangles, origin, direction, t_min=t_min, best=hit
        )
        if child_hit is not None and child_hit < hit:
            hit = child_hit
            found = True
    return hit if found else None


class MeshThicknessAnalyzer:
    """Estimate local thickness by inward-normal first-hit rays on a closed mesh."""

    def __init__(self, options: ThicknessOptions | None = None):
        self.options = options or ThicknessOptions()

    @staticmethod
    def _sample_indices(count: int, maximum: int) -> list[int]:
        if count <= maximum:
            return list(range(count))
        if maximum == 1:
            return [count // 2]
        return sorted({
            int(round(i * (count - 1) / (maximum - 1)))
            for i in range(maximum)
        })

    def analyze(self, mesh: SurfaceMesh) -> ThicknessReport:
        triangles, raw_triangles, diagonal = _prepare_triangles(mesh)
        is_closed, edge_count, topology_issue = _check_closed_oriented_mesh(raw_triangles)
        if not is_closed:
            return ThicknessReport(
                status=ValidationStatus.INCONCLUSIVE,
                minimum_sampled_mm=None, percentile_10_mm=None, median_sampled_mm=None,
                maximum_sampled_mm=None, sample_count=0, ray_hit_count=0, no_hit_count=0,
                candidate_triangle_count=len(triangles), mesh_edge_count=edge_count,
                sample_coverage=0.0, minimum_required_mm=self.options.minimum_wall_mm,
                critical_sample_count=0,
                warnings=(topology_issue or "Mesh topology is not closed.",),
            )

        signed_volume = _signed_volume(mesh.vertices, raw_triangles)
        volume_floor = diagonal ** 3 * 1e-12
        if abs(signed_volume) <= volume_floor:
            return ThicknessReport(
                status=ValidationStatus.INCONCLUSIVE,
                minimum_sampled_mm=None, percentile_10_mm=None, median_sampled_mm=None,
                maximum_sampled_mm=None, sample_count=0, ray_hit_count=0, no_hit_count=0,
                candidate_triangle_count=len(triangles), mesh_edge_count=edge_count,
                sample_coverage=0.0, minimum_required_mm=self.options.minimum_wall_mm,
                critical_sample_count=0,
                warnings=("Mesh signed volume is near zero; inward orientation is ambiguous.",),
            )

        if signed_volume < 0:
            raw_triangles = [(a, c, b) for a, b, c in raw_triangles]
            triangles, _, _ = _prepare_triangles(SurfaceMesh(mesh.vertices, raw_triangles))

        bvh = _build_bvh(triangles, list(range(len(triangles))))
        sample_indices = self._sample_indices(len(triangles), self.options.max_samples)
        offset = self.options.ray_start_offset_mm
        if offset is None:
            offset = max(self.options.mesh_deflection_mm * 0.25, diagonal * 1e-10)
        t_min = max(offset * 0.25, diagonal * 1e-12)
        sampled: list[ThicknessSample] = []
        no_hit = 0
        warnings: list[str] = [
            "Triangle-centroid sampling can miss a localized thin region between sample rays.",
            "The mesh is an approximation controlled by mesh_deflection_mm.",
            "The result is diagnostic and is not a certified global wall-thickness bound.",
        ]

        for index in sample_indices:
            tri = triangles[index]
            # CadQuery/OpenCascade tessellation preserves the oriented shell
            # winding for a valid solid: its outward normal points out of material.
            inward = _mul(tri.normal_out, -1.0)
            origin = _add(tri.centroid, _mul(inward, offset))
            hit_distance = _nearest_ray_hit(
                bvh, triangles, origin, inward, t_min=t_min, best=diagonal * 4.0
            )
            if hit_distance is None:
                no_hit += 1
                continue
            thickness = hit_distance + offset
            if not math.isfinite(thickness) or thickness <= 0:
                no_hit += 1
                continue
            sampled.append(ThicknessSample(
                triangle_index=tri.index,
                point_mm=tri.centroid,
                inward_direction=inward,
                thickness_mm=thickness,
            ))

        values = sorted(sample.thickness_mm for sample in sampled)
        minimum = values[0] if values else None
        maximum = values[-1] if values else None
        median = values[len(values) // 2] if values else None
        p10 = values[max(0, math.ceil(len(values) * 0.10) - 1)] if values else None
        critical = 0
        if self.options.minimum_wall_mm is not None:
            critical = sum(
                value < self.options.minimum_wall_mm - self.options.comparison_tolerance_mm
                for value in values
            )

        # A finite set of rays is never promoted to "passed". It can detect
        # violations, but it cannot prove the absence of an unsampled thin spot.
        status = ValidationStatus.FAILED if critical else ValidationStatus.INCONCLUSIVE
        if not values:
            warnings.append("No valid opposing-surface ray hit was obtained.")
        if no_hit:
            warnings.append(f"{no_hit} sampled ray(s) did not find an opposing surface.")
        if len(sample_indices) < len(triangles):
            warnings.append("Only a deterministic subset of mesh triangles was sampled.")

        return ThicknessReport(
            status=status,
            minimum_sampled_mm=minimum,
            percentile_10_mm=p10,
            median_sampled_mm=median,
            maximum_sampled_mm=maximum,
            sample_count=len(sample_indices),
            ray_hit_count=len(sampled),
            no_hit_count=no_hit,
            candidate_triangle_count=len(triangles),
            mesh_edge_count=edge_count,
            sample_coverage=(len(sample_indices) / len(triangles)) if triangles else 0.0,
            minimum_required_mm=self.options.minimum_wall_mm,
            critical_sample_count=critical,
            samples=tuple(sampled),
            warnings=tuple(warnings),
        )


def analyze_cadquery_shape(
    shape: Any,
    *,
    options: ThicknessOptions | None = None,
) -> ThicknessReport:
    """Tessellate and inspect one valid CadQuery solid.

    CadQuery is imported lazily: importing CADio's validation package does not
    force the optional geometry kernel to be present.
    """
    try:
        is_valid = bool(shape.isValid())
        solids = shape.Solids()
    except Exception as exc:
        raise TypeError(f"Expected a CadQuery Shape-like object: {exc}") from exc
    if not is_valid:
        raise ValueError("3D thickness requires a valid B-Rep.")
    if len(solids) != 1:
        raise ValueError(
            f"3D thickness adapter currently requires exactly one solid; found {len(solids)}."
        )
    settings = options or ThicknessOptions()
    vertices, triangles = shape.tessellate(
        settings.mesh_deflection_mm,
        settings.angular_tolerance_rad,
    )
    points = [(float(v.x), float(v.y), float(v.z)) for v in vertices]
    mesh = SurfaceMesh(points, triangles)
    return MeshThicknessAnalyzer(settings).analyze(mesh)
