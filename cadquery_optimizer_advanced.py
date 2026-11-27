# -*- coding: utf-8 -*-
"""Advanced CadQuery hole optimizer.

The optimizer searches for hole sizes and positions that maximize the selected
second moment of area while preserving minimum ligaments and (optionally) the
cross-sectional area of every supported cut profile.

SECURITY: model source is executed with Python ``exec``. Run this tool only on
CadQuery scripts that you trust. It is a geometry optimizer, not a sandbox.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import platform
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cadquery as cq
import numpy as np

from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

try:
    from scipy.optimize import minimize
except ImportError:  # SciPy is optional; a bounded Adam fallback is provided.
    minimize = None


@dataclass
class HoleCandidate:
    kind: str
    primitive: ast.Call
    center: ast.Call
    initial_b: float
    S0: float
    hole_id: int
    initial_cx: float
    initial_cy: float
    initial_a: float
    initial_d: float


def _abs_pos(source: str, node: ast.AST) -> tuple[int, int]:
    """
    Converts AST UTF-8 byte offsets into Python string offsets.
    This also works when the source contains Cyrillic comments.
    """
    lines = source.splitlines(keepends=True)

    def char_offset(line_number, byte_offset):
        line = lines[line_number - 1]
        return len(line.encode("utf-8")[:byte_offset].decode("utf-8"))

    start = sum(len(x) for x in lines[:node.lineno - 1])
    start += char_offset(node.lineno, node.col_offset)

    end = sum(len(x) for x in lines[:node.end_lineno - 1])
    end += char_offset(node.end_lineno, node.end_col_offset)

    return start, end


def _method_name(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _get_num(node: ast.AST) -> float:
    """Read a literal numeric AST node and reject bool/complex/non-finite values."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = float(node.value)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _get_num(node.operand)
        if isinstance(node.op, ast.USub):
            value = -value
    else:
        raise ValueError(
            "Параметры отверстия должны быть числовыми константами "
            "(переменные и выражения не поддерживаются)."
        )

    if not math.isfinite(value):
        raise ValueError("Параметры отверстия должны быть конечными числами.")
    return value

def _parents_map(tree):
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _find_center(primitive: ast.Call) -> Optional[ast.Call]:
    """
    Finds .center(x, y) in the same CadQuery method chain.
    """
    if not isinstance(primitive.func, ast.Attribute):
        return None

    current = primitive.func.value

    while isinstance(current, ast.Call):
        if _method_name(current) == "center":
            if len(current.args) < 2:
                return None
            return current

        if isinstance(current.func, ast.Attribute):
            current = current.func.value
        else:
            break

    return None


def _is_inside_cut(node, parents) -> bool:
    """
    Checks that the profile belongs to a cutting operation.
    """
    current = node
    while current in parents:
        current = parents[current]
        if _method_name(current) in ("cut", "cutThruAll", "cutBlind"):
            return True
    return False


def _calc_area(kind: str, args: Sequence[ast.AST]) -> float:
    """Calculate the exact nominal area of a supported 2D profile."""
    vals = [_get_num(a) for a in args]

    if kind == "circle":
        if len(vals) != 1 or vals[0] <= 0:
            raise ValueError("circle(radius): радиус должен быть > 0.")
        area = math.pi * vals[0] ** 2

    elif kind == "rect":
        if len(vals) != 2 or min(vals) <= 0:
            raise ValueError("rect(width, height): размеры должны быть > 0.")
        area = vals[0] * vals[1]

    elif kind == "slot2D":
        if len(vals) != 2:
            raise ValueError("slot2D(length, diameter): нужны два параметра.")
        length, diameter = vals
        if diameter <= 0 or length < diameter:
            raise ValueError("slot2D требует length >= diameter > 0.")
        area = (length - diameter) * diameter + math.pi * diameter ** 2 / 4.0

    elif kind == "ellipse":
        if len(vals) != 2 or min(vals) <= 0:
            raise ValueError("ellipse(rx, ry): полуоси должны быть > 0.")
        area = math.pi * vals[0] * vals[1]

    elif kind == "polygon":
        if len(vals) != 2:
            raise ValueError("polygon(n, diameter): нужны два параметра.")
        n_float, diameter = vals
        if not n_float.is_integer() or n_float < 3 or diameter <= 0:
            raise ValueError("polygon: n должно быть целым >= 3, diameter > 0.")
        n = int(n_float)
        # CadQuery polygon() uses the circumscribed-circle diameter.
        area = (n / 2.0) * (diameter / 2.0) ** 2 * math.sin(2.0 * math.pi / n)

    else:
        raise ValueError(f"Неподдерживаемый профиль: {kind}.")

    if not math.isfinite(area) or area <= 0:
        raise ValueError(f"Площадь профиля {kind} должна быть положительной.")
    return float(area)

