from __future__ import annotations

import math
from typing import Iterable, Sequence


Point2D = tuple[float, float]
_MAX_SECTION_VERTICES = 2000


def _prepare_ring(points: Sequence[Point2D], ring_index: int) -> list[Point2D]:
    try:
        raw = list(points)
    except TypeError as exc:
        raise ValueError(f"Ring {ring_index} is not an iterable of points.") from exc
    coords: list[Point2D] = []
    for point_index, point in enumerate(raw):
        try:
            if len(point) != 2:
                raise ValueError
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError, IndexError, OverflowError) as exc:
            raise ValueError(f"Ring {ring_index}, point {point_index} must contain two numeric coordinates.") from exc
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"Ring {ring_index}, point {point_index} has non-finite coordinates.")
        candidate = (x, y)
        if not coords or candidate != coords[-1]:
            coords.append(candidate)
    if len(coords) >= 2 and coords[0] == coords[-1]:
        coords.pop()
    if len(coords) < 3 or len(set(coords)) < 3:
        raise ValueError(f"Ring {ring_index} requires at least three distinct points.")
    if len(coords) > _MAX_SECTION_VERTICES:
        raise ValueError(f"Ring {ring_index} exceeds the {_MAX_SECTION_VERTICES}-vertex safety limit.")
    return coords


def _cross(a: Point2D, b: Point2D, c: Point2D) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: Point2D, b: Point2D, p: Point2D, area_eps: float,
                eps_x: float, eps_y: float) -> bool:
    return (
        abs(_cross(a, b, p)) <= area_eps
        and min(a[0], b[0]) - eps_x <= p[0] <= max(a[0], b[0]) + eps_x
        and min(a[1], b[1]) - eps_y <= p[1] <= max(a[1], b[1]) + eps_y
    )


def _segments_intersect(a: Point2D, b: Point2D, c: Point2D, d: Point2D,
                        area_eps: float, eps_x: float, eps_y: float) -> bool:
    o1, o2 = _cross(a, b, c), _cross(a, b, d)
    o3, o4 = _cross(c, d, a), _cross(c, d, b)
    if ((o1 > area_eps and o2 < -area_eps) or (o1 < -area_eps and o2 > area_eps)) and (
        (o3 > area_eps and o4 < -area_eps) or (o3 < -area_eps and o4 > area_eps)
    ):
        return True
    return (
        _on_segment(a, b, c, area_eps, eps_x, eps_y)
        or _on_segment(a, b, d, area_eps, eps_x, eps_y)
        or _on_segment(c, d, a, area_eps, eps_x, eps_y)
        or _on_segment(c, d, b, area_eps, eps_x, eps_y)
    )


def _validate_simple_ring(points: Sequence[Point2D], ring_index: int,
                          area_eps: float, eps_x: float, eps_y: float) -> None:
    n = len(points)
    # Adjacent edges are allowed to meet at their shared vertex, but they may
    # not reverse along the same ray and overlap for a finite length.
    for i in range(n):
        previous = points[(i - 1) % n]
        current = points[i]
        following = points[(i + 1) % n]
        if abs(_cross(previous, current, following)) <= area_eps:
            ax, ay = previous[0] - current[0], previous[1] - current[1]
            bx, by = following[0] - current[0], following[1] - current[1]
            dot = ax * bx + ay * by
            if dot > max(eps_x * eps_x, eps_y * eps_y):
                raise ValueError(f"Ring {ring_index} has overlapping adjacent edges.")

    for i in range(n):
        a, b = points[i], points[(i + 1) % n]
        for j in range(i + 1, n):
            # Adjacent edges, including the first/last pair, share an allowed vertex.
            if j == i or j == (i + 1) % n or (j + 1) % n == i:
                continue
            c, d = points[j], points[(j + 1) % n]
            if _segments_intersect(a, b, c, d, area_eps, eps_x, eps_y):
                raise ValueError(f"Ring {ring_index} self-intersects or touches itself.")


def _ring_integrals(points: Sequence[Point2D], origin: Point2D = (0.0, 0.0)) -> tuple[float, float, float, float, float, float]:
    """Signed area and raw area moments for one closed polygon ring."""
    pts = [(float(p[0]) - origin[0], float(p[1]) - origin[1]) for p in points]
    area2 = sx = sy = sxx = syy = sxy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        area2 += cross
        sx += (x0 + x1) * cross
        sy += (y0 + y1) * cross
        syy += (y0*y0 + y0*y1 + y1*y1) * cross
        sxx += (x0*x0 + x0*x1 + x1*x1) * cross
        sxy += (2*x0*y0 + x0*y1 + x1*y0 + 2*x1*y1) * cross
    return (
        area2 / 2.0,
        sx / 6.0,
        sy / 6.0,
        syy / 12.0,
        sxx / 12.0,
        sxy / 24.0,
    )


def _point_in_ring(point: Point2D, ring: Sequence[Point2D], area_eps: float,
                   eps_x: float, eps_y: float, ring_index: int) -> bool:
    x, y = point
    inside = False
    for i in range(len(ring)):
        a, b = ring[i], ring[(i + 1) % len(ring)]
        if _on_segment(a, b, point, area_eps, eps_x, eps_y):
            raise ValueError(f"Ring {ring_index} touches another ring; section nesting is ambiguous.")
        if (a[1] > y) != (b[1] > y):
            x_intersection = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if x_intersection > x:
                inside = not inside
    return inside


