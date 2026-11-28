from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import cadquery as cq
import numpy as np
from cadquery import exporters

try:
    from .compatibility import validate_source
except ImportError:  # Executed as a standalone worker script by the web server.
    from compatibility import validate_source

# Make the project root importable when this file runs as a standalone worker.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cadio.native_runtime import execute_in_namespace

TOPOLOGY_ITEM_LIMIT = 600


def _as_finite(value: float, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Метрика {label} не является конечным числом.")
    return number


def _round(value: Any, label: str, digits: int = 6) -> float | None:
    try:
        number = float(value)
        if math.isfinite(number):
            return round(number, digits)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _point(value: Any) -> list[float] | None:
    try:
        coords = value.toTuple()
        if len(coords) >= 3:
            result = [_round(coords[i], f"point[{i}]") for i in range(3)]
            return result if all(v is not None for v in result) else None
    except Exception:
        return None
    return None


def _radius(shape: Any) -> float | None:
    try:
        value = getattr(shape, "radius", None)
        value = value() if callable(value) else value
        return _round(value, "radius") if value is not None else None
    except Exception:
        return None


def _bbox(shape: Any) -> dict[str, float] | None:
    try:
        box = shape.BoundingBox()
        return {
            "x": round(_as_finite(box.xlen, "bbox.x"), 6),
            "y": round(_as_finite(box.ylen, "bbox.y"), 6),
            "z": round(_as_finite(box.zlen, "bbox.z"), 6),
        }
    except Exception:
        return None


def _gp_point(value: Any) -> list[float] | None:
    try:
        result = [_round(value.X(), "point.x"), _round(value.Y(), "point.y"), _round(value.Z(), "point.z")]
        return result if all(v is not None for v in result) else None
    except Exception:
        return None


def _axis_data(value: Any) -> dict[str, Any] | None:
    try:
        direction = value.Direction()
        location = value.Location()
        return {"origin_mm": _gp_point(location), "direction": _gp_point(direction)}
    except Exception:
        return None


def _surface_parameters(face: Any) -> dict[str, Any]:
    try:
        surface = face._geomAdaptor()
    except Exception:
        return {}
    for method, kind in (("Cylinder", "cylinder"), ("Sphere", "sphere"),
                         ("Cone", "cone"), ("Torus", "torus"), ("Pln", "plane")):
        getter = getattr(surface, method, None)
        if not callable(getter):
            continue
        try:
            primitive = getter()
            result: dict[str, Any] = {"analytic_type": kind}
            if kind in {"cylinder", "sphere"}:
                result["radius_mm"] = _round(primitive.Radius(), "surface.radius")
            elif kind == "cone":
                result["reference_radius_mm"] = _round(primitive.RefRadius(), "cone.radius")
                result["semi_angle_rad"] = _round(primitive.SemiAngle(), "cone.semi_angle")
            elif kind == "torus":
                result["major_radius_mm"] = _round(primitive.MajorRadius(), "torus.major_radius")
                result["minor_radius_mm"] = _round(primitive.MinorRadius(), "torus.minor_radius")
            if hasattr(primitive, "Axis"):
                result["axis"] = _axis_data(primitive.Axis())
            elif hasattr(primitive, "Position"):
                result["axis"] = _axis_data(primitive.Position())
            elif hasattr(primitive, "Location"):
                result["origin_mm"] = _gp_point(primitive.Location())
            return result
        except Exception:
            continue
    return {"analytic_type": "non_analytic_or_spline"}


def _curve_parameters(edge: Any) -> dict[str, Any]:
    try:
        curve = edge._geomAdaptor()
    except Exception:
        return {}
    kind = str(edge.geomType()).upper()
    method = {"CIRCLE": "Circle", "ELLIPSE": "Ellipse", "LINE": "Line"}.get(kind)
    if not method:
        return {"analytic_type": kind.lower()}
    try:
        primitive = getattr(curve, method)()
        result: dict[str, Any] = {"analytic_type": kind.lower()}
        if kind == "CIRCLE":
            result["radius_mm"] = _round(primitive.Radius(), "edge.radius")
        elif kind == "ELLIPSE":
            result["major_radius_mm"] = _round(primitive.MajorRadius(), "edge.major_radius")
            result["minor_radius_mm"] = _round(primitive.MinorRadius(), "edge.minor_radius")
        if hasattr(primitive, "Axis"):
            result["axis"] = _axis_data(primitive.Axis())
        if hasattr(primitive, "Location"):
            result["origin_mm"] = _gp_point(primitive.Location())
        return result
    except Exception:
        return {"analytic_type": kind.lower()}


def _face_record(face: Any, index: int) -> dict[str, Any]:
    center = None
    normal = None
    try:
        center = _point(face.Center())
    except Exception:
        pass
    try:
        normal = _point(face.normalAt())
    except Exception:
        pass
    return {
        "index": index,
        "surface_type": str(face.geomType()),
        "area_mm2": _round(face.Area(), "face.area"),
        "center_mm": center,
        "normal_at_center": normal,
        "radius_mm": _radius(face),
        "surface_parameters": _surface_parameters(face),
        "bounds_mm": _bbox(face),
    }


def _edge_record(edge: Any, index: int) -> dict[str, Any]:
    start = end = center = None
    try:
        start = _point(edge.startPoint())
    except Exception:
        pass
    try:
        end = _point(edge.endPoint())
    except Exception:
        pass
    try:
        center = _point(edge.Center())
    except Exception:
        pass
    return {
        "index": index,
        "curve_type": str(edge.geomType()),
        "length_mm": _round(edge.Length(), "edge.length"),
        "radius_mm": _radius(edge),
        "curve_parameters": _curve_parameters(edge),
        "center_mm": center,
        "start_mm": start,
        "end_mm": end,
        "bounds_mm": _bbox(edge),
    }


def _vertex_record(vertex: Any, index: int) -> dict[str, Any]:
    point = None
    try:
        point = _point(vertex.Center())
    except Exception:
        pass
    return {"index": index, "point_mm": point}


def inspect_mass_properties(shape: cq.Shape) -> dict[str, Any] | None:
    """Geometric volume-inertia tensor (unit density) about the centroid."""
    try:
        center = cq.Shape.centerOfMass(shape).toTuple()
        matrix = np.asarray(cq.Shape.matrixOfInertia(shape), dtype=float)
        if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
            return None
        matrix = (matrix + matrix.T) / 2.0
        values, vectors = np.linalg.eigh(matrix)
        return {
            "source": "OpenCascade GProp_GProps",
            "reference": "center_of_mass",
            "density": "unit density; physical mass inertia requires multiplying by material density",
            "units": "mm^5",
            "center_of_mass_mm": [_round(v, "center_of_mass") for v in center],
            "tensor_mm5": [[_round(matrix[i, j], "inertia_tensor") for j in range(3)] for i in range(3)],
            "principal_moments_mm5": [_round(v, "principal_moment") for v in values],
            "principal_axes": [[_round(vectors[row, col], "principal_axis") for row in range(3)] for col in range(3)],
        }
    except Exception:
        return None


def inspect_topology(shape: cq.Shape) -> dict[str, Any]:
    """Return bounded, numeric descriptors for actual OpenCascade B-Rep subshapes."""
    faces = shape.Faces()
    edges = shape.Edges()
    vertices = shape.Vertices()
    return {
        "source": "OpenCascade B-Rep subshapes",
        "faces_total": len(faces),
        "edges_total": len(edges),
        "vertices_total": len(vertices),
        "items_per_type_limit": TOPOLOGY_ITEM_LIMIT,
        "truncated": any(len(items) > TOPOLOGY_ITEM_LIMIT for items in (faces, edges, vertices)),
        "faces": [_face_record(item, i + 1) for i, item in enumerate(faces[:TOPOLOGY_ITEM_LIMIT])],
        "edges": [_edge_record(item, i + 1) for i, item in enumerate(edges[:TOPOLOGY_ITEM_LIMIT])],
        "vertices": [_vertex_record(item, i + 1) for i, item in enumerate(vertices[:TOPOLOGY_ITEM_LIMIT])],
    }



def write_face_pick_mesh(shape: cq.Shape, output_path: Path, *, tolerance: float = 0.12,
                         angular_tolerance: float = 0.12, triangle_limit: int = 250_000) -> dict[str, Any]:
    """Export each OpenCascade face as an individually pickable triangle mesh.

    Face indices use the same one-based ordering as inspect_topology(). The
    sidecar is a visualization/picking aid; exact metrics still come from B-Rep.
    """
    bb = shape.BoundingBox()
    center = [
        (float(bb.xmin) + float(bb.xmax)) / 2.0,
        (float(bb.ymin) + float(bb.ymax)) / 2.0,
        (float(bb.zmin) + float(bb.zmax)) / 2.0,
    ]
    records: list[dict[str, Any]] = []
    total_triangles = 0
    truncated = False
    for index, face in enumerate(shape.Faces(), start=1):
        if total_triangles >= triangle_limit:
            truncated = True
            break
        try:
            vertices, triangles = face.tessellate(tolerance, angular_tolerance)
            remaining = triangle_limit - total_triangles
            if len(triangles) > remaining:
                triangles = triangles[:remaining]
                truncated = True
            if not vertices or not triangles:
                continue
            points = []
            for vertex in vertices:
                xyz = vertex.toTuple()
                points.extend([float(xyz[0]), float(xyz[1]), float(xyz[2])])
            indices = [int(value) for tri in triangles for value in tri]
            records.append({
                "face_index": index,
                "vertices": points,
                "triangles": indices,
            })
            total_triangles += len(triangles)
        except Exception as exc:
            records.append({"face_index": index, "error": f"{type(exc).__name__}: {exc}"[:240]})
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "cadio-face-pick-mesh-v1",
        "source": "OpenCascade Face.tessellate",
        "center_mm": center,
        "tolerance_mm": tolerance,
        "angular_tolerance": angular_tolerance,
        "face_count_total": len(shape.Faces()),
        "face_count_exported": sum(1 for row in records if "vertices" in row),
        "triangle_count": total_triangles,
        "truncated": truncated,
        "faces": records,
    }
    output_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return {"face_mesh_faces": payload["face_count_exported"],
            "face_mesh_triangles": total_triangles, "face_mesh_truncated": truncated}