def analyze_code(source: str) -> List[HoleCandidate]:
    """Find simple, explicitly centered profiles nested inside cut operations.

    Supported forms are intentionally strict: circle, rect, slot2D, ellipse and
    polygon with literal positional arguments, chained from .center(x, y).
    Profiles with extra arguments/keywords are rejected rather than guessed.
    """
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Исходный код пуст.")

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(
            f"Синтаксическая ошибка Python: строка {exc.lineno}, "
            f"столбец {exc.offset}: {exc.msg}"
        ) from exc

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    if any(_method_name(node) in ("text", "textOnPath") for node in calls):
        raise ValueError("Модели с CadQuery text()/textOnPath() не поддерживаются.")

    parents = _parents_map(tree)
    supported = {"circle", "rect", "slot2D", "ellipse", "polygon"}
    primitives = sorted(
        (node for node in calls if _method_name(node) in supported),
        key=lambda node: (node.lineno, node.col_offset),
    )

    candidates: List[HoleCandidate] = []
    used_centers = set()

    for primitive in primitives:
        if not _is_inside_cut(primitive, parents):
            continue

        kind = _method_name(primitive)
        expected_args = 1 if kind == "circle" else (2 if kind in supported else 0)
        if len(primitive.args) != expected_args or primitive.keywords:
            raise ValueError(
                f"Профиль {kind} должен содержать ровно {expected_args} "
                "позиционных числовых аргумента(ов) без keywords."
            )

        center = _find_center(primitive)
        if center is None:
            raise ValueError(
                f"Для отверстия {kind} необходим явный .center(x, y) "
                "в той же цепочке CadQuery."
            )
        if len(center.args) != 2 or center.keywords:
            raise ValueError("Поддерживается только .center(x, y) с двумя числами.")

        if id(center) in used_centers:
            raise ValueError(
                "Один .center() используется несколькими профилями. "
                "Разделите их на отдельные цепочки."
            )
        used_centers.add(id(center))

        values = [_get_num(arg) for arg in primitive.args]
        area = _calc_area(kind, primitive.args)
        cx = _get_num(center.args[0])
        cy = _get_num(center.args[1])

        if kind == "circle":
            initial_b, initial_a, initial_d = 2.0 * values[0], values[0], values[0]
        elif kind == "rect":
            initial_b, initial_a, initial_d = values[0], values[0], values[1]
        elif kind == "slot2D":
            initial_b, initial_a, initial_d = values[1], values[0], values[1]
        elif kind == "ellipse":
            initial_b, initial_a, initial_d = 2.0 * values[0], values[0], values[1]
        else:  # polygon
            initial_b, initial_a, initial_d = values[1], values[1], values[1]

        candidates.append(
            HoleCandidate(
                kind=kind,
                primitive=primitive,
                center=center,
                initial_b=float(initial_b),
                S0=float(area),
                hole_id=len(candidates),
                initial_cx=float(cx),
                initial_cy=float(cy),
                initial_a=float(initial_a),
                initial_d=float(initial_d),
            )
        )

    if not candidates:
        raise ValueError(
            "Не найдены поддерживаемые профили отверстий внутри cut(), "
            "cutThruAll() или cutBlind()."
        )
    return candidates

def parameterize_code(source: str, candidates: List[HoleCandidate], preserve_area: bool = True) -> str:
    edits = []

    for c in candidates:
        p = c.primitive
        i = c.hole_id

        b = f"b_{i}"
        sx = f"shift_x_{i}"
        sy = f"shift_y_{i}"

        if c.kind == "circle":
            a, z = _abs_pos(source, p.args[0])
            if preserve_area:
                replacement = str(c.initial_a)
            else:
                replacement = f"({b} / 2.0)"
            edits.append((a, z, replacement))

        elif c.kind == "rect":
            a1, z1 = _abs_pos(source, p.args[0])
            a2, z2 = _abs_pos(source, p.args[1])
            edits.append((a1, z1, b))
            if preserve_area:
                replacement = f"({c.S0} / {b})"
            else:
                replacement = b
            edits.append((a2, z2, replacement))

        elif c.kind == "slot2D":
            a1, z1 = _abs_pos(source, p.args[0])
            a2, z2 = _abs_pos(source, p.args[1])
            if preserve_area:
                replacement = f"({c.S0} / {b} + {b} * (1.0 - math.pi / 4.0))"
            else:
                replacement = str(c.initial_a)
            edits.append((a1, z1, replacement))
            edits.append((a2, z2, b))

        elif c.kind == "ellipse":
            a1, z1 = _abs_pos(source, p.args[0])
            a2, z2 = _abs_pos(source, p.args[1])
            edits.append((a1, z1, f"({b} / 2.0)"))
            if preserve_area:
                replacement = f"({c.S0} / (math.pi * ({b} / 2.0)))"
            else:
                replacement = f"({b} / 2.0)"
            edits.append((a2, z2, replacement))

        elif c.kind == "polygon":
            a, z = _abs_pos(source, p.args[1])
            if preserve_area:
                replacement = str(c.initial_a)
            else:
                replacement = b
            edits.append((a, z, replacement))

        cx, zx = _abs_pos(source, c.center.args[0])
        cy, zy = _abs_pos(source, c.center.args[1])
        edits.append((cx, zx, sx))
        edits.append((cy, zy, sy))

    result = source
    for start, end, replacement in sorted(edits, key=lambda x: x[0], reverse=True):
        result = result[:start] + replacement + result[end:]

    return result


def execute_model(code: str, params: dict) -> cq.Shape:
    namespace = {
        "cq": cq,
        "np": np,
        "math": math,
    }
    namespace.update(params)

    exec(
        compile(code, "<cadquery-user-model>", "exec"),
        namespace,
        namespace,
    )

    obj = None

    for name in ("result", "part", "model"):
        if name in namespace and namespace[name] is not None:
            obj = namespace[name]
            break

    if obj is None:
        raise ValueError(
            "Не найдена переменная result, part или model."
        )

    if isinstance(obj, cq.Workplane):
        values = obj.vals()

        if len(values) != 1:
            raise ValueError(
                f"Workplane содержит {len(values)} объектов. "
                "Поддерживается один объект."
            )

        obj = values[0]

    if not isinstance(obj, cq.Shape):
        raise ValueError(
            "Результат не является CadQuery Shape."
        )

    if not obj.isValid():
        raise ValueError("Получена невалидная геометрия.")

    solids = obj.Solids()

    if len(solids) != 1:
        raise ValueError(
            f"Ожидался один Solid, получено: {len(solids)}."
        )

    return solids[0]