def _validate_ring_relationships(rings: Sequence[Sequence[Point2D]],
                                 tolerances: Sequence[tuple[float, float, float]]) -> None:
    for i, first in enumerate(rings):
        for j in range(i + 1, len(rings)):
            second = rings[j]
            scale_x = max(tolerances[i][1] / 1e-12, tolerances[j][1] / 1e-12)
            scale_y = max(tolerances[i][2] / 1e-12, tolerances[j][2] / 1e-12)
            area_eps = max(scale_x * scale_y * 1e-12, 1e-300)
            eps_x = max(scale_x * 1e-12, 1e-300)
            eps_y = max(scale_y * 1e-12, 1e-300)
            for a_index in range(len(first)):
                a, b = first[a_index], first[(a_index + 1) % len(first)]
                for c_index in range(len(second)):
                    c, d = second[c_index], second[(c_index + 1) % len(second)]
                    if _segments_intersect(a, b, c, d, area_eps, eps_x, eps_y):
                        raise ValueError(f"Rings {i} and {j} intersect or touch; section boundaries must be disjoint or nested.")


def loops_section_properties(loops: Iterable[Sequence[Point2D]]) -> dict[str, float]:
    """Centroidal section properties for disjoint/nested polygon loops.

    Ring orientation encodes material parity: outer material boundaries and
    islands are counter-clockwise; holes are clockwise. Nested islands are
    supported. Self-intersections, touching/crossing loops and ambiguous loop
    orientation are rejected instead of silently reporting misleading values.
    """
    try:
        raw_loops = list(loops)
    except TypeError as exc:
        raise ValueError("Loops must be an iterable of polygon rings.") from exc
    if not raw_loops:
        raise ValueError("At least one polygon loop is required.")
    rings = [_prepare_ring(loop, i) for i, loop in enumerate(raw_loops)]
    total_vertices = sum(len(ring) for ring in rings)
    if total_vertices > _MAX_SECTION_VERTICES:
        raise ValueError(f"Section exceeds the {_MAX_SECTION_VERTICES}-vertex safety limit.")

    all_points = [point for ring in rings for point in ring]
    origin = all_points[0]
    tolerances: list[tuple[float, float, float]] = []
    for ring in rings:
        xs = [point[0] for point in ring]
        ys = [point[1] for point in ring]
        scale_x = max(xs) - min(xs)
        scale_y = max(ys) - min(ys)
        if not (math.isfinite(scale_x) and math.isfinite(scale_y)) or scale_x <= 0 or scale_y <= 0:
            raise ValueError("A section ring has zero or non-finite geometric extent.")
        # Per-ring tolerances keep tiny holes valid even inside a large part.
        tolerances.append((max(scale_x * scale_y * 1e-12, 1e-300),
                           max(scale_x * 1e-12, 1e-300),
                           max(scale_y * 1e-12, 1e-300)))

    signed_areas: list[float] = []
    for i, ring in enumerate(rings):
        area_eps, eps_x, eps_y = tolerances[i]
        _validate_simple_ring(ring, i, area_eps, eps_x, eps_y)
        area = _ring_integrals(ring, origin)[0]
        if not math.isfinite(area) or abs(area) <= area_eps:
            raise ValueError(f"Ring {i} has zero or numerically degenerate area.")
        signed_areas.append(area)

    _validate_ring_relationships(rings, tolerances)

    # Count containing rings for each boundary. No boundaries may cross or
    # touch, so one vertex is sufficient to determine strict containment.
    depths: list[int] = []
    for i, ring in enumerate(rings):
        point = ring[0]
        depth = sum(
            1 for j, other in enumerate(rings)
            if i != j and _point_in_ring(point, other, *tolerances[j], j)
        )
        depths.append(depth)
        expected_positive = depth % 2 == 0
        if (signed_areas[i] > 0) != expected_positive:
            expected = "counter-clockwise" if expected_positive else "clockwise"
            raise ValueError(f"Ring {i} has incorrect orientation for nesting depth {depth}; expected {expected}.")

    values = [_ring_integrals(ring, origin) for ring in rings]
    area = sum(v[0] for v in values)
    total_area_eps = max(sum(abs(value) for value in signed_areas) * 1e-12, 1e-300)
    if not math.isfinite(area) or area <= total_area_eps:
        raise ValueError("Net section area must be positive; check loop orientation and nesting.")

    first_x = sum(v[1] for v in values)
    first_y = sum(v[2] for v in values)
    cx_local = first_x / area
    cy_local = first_y / area
    ix_origin = sum(v[3] for v in values)
    iy_origin = sum(v[4] for v in values)
    ixy_origin = sum(v[5] for v in values)

    ix = ix_origin - area * cy_local * cy_local
    iy = iy_origin - area * cx_local * cx_local
    ixy = ixy_origin - area * cx_local * cy_local
    determinant = ix * iy - ixy * ixy
    determinant_scale = max(abs(ix * iy), abs(ixy * ixy), 1e-300)
    if (not all(math.isfinite(value) for value in (ix, iy, ixy, determinant))
            or ix <= 0 or iy <= 0 or determinant < -1e-10 * determinant_scale):
        raise ValueError("Calculated section inertia tensor is not physically positive semidefinite.")

    mean = 0.5 * (ix + iy)
    radius = math.sqrt(max(0.0, (0.5 * (ix - iy))**2 + ixy**2))
    i1, i2 = mean + radius, mean - radius
    result = {
        "area": area,
        "centroid_x": origin[0] + cx_local,
        "centroid_y": origin[1] + cy_local,
        "Ix": ix,
        "Iy": iy,
        "Ixy": ixy,
        "I1": i1,
        "I2": i2,
    }
    if not all(math.isfinite(value) for value in result.values()):
        raise ValueError("Section properties overflowed or became non-finite.")
    return result


def polygon_section_properties(points: Sequence[Point2D]) -> dict[str, float]:
    """Exact centroidal properties for one simple, counter-clockwise polygon."""
    return loops_section_properties([points])