def main() -> int:
    if len(sys.argv) not in (3, 4):
        print("Usage: mesh_worker.py input_model.py output.stl [output.faces.json]", file=sys.stderr)
        return 2

    code_path = Path(sys.argv[1]).resolve()
    stl_path = Path(sys.argv[2]).resolve()
    face_mesh_path = Path(sys.argv[3]).resolve() if len(sys.argv) == 4 else None
    if code_path.suffix.lower() != ".py" or stl_path.suffix.lower() != ".stl":
        raise ValueError("Worker принимает только входной .py и выходной .stl.")
    source = code_path.read_text(encoding="utf-8-sig")
    validate_source(source)

    runtime_result = execute_in_namespace(
        source,
        filename=str(code_path),
        extra_namespace={"math": math, "np": np},
    )

    runtime_report = runtime_result["report"]

    # Keep worker stdout reserved for its final JSON payload.
    if runtime_report.get("stdout"):
        print(runtime_report["stdout"], file=sys.stderr, end="")
    if runtime_report.get("stderr"):
        print(runtime_report["stderr"], file=sys.stderr, end="")

    if not runtime_report.get("execution_ok"):
        raise RuntimeError(
            "Ошибка выполнения CadQuery-модели:\\n"
            + str(runtime_report.get("execution_error"))
        )

    obj = runtime_result.get("shape")

    if obj is None:
        raise ValueError(
            "Native Runtime не обнаружил итоговую геометрию. "
            "Используйте result, part, model, solid, assembly "
            "или show_object()."
        )

    if not isinstance(obj, cq.Shape):
        raise TypeError(
            "Native Runtime вернул объект, не являющийся cq.Shape."
        )
    if not obj.isValid():
        raise ValueError("CadQuery построил невалидную геометрию.")

    solids = obj.Solids()
    if not solids:
        raise ValueError("В модели не найдено ни одного твердого тела.")
    volume = _as_finite(obj.Volume(), "volume_mm3")
    surface_area = _as_finite(obj.Area(), "surface_area_mm2")
    if volume <= 0 or surface_area <= 0:
        raise ValueError("Объём и площадь поверхности должны быть положительными.")

    bb = obj.BoundingBox()
    bounds = {
        "x": _as_finite(bb.xlen, "bounds.x"),
        "y": _as_finite(bb.ylen, "bounds.y"),
        "z": _as_finite(bb.zlen, "bounds.z"),
    }
    if min(bounds.values()) <= 0 or max(bounds.values()) > 1_000_000:
        raise ValueError(f"Подозрительные или вырожденные габариты модели: {bounds}.")

    stl_path.parent.mkdir(parents=True, exist_ok=True)
    exporters.export(obj, str(stl_path), exportType="STL", tolerance=0.12, angularTolerance=0.12)
    if not stl_path.exists() or stl_path.stat().st_size < 84:
        raise RuntimeError("CadQuery не создал корректный STL-файл.")

    face_mesh_meta = {}
    if face_mesh_path is not None:
        # Failure to triangulate one face is recorded in the sidecar; the B-Rep
        # preview and exact topology report remain available.
        face_mesh_meta = write_face_pick_mesh(obj, face_mesh_path)

    payload = {
        "valid": bool(obj.isValid()),
        "solids": len(solids),
        "faces": len(obj.Faces()),
        "edges": len(obj.Edges()),
        "vertices": len(obj.Vertices()),
        "volume_mm3": round(volume, 4),
        "surface_area_mm2": round(surface_area, 4),
        "bounds_mm": {axis: round(size, 4) for axis, size in bounds.items()},
        "stl_bytes": stl_path.stat().st_size,
        "stl_tolerance_mm": 0.12,
        "stl_angular_tolerance": 0.12,
        "topology": inspect_topology(obj),
        "mass_properties": inspect_mass_properties(obj),
        **face_mesh_meta,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