def _section_face(
    shape: cq.Shape,
    section_axis: str = "Z",
    tolerance: float = 1e-7,
) -> cq.Face:
    """Build one section face and verify that every inner loop is a true hole.

    The current optimizer intentionally supports a single connected outer
    profile in the selected mid-plane. Multiple disjoint outer profiles and
    nested islands are rejected instead of being misclassified as holes.
    """
    if section_axis not in ("X", "Y", "Z"):
        raise ValueError("section_axis должен быть X, Y или Z.")
    if not math.isfinite(float(tolerance)) or tolerance <= 0:
        raise ValueError("tolerance должен быть конечным числом > 0.")
    if shape is None or not shape.isValid():
        raise ValueError("Нельзя построить сечение невалидной или пустой модели.")

    bb = shape.BoundingBox()
    origin = (
        (bb.xmin + bb.xmax) / 2.0,
        (bb.ymin + bb.ymax) / 2.0,
        (bb.zmin + bb.zmax) / 2.0,
    )
    normals = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}
    plane = cq.Plane(origin=origin, normal=normals[section_axis])
    section = cq.Workplane(plane).add(shape).section()
    wires = section.wires().vals()

    if not wires:
        raise ValueError(
            "Сечение не содержит замкнутых контуров. Проверьте плоскость сечения."
        )

    wire_data = []
    for index, wire in enumerate(wires):
        if not wire.isValid():
            raise ValueError(f"Контур сечения {index} невалиден.")
        try:
            face = cq.Face.makeFromWires(wire)
        except Exception as exc:
            raise ValueError(f"Не удалось построить контур {index}: {exc}") from exc
        area = abs(float(face.Area()))
        if not face.isValid() or not math.isfinite(area) or area <= tolerance ** 2:
            raise ValueError(f"Контур сечения {index} имеет некорректную площадь.")
        wire_data.append((wire, face, area, index))

    wire_data.sort(key=lambda item: item[2], reverse=True)
    outer_wire, outer_face, _, outer_index = wire_data[0]

    # Classify one real vertex of each remaining contour against the outer face.
    # A vertex lying inside the outline proves the loop is enclosed; OUT/ON
    # means a disjoint or touching outer boundary, which this model cannot treat
    # as an ordinary hole.
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_State
    from OCP.gp import gp_Pnt

    inner_wires = []
    for wire, _, _, index in wire_data[1:]:
        vertices = wire.Vertices()
        if not vertices:
            raise ValueError(f"У контура {index} отсутствуют вершины.")
        point = vertices[0].Center()
        classifier = BRepClass_FaceClassifier(
            outer_face.wrapped,
            gp_Pnt(float(point.x), float(point.y), float(point.z)),
            float(tolerance),
        )
        if classifier.State() != TopAbs_State.TopAbs_IN:
            raise ValueError(
                "В сечении найдено несколько внешних/касающихся контуров. "
                "Поддерживается одна внешняя граница с отверстиями внутри."
            )
        inner_wires.append(wire)

    # Reject nested inner loops (material islands) explicitly. The current
    # single-face representation models one outer wire minus disjoint holes.
    inner_faces = [cq.Face.makeFromWires(wire) for wire in inner_wires]
    for i, face_i in enumerate(inner_faces):
        for j, wire_j in enumerate(inner_wires):
            if i == j:
                continue
            vertices_j = wire_j.Vertices()
            if not vertices_j:
                raise ValueError(f"У внутреннего контура {j} отсутствуют вершины.")
            point_j = vertices_j[0].Center()
            nested_classifier = BRepClass_FaceClassifier(
                face_i.wrapped,
                gp_Pnt(float(point_j.x), float(point_j.y), float(point_j.z)),
                float(tolerance),
            )
            if nested_classifier.State() == TopAbs_State.TopAbs_IN:
                raise ValueError(
                    "Обнаружены вложенные внутренние контуры (островки материала); "
                    "такая топология пока не поддерживается."
                )

    try:
        result = cq.Face.makeFromWires(outer_wire, inner_wires)
    except Exception as exc:
        raise ValueError(f"Не удалось построить сечение с отверстиями: {exc}") from exc

    if not result.isValid():
        raise ValueError("Построенная грань поперечного сечения невалидна.")
    area = float(result.Area())
    if not math.isfinite(area) or area <= tolerance ** 2:
        raise ValueError("Площадь итогового сечения некорректна.")
    return result

def _wire_distance(wire_a, wire_b):
    """
    Минимальное евклидово расстояние между двумя контурами.
    Используется геометрия OpenCascade, а не приближение окружностями.
    """
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    if wire_a is None or wire_b is None:
        raise ValueError("Нельзя вычислить расстояние: отсутствует контур.")

    distance = BRepExtrema_DistShapeShape(
        wire_a.wrapped,
        wire_b.wrapped
    )

    distance.Perform()

    if not distance.IsDone():
        raise RuntimeError(
            "OpenCascade не смог вычислить расстояние между контурами."
        )

    value = float(distance.Value())

    if not math.isfinite(value) or value < 0:
        raise RuntimeError(
            f"Некорректное расстояние между контурами: {value}"
        )

    return value


def section_clearances(
        shape,
        section_axis="Z",
        expected_holes=None
):
    """
    Проверяет минимальные расстояния:
    1. От каждого отверстия до внешней границы детали.
    2. Между всеми парами отверстий.

    Возвращает:
        {
            "hole_count": int,
            "wall_distances": [...],
            "hole_distances": [...],
            "min_wall_distance": float,
            "min_hole_distance": float
        }

    Расстояния вычисляются по реальным кривым контура.
    """

    face = _section_face(shape, section_axis)

    outer_wire = face.outerWire()
    inner_wires = list(face.innerWires())

    if outer_wire is None:
        raise ValueError("Не удалось определить внешний контур сечения.")

    if expected_holes is not None:
        if len(inner_wires) != expected_holes:
            raise ValueError(
                "Количество отверстий в сечении не совпадает "
                f"с ожидаемым: найдено {len(inner_wires)}, "
                f"ожидалось {expected_holes}."
            )

    wall_distances = []

    for i, hole_wire in enumerate(inner_wires):
        distance = _wire_distance(
            outer_wire,
            hole_wire
        )

        wall_distances.append(distance)

    hole_distances = []

    for i in range(len(inner_wires)):
        for j in range(i + 1, len(inner_wires)):
            distance = _wire_distance(
                inner_wires[i],
                inner_wires[j]
            )

            hole_distances.append({
                "hole_a": i,
                "hole_b": j,
                "distance": distance
            })

    min_wall = (
        min(wall_distances)
        if wall_distances
        else float("inf")
    )

    min_hole = (
        min(item["distance"] for item in hole_distances)
        if hole_distances
        else float("inf")
    )

    return {
        "hole_count": len(inner_wires),
        "wall_distances": wall_distances,
        "hole_distances": hole_distances,
        "min_wall_distance": min_wall,
        "min_hole_distance": min_hole
    }


def geometry_constraint_violation(
    shape: cq.Shape,
    min_wall: float = 2.0,
    expected_holes: Optional[int] = None,
    section_axis: str = "Z",
    tolerance: float = 1e-6,
):
    """Return squared clearance violation and detailed geometry diagnostics."""
    details: Dict[str, Any] = {
        "valid": False,
        "violation": float("inf"),
        "hole_count": None,
        "min_wall_distance": None,
        "min_hole_distance": None,
        "wall_violations": [],
        "hole_violations": [],
        "error": None,
    }

    def invalid(message: str):
        details["error"] = str(message)
        details["violation"] = float("inf")
        return float("inf"), details

    try:
        min_wall = float(min_wall)
        tolerance = float(tolerance)
    except (TypeError, ValueError, OverflowError):
        return invalid("min_wall и tolerance должны быть числами.")

    if not math.isfinite(min_wall) or min_wall <= 0:
        return invalid("min_wall должен быть конечным числом > 0.")
    if not math.isfinite(tolerance) or tolerance <= 0:
        return invalid("tolerance должен быть конечным числом > 0.")
    if section_axis not in ("X", "Y", "Z"):
        return invalid("section_axis должен быть X, Y или Z.")
    if expected_holes is not None:
        if isinstance(expected_holes, bool) or not isinstance(expected_holes, int) or expected_holes < 0:
            return invalid("expected_holes должен быть целым числом >= 0.")

    try:
        if shape is None or not isinstance(shape, cq.Shape):
            return invalid("Передан пустой объект или объект не cq.Shape.")
        if not shape.isValid():
            return invalid("B-Rep геометрия невалидна.")
        solids = shape.Solids()
        if len(solids) != 1:
            return invalid(f"Ожидался один Solid, найдено {len(solids)}.")
        volume = float(shape.Volume())
        if not math.isfinite(volume) or volume <= 0:
            return invalid("Объём модели должен быть конечным и положительным.")
    except Exception as exc:
        return invalid(f"Ошибка проверки CadQuery Shape: {exc}")

    try:
        clearances = section_clearances(
            shape=shape,
            section_axis=section_axis,
            expected_holes=expected_holes,
        )
        hole_count = int(clearances["hole_count"])
        wall_distances = [float(value) for value in clearances["wall_distances"]]
        hole_distances = list(clearances["hole_distances"])
    except Exception as exc:
        return invalid(f"Не удалось вычислить расстояния сечения: {exc}")

    details["hole_count"] = hole_count
    if expected_holes is not None and hole_count != expected_holes:
        return invalid(f"Ожидалось отверстий: {expected_holes}, найдено: {hole_count}.")
    if len(wall_distances) != hole_count:
        return invalid("Число расстояний до стенки не совпадает с числом отверстий.")

    expected_pairs = hole_count * (hole_count - 1) // 2
    if len(hole_distances) != expected_pairs:
        return invalid("Не все пары отверстий проверены.")

    violation = 0.0
    for i, distance in enumerate(wall_distances):
        if not math.isfinite(distance) or distance < 0:
            return invalid(f"Некорректное расстояние до внешней стенки отверстия {i}.")
        deficit = max(0.0, min_wall - distance)
        violation += deficit ** 2
        if deficit > tolerance:
            details["wall_violations"].append({
                "hole": i,
                "actual": distance,
                "required": min_wall,
                "deficit": deficit,
            })

    seen_pairs = set()
    for pair in hole_distances:
        try:
            i = int(pair["hole_a"])
            j = int(pair["hole_b"])
            distance = float(pair["distance"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return invalid("Некорректная запись расстояния между отверстиями.")

        if i < 0 or j < 0 or i >= hole_count or j >= hole_count or i == j:
            return invalid(f"Некорректная пара отверстий: {i}, {j}.")
        key = (min(i, j), max(i, j))
        if key in seen_pairs:
            return invalid(f"Повторно проверена пара отверстий: {key}.")
        seen_pairs.add(key)
        if not math.isfinite(distance) or distance < 0:
            return invalid(f"Некорректное расстояние между отверстиями {i} и {j}.")

        deficit = max(0.0, min_wall - distance)
        violation += deficit ** 2
        if deficit > tolerance:
            details["hole_violations"].append({
                "hole_a": i,
                "hole_b": j,
                "actual": distance,
                "required": min_wall,
                "deficit": deficit,
            })

    if len(seen_pairs) != expected_pairs:
        return invalid("Набор пар отверстий неполный или содержит повторения.")

    details["min_wall_distance"] = min(wall_distances) if wall_distances else None
    details["min_hole_distance"] = (
        min(float(pair["distance"]) for pair in hole_distances)
        if hole_distances else None
    )

    if violation <= tolerance ** 2:
        violation = 0.0
    details["violation"] = float(violation)
    details["valid"] = (
        violation == 0.0
        and not details["wall_violations"]
        and not details["hole_violations"]
    )
    return float(violation), details

def section_inertia(
        shape: cq.Shape,
        section_axis: str = "Z",
        bending_axis: str = "X",
) -> float:
    if section_axis not in ("X", "Y", "Z"):
        raise ValueError("Некорректная ось сечения.")

    if bending_axis not in ("X", "Y", "Z"):
        raise ValueError("Некорректная ось изгиба.")

    if section_axis == bending_axis:
        raise ValueError(
            "Ось изгиба должна лежать в плоскости сечения."
        )

    face = _section_face(
        shape,
        section_axis,
    )

    props = GProp_GProps()

    BRepGProp.SurfaceProperties_s(
        face.wrapped,
        props,
    )

    area = float(props.Mass())

    if not math.isfinite(area) or area <= 1e-12:
        raise ValueError(
            "Площадь поперечного сечения некорректна."
        )

    center = props.CentreOfMass()

    center_coords = np.array([
        float(center.X()),
        float(center.Y()),
        float(center.Z()),
    ])

    if not np.all(np.isfinite(center_coords)):
        raise ValueError(
            "Центр тяжести сечения некорректен."
        )

    matrix = props.MatrixOfInertia()

    axis_index = {
        "X": 1,
        "Y": 2,
        "Z": 3,
    }

    axis = axis_index[bending_axis]

    # MatrixOfInertia возвращает центральный момент
    # инерции относительно центра тяжести.
    #
    # Повторно применять теорему Штейнера нельзя.

    ix = float(
        matrix.Value(axis, axis)
    )

    if not math.isfinite(ix):
        raise ValueError(
            "Момент инерции не является конечным числом."
        )

    if ix < -1e-7:
        raise ValueError(
            f"Получен отрицательный момент инерции: {ix}"
        )

    return max(0.0, ix)


def hole_dimensions(c: HoleCandidate, b: float, preserve_area: bool):
    if c.kind == "circle":
        hx = hy = b / 2
    elif c.kind == "rect":
        height = c.S0 / b if preserve_area else b
        hx = b / 2
        hy = height / 2
    elif c.kind == "slot2D":
        diameter = b
        length = c.S0 / diameter + diameter * (1 - math.pi / 4) if preserve_area else c.initial_a
        hx = length / 2
        hy = diameter / 2
    elif c.kind == "ellipse":
        rx = b / 2
        ry = c.S0 / (math.pi * rx) if preserve_area else b / 2
        hx = rx
        hy = ry
    elif c.kind == "polygon":
        hx = hy = b / 2
    else:
        raise ValueError("Неизвестный тип отверстия.")

    return hx, hy, math.sqrt(hx * hx + hy * hy)


def _max_b_for_hole(
    c: HoleCandidate,
    width_x: float,
    height_y: float,
    min_wall: float,
    b_min: float,
    preserve_area: bool,
) -> Tuple[float, float]:
    """Compute a conservative size interval using the part bounding box."""
    wx = float(width_x) - 2.0 * float(min_wall)
    hy = float(height_y) - 2.0 * float(min_wall)
    if wx <= 0 or hy <= 0:
        raise ValueError("Деталь слишком мала для заданной толщины стенки.")

    if preserve_area and c.kind in ("circle", "polygon"):
        if c.initial_b > min(wx, hy) + 1e-9:
            raise ValueError(
                f"Отверстие {c.hole_id} не помещается при сохранении площади."
            )
        return float(c.initial_b), float(c.initial_b)

    if preserve_area and c.kind == "rect":
        low = max(b_min, c.S0 / hy)
        high = wx

    elif preserve_area and c.kind == "ellipse":
        # rx = b/2, ry = S/(pi*rx) = 2S/(pi*b), and 2*ry <= hy.
        low = max(b_min, 2.0 * c.S0 / (math.pi * hy))
        high = wx

    elif preserve_area and c.kind == "slot2D":
        # L = S/d + d*(1-pi/4), with d=b. Enforce both L<=wx and L>=d.
        k = 1.0 - math.pi / 4.0
        discriminant = wx * wx - 4.0 * k * c.S0
        if discriminant < -1e-10:
            raise ValueError(f"Для slot2D {c.hole_id} нет допустимой ширины.")
        discriminant = max(0.0, discriminant)
        sqrt_d = math.sqrt(discriminant)
        root1 = (wx - sqrt_d) / (2.0 * k)
        root2 = (wx + sqrt_d) / (2.0 * k)
        low = max(b_min, root1)
        max_d_for_capsule = math.sqrt(4.0 * c.S0 / math.pi)
        high = min(hy, root2, max_d_for_capsule)

    elif not preserve_area and c.kind == "slot2D":
        # Slot length stays fixed; its diameter cannot exceed its length.
        if c.initial_a > wx + 1e-9:
            raise ValueError(f"Длина slot2D {c.hole_id} не помещается по X.")
        low = b_min
        high = min(hy, c.initial_a)

    else:
        low = b_min
        high = min(wx, hy)

    if (
        not math.isfinite(low)
        or not math.isfinite(high)
        or low <= 0
        or high < low
    ):
        raise ValueError(
            f"Для отверстия {c.hole_id} нет допустимого диапазона размеров "
            f"(min={low:.6g}, max={high:.6g})."
        )
    return float(low), float(high)

def optimize_code(
    source: str,
    b_min_mm: float = 2.0,
    section_axis: str = "Z",
    bending_axis: str = "X",
    steps: int = 160,
    learning_rate: float = 0.02,
    fd_step: float = 1e-4,
    output_dir: str = "cadquery_agent_output",
    min_wall: float = 2.0,
    preserve_area: bool = True,
    optimizer: str = "L-BFGS-B",
    restarts: int = 0,
    random_seed: int = 42,
    patience: int = 30,
    save_stl: bool = False,
):
    """Optimize hole sizes/locations with bounded SciPy L-BFGS-B or Adam.

    The objective is the negative normalized centroidal second moment of area
    plus a dimensionless penalty for exact OpenCascade clearance violations.
    Every candidate is rebuilt as a real CadQuery solid and checked through B-Rep.
    """
    started_at = time.perf_counter()

    if section_axis != "Z":
        raise ValueError(
            "Оптимизация координат отверстий сейчас поддерживает section_axis='Z' "
            "(эскизы должны лежать в XY). Функции анализа сечения поддерживают X/Y/Z."
        )
    if bending_axis not in ("X", "Y"):
        raise ValueError("bending_axis должен быть X или Y для сечения XY.")
    if bending_axis == section_axis:
        raise ValueError("Ось изгиба должна лежать в плоскости сечения.")
    if isinstance(steps, bool) or not isinstance(steps, int) or steps < 1:
        raise ValueError("steps должен быть целым числом >= 1.")
    if isinstance(restarts, bool) or not isinstance(restarts, int) or restarts < 0:
        raise ValueError("restarts должен быть целым числом >= 0.")
    if isinstance(patience, bool) or not isinstance(patience, int) or patience < 1:
        raise ValueError("patience должен быть целым числом >= 1.")
    if not math.isfinite(float(learning_rate)) or learning_rate <= 0:
        raise ValueError("learning_rate должен быть конечным числом > 0.")
    if not math.isfinite(float(fd_step)) or fd_step <= 0:
        raise ValueError("fd_step должен быть конечным числом > 0.")
    if not math.isfinite(float(min_wall)) or min_wall <= 0:
        raise ValueError("min_wall должен быть конечным числом > 0.")
    if not math.isfinite(float(b_min_mm)) or b_min_mm <= 0:
        raise ValueError("b_min_mm должен быть конечным числом > 0.")
    if optimizer not in ("L-BFGS-B", "Adam", "auto"):
        raise ValueError("optimizer должен быть L-BFGS-B, Adam или auto.")

    actual_optimizer = optimizer
    if optimizer == "auto":
        actual_optimizer = "L-BFGS-B" if minimize is not None else "Adam"
    if actual_optimizer == "L-BFGS-B" and minimize is None:
        actual_optimizer = "Adam"

    candidates = analyze_code(source)
    parameterized = parameterize_code(source, candidates, preserve_area)

    initial_params: Dict[str, float] = {}
    for candidate in candidates:
        initial_params[f"b_{candidate.hole_id}"] = candidate.initial_b
        initial_params[f"shift_x_{candidate.hole_id}"] = candidate.initial_cx
        initial_params[f"shift_y_{candidate.hole_id}"] = candidate.initial_cy

    initial_shape = execute_model(parameterized, initial_params)
    initial_ix = section_inertia(initial_shape, section_axis, bending_axis)
    initial_volume = float(initial_shape.Volume())
    if not math.isfinite(initial_volume) or initial_volume <= 0:
        raise ValueError("Исходный объём модели некорректен.")

    bb = initial_shape.BoundingBox()
    xmin, xmax = float(bb.xmin), float(bb.xmax)
    ymin, ymax = float(bb.ymin), float(bb.ymax)
    width_x, height_y = xmax - xmin, ymax - ymin
    if min(width_x, height_y) <= 0:
        raise ValueError("Габариты модели в плоскости XY должны быть положительными.")

    bounds: Dict[int, Tuple[float, float]] = {}
    for candidate in candidates:
        bounds[candidate.hole_id] = _max_b_for_hole(
            candidate, width_x, height_y, min_wall, b_min_mm, preserve_area
        )

    # Normalized variables per hole: size b, center coordinate x, center coordinate y.
    n_params = 3 * len(candidates)
    lo = np.zeros(n_params, dtype=float)
    hi = np.ones(n_params, dtype=float)
    x0 = np.zeros(n_params, dtype=float)

    def position_bounds(candidate: HoleCandidate, b_value: float):
        hx, hy, _ = hole_dimensions(candidate, b_value, preserve_area)
        x_low = xmin + min_wall + hx
        x_high = xmax - min_wall - hx
        y_low = ymin + min_wall + hy
        y_high = ymax - min_wall - hy
        if x_high < x_low - 1e-9 or y_high < y_low - 1e-9:
            raise ValueError(f"Отверстие {candidate.hole_id} не помещается в детали.")
        return x_low, x_high, y_low, y_high

    for index, candidate in enumerate(candidates):
        b_lo, b_hi = bounds[candidate.hole_id]
        if abs(b_hi - b_lo) < 1e-12:
            x0[3 * index] = lo[3 * index] = hi[3 * index] = 0.0
            b_initial = b_lo
        else:
            x0[3 * index] = (candidate.initial_b - b_lo) / (b_hi - b_lo)
            b_initial = candidate.initial_b

        x_low, x_high, y_low, y_high = position_bounds(candidate, b_initial)
        if not (x_low - 1e-6 <= candidate.initial_cx <= x_high + 1e-6):
            raise ValueError(
                f"Исходное отверстие {candidate.hole_id} нарушает ограничение по X "
                "(минимальная толщина внешней стенки)."
            )
        if not (y_low - 1e-6 <= candidate.initial_cy <= y_high + 1e-6):
            raise ValueError(
                f"Исходное отверстие {candidate.hole_id} нарушает ограничение по Y "
                "(минимальная толщина внешней стенки)."
            )

        if abs(x_high - x_low) < 1e-12:
            x0[3 * index + 1] = lo[3 * index + 1] = hi[3 * index + 1] = 0.0
        else:
            x0[3 * index + 1] = (
                candidate.initial_cx - x_low
            ) / (x_high - x_low)

        if abs(y_high - y_low) < 1e-12:
            x0[3 * index + 2] = lo[3 * index + 2] = hi[3 * index + 2] = 0.0
        else:
            x0[3 * index + 2] = (
                candidate.initial_cy - y_low
            ) / (y_high - y_low)

    if np.any(x0 < -1e-6) or np.any(x0 > 1.0 + 1e-6):
        raise ValueError("Не удалось корректно преобразовать исходные параметры.")
    x0 = np.clip(x0, lo, hi)

    def decode(params_arr: np.ndarray):
        model_params: Dict[str, float] = {}
        geometry = []
        for index, candidate in enumerate(candidates):
            bn = float(params_arr[3 * index])
            ux = float(params_arr[3 * index + 1])
            uy = float(params_arr[3 * index + 2])
            b_lo, b_hi = bounds[candidate.hole_id]
            b_value = b_lo if abs(b_hi - b_lo) < 1e-12 else b_lo + bn * (b_hi - b_lo)
            hx, hy, radius = hole_dimensions(candidate, b_value, preserve_area)
            x_low = xmin + min_wall + hx
            x_high = xmax - min_wall - hx
            y_low = ymin + min_wall + hy
            y_high = ymax - min_wall - hy
            cx = x_low + ux * max(0.0, x_high - x_low)
            cy = y_low + uy * max(0.0, y_high - y_low)
            model_params[f"b_{candidate.hole_id}"] = float(b_value)
            model_params[f"shift_x_{candidate.hole_id}"] = float(cx)
            model_params[f"shift_y_{candidate.hole_id}"] = float(cy)
            geometry.append((float(cx), float(cy), float(hx), float(hy), float(radius)))
        return model_params, geometry

    ix_scale = max(abs(initial_ix), 1.0)
    geometry_scale_sq = max(width_x, height_y, 1.0) ** 2
    penalty_weight = 1.0e4
    invalid_loss = 1.0e9
    cache: Dict[Tuple[float, ...], Tuple[float, Optional[float], float, bool]] = {}
    history: List[Dict[str, Any]] = []
    best_x = x0.copy()
    best_ix = float(initial_ix)
    evaluations = 0
    last_feasible_eval = 0

    def evaluate(params_arr: np.ndarray):
        nonlocal best_x, best_ix, evaluations, last_feasible_eval
        clipped = np.clip(np.asarray(params_arr, dtype=float), lo, hi)
        key = tuple(np.round(clipped, 12).tolist())
        if key in cache:
            return cache[key]

        evaluations += 1
        try:
            model_params, _ = decode(clipped)
            shape = execute_model(parameterized, model_params)
            violation, details = geometry_constraint_violation(
                shape=shape,
                min_wall=min_wall,
                expected_holes=len(candidates),
                section_axis=section_axis,
                tolerance=1e-6,
            )
            if details.get("error") or not math.isfinite(violation):
                result = (invalid_loss, None, float("inf"), False)
            else:
                inertia = section_inertia(shape, section_axis, bending_axis)
                if not math.isfinite(inertia):
                    raise ValueError("Момент инерции не является конечным числом.")
                normalized_violation = violation / geometry_scale_sq
                loss = -inertia / ix_scale + penalty_weight * normalized_violation
                feasible = bool(details.get("valid"))
                result = (float(loss), float(inertia), float(violation), feasible)
                if feasible and inertia > best_ix + 1e-10:
                    best_ix = float(inertia)
                    best_x = clipped.copy()
                    last_feasible_eval = evaluations
        except Exception:
            result = (invalid_loss, None, float("inf"), False)

        cache[key] = result
        history.append({
            "evaluation": evaluations,
            "loss": float(result[0]),
            "Ix": result[1],
            "violation_mm2": result[2] if math.isfinite(result[2]) else None,
            "feasible": bool(result[3]),
            "best_Ix": float(best_ix),
        })
        # Keep the cache bounded for models with many parameters.
        if len(cache) > 5000:
            cache.pop(next(iter(cache)))
        return result

    initial_loss, initial_eval_ix, initial_violation, initial_feasible = evaluate(x0)
    if initial_eval_ix is None or not initial_feasible:
        raise ValueError(
            "Исходная модель не проходит точную геометрическую проверку. "
            "Проверьте число отверстий и толщину перемычек."
        )

    rng = np.random.default_rng(random_seed)
    optimizer_messages = []

    if actual_optimizer == "L-BFGS-B":
        starts = [x0.copy()]
        for _ in range(restarts):
            perturbation = rng.normal(0.0, 0.12, size=n_params)
            starts.append(np.clip(best_x + perturbation, lo, hi))

        scipy_bounds = list(zip(lo.tolist(), hi.tolist()))
        for start_index, start_vector in enumerate(starts):
            result = minimize(
                fun=lambda vector: evaluate(vector)[0],
                x0=start_vector,
                method="L-BFGS-B",
                bounds=scipy_bounds,
                options={
                    "maxiter": int(steps),
                    "eps": float(fd_step),
                    "ftol": 1e-10,
                    "maxls": 30,
                },
            )
            optimizer_messages.append({
                "start": start_index,
                "success": bool(result.success),
                "status": int(result.status),
                "message": str(result.message),
                "iterations": int(getattr(result, "nit", 0)),
                "function_evaluations": int(getattr(result, "nfev", 0)),
            })
    else:
        # Bounded Adam with central finite differences, clipping and early stop.
        x = x0.copy()
        m = np.zeros(n_params, dtype=float)
        v = np.zeros(n_params, dtype=float)
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        no_improvement = 0
        best_loss = evaluate(x)[0]
        for step in range(1, steps + 1):
            grad = np.zeros(n_params, dtype=float)
            for j in range(n_params):
                if hi[j] - lo[j] <= 1e-12:
                    continue
                left, right = x.copy(), x.copy()
                left[j] = max(lo[j], x[j] - fd_step)
                right[j] = min(hi[j], x[j] + fd_step)
                if right[j] <= left[j] + 1e-15:
                    continue
                grad[j] = (evaluate(right)[0] - evaluate(left)[0]) / (right[j] - left[j])

            grad_norm = float(np.linalg.norm(grad))
            if grad_norm > 10.0:
                grad *= 10.0 / grad_norm
            m = beta1 * m + (1.0 - beta1) * grad
            v = beta2 * v + (1.0 - beta2) * grad ** 2
            m_hat = m / (1.0 - beta1 ** step)
            v_hat = v / (1.0 - beta2 ** step)
            trial = np.clip(x - learning_rate * m_hat / (np.sqrt(v_hat) + eps), lo, hi)
            trial_loss = evaluate(trial)[0]

            # Simple backtracking prevents large destructive Adam steps.
            local_lr = learning_rate
            while trial_loss > evaluate(x)[0] and local_lr > learning_rate / 32.0:
                local_lr *= 0.5
                trial = np.clip(x - local_lr * m_hat / (np.sqrt(v_hat) + eps), lo, hi)
                trial_loss = evaluate(trial)[0]
            if trial_loss <= evaluate(x)[0]:
                x = trial
            if trial_loss < best_loss - 1e-9:
                best_loss = trial_loss
                no_improvement = 0
            else:
                no_improvement += 1
            if no_improvement >= patience:
                break
        optimizer_messages.append({
            "success": True,
            "message": "Adam завершён" if no_improvement < patience else "Остановка по patience",
            "iterations": int(step),
        })

    final_params, final_geometry = decode(best_x)
    optimized_shape = execute_model(parameterized, final_params)
    final_violation, final_details = geometry_constraint_violation(
        shape=optimized_shape,
        min_wall=min_wall,
        expected_holes=len(candidates),
        section_axis=section_axis,
        tolerance=1e-6,
    )
    if final_details.get("error"):
        raise ValueError(f"Финальная геометрическая проверка не удалась: {final_details['error']}")
    if not final_details.get("valid") or final_violation > 1e-12:
        raise ValueError("Лучшее найденное решение нарушает ограничения по зазорам.")

    optimized_ix = section_inertia(optimized_shape, section_axis, bending_axis)
    if optimized_ix + 1e-8 < initial_ix:
        raise RuntimeError("Оптимизация ухудшила исходный момент инерции.")

    optimized_volume = float(optimized_shape.Volume())
    volume_change = abs(optimized_volume - initial_volume) / max(abs(initial_volume), 1e-12)
    if preserve_area and volume_change > 1e-5:
        raise ValueError(
            "Объём изменился при preserve_area=True. Убедитесь, что все отверстия "
            "сквозные, имеют одинаковую глубину и не пересекаются с другими элементами."
        )

    output_path = Path(output_dir).expanduser().resolve()
    output_path.mkdir(parents=True, exist_ok=True)

    try:
        cq.exporters.export(initial_shape, str(output_path / "before.step"))
        cq.exporters.export(optimized_shape, str(output_path / "optimized.step"))
        if save_stl:
            cq.exporters.export(optimized_shape, str(output_path / "optimized.stl"))
    except Exception as exc:
        raise RuntimeError(f"Не удалось экспортировать геометрию: {exc}") from exc

    assignments = [
        "# Generated by cadquery_optimizer_advanced.py",
        "# SECURITY: this file contains the original executable model source.",
        "import math",
        "",
    ]
    for name, value in sorted(final_params.items()):
        assignments.append(f"{name} = {value!r}")
    assignments.append("")
    executable_code = "\n".join(assignments) + parameterized
    (output_path / "optimized_model.py").write_text(executable_code, encoding="utf-8")

    relative_change = 100.0 * (optimized_ix - initial_ix) / max(abs(initial_ix), 1e-12)
    report = {
        "status": "success",
        "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "created_at_unix": time.time(),
        "runtime_seconds": float(time.perf_counter() - started_at),
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "cadquery": getattr(cq, "__version__", "unknown"),
            "numpy": np.__version__,
        },
        "n_holes": len(candidates),
        "holes": [
            {
                "id": candidate.hole_id,
                "kind": candidate.kind,
                "area_initial_mm2": float(candidate.S0),
                "b_initial_mm": float(candidate.initial_b),
                "b_final_mm": float(final_params[f"b_{candidate.hole_id}"]),
                "center_initial_mm": [float(candidate.initial_cx), float(candidate.initial_cy)],
                "center_final_mm": [
                    float(final_params[f"shift_x_{candidate.hole_id}"]),
                    float(final_params[f"shift_y_{candidate.hole_id}"]),
                ],
            }
            for candidate in candidates
        ],
        "objective": {
            "metric": "centroidal_second_moment_of_area",
            "value_initial_mm4": float(initial_ix),
            "value_optimized_mm4": float(optimized_ix),
            "relative_change_percent": float(relative_change),
            "section_axis": section_axis,
            "bending_axis": bending_axis,
        },
        "volume": {
            "initial_mm3": float(initial_volume),
            "optimized_mm3": float(optimized_volume),
            "relative_change": float(volume_change),
            "preserve_area": bool(preserve_area),
        },
        "constraints": {
            "min_wall_mm": float(min_wall),
            "b_min_mm": float(b_min_mm),
            "final_violation_mm2": float(final_violation),
            "final_min_wall_distance_mm": final_details.get("min_wall_distance"),
            "final_min_hole_distance_mm": final_details.get("min_hole_distance"),
            "wall_violations": final_details.get("wall_violations", []),
            "hole_violations": final_details.get("hole_violations", []),
        },
        "optimizer": {
            "requested": optimizer,
            "used": actual_optimizer,
            "steps_per_start": int(steps),
            "learning_rate": float(learning_rate),
            "finite_difference_step": float(fd_step),
            "restarts": int(restarts),
            "random_seed": int(random_seed),
            "function_evaluations": int(evaluations),
            "runs": optimizer_messages,
            "cache_size": int(len(cache)),
        },
        "history_count": len(history),
        "history": history[-25:],
        "outputs": {
            "before_step": str(output_path / "before.step"),
            "optimized_step": str(output_path / "optimized.step"),
            "optimized_model": str(output_path / "optimized_model.py"),
            "report": str(output_path / "report.json"),
            "optimized_stl": str(output_path / "optimized.stl") if save_stl else None,
        },
    }

    report_path = output_path / "report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    return report, executable_code

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Продвинутый оптимизатор отверстий CadQuery",
        epilog=(
            "ВНИМАНИЕ: входной Python-код исполняется через exec. "
            "Используйте только доверенные CAD-файлы."
        ),
    )
    parser.add_argument("--input", required=True, help="Путь к Python-файлу CadQuery")
    parser.add_argument("--output", default="cadquery_agent_output", help="Каталог результатов")
    parser.add_argument("--steps", type=int, default=160, help="Максимум итераций оптимизатора")
    parser.add_argument("--lr", type=float, default=0.02, help="Learning rate для Adam")
    parser.add_argument("--fd-step", type=float, default=1e-4, help="Шаг конечных разностей")
    parser.add_argument("--min-wall", type=float, default=2.0, help="Минимальная перемычка, мм")
    parser.add_argument("--b-min", type=float, default=2.0, help="Минимальный размер профиля, мм")
    parser.add_argument("--bending-axis", choices=["X", "Y"], default="X")
    parser.add_argument("--optimizer", choices=["L-BFGS-B", "Adam", "auto"], default="L-BFGS-B")
    parser.add_argument("--restarts", type=int, default=0, help="Дополнительные случайные старты L-BFGS-B")
    parser.add_argument("--seed", type=int, default=42, help="Seed для воспроизводимых перезапусков")
    parser.add_argument("--patience", type=int, default=30, help="Ранняя остановка Adam")
    parser.add_argument("--save-stl", action="store_true", help="Дополнительно сохранить optimized.stl")
    parser.add_argument(
        "--preserve-area",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Сохранять площадь каждого профиля (по умолчанию включено)",
    )
    args = parser.parse_args()

    try:
        input_path = Path(args.input).expanduser()
        source = input_path.read_text(encoding="utf-8-sig")
        report, _ = optimize_code(
            source=source,
            steps=args.steps,
            learning_rate=args.lr,
            fd_step=args.fd_step,
            output_dir=args.output,
            min_wall=args.min_wall,
            b_min_mm=args.b_min,
            bending_axis=args.bending_axis,
            preserve_area=args.preserve_area,
            optimizer=args.optimizer,
            restarts=args.restarts,
            random_seed=args.seed,
            patience=args.patience,
            save_stl=args.save_stl,
        )
    except Exception as exc:
        parser.exit(2, f"\nОШИБКА: {exc}\n")

    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
