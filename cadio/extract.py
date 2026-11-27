from __future__ import annotations

import ast
import math
from dataclasses import dataclass, asdict
from typing import Any

from webapp.compatibility import validate_source


@dataclass
class RectVoid:
    index: int
    width_mm: float
    height_mm: float
    area_mm2: float
    center_x_mm: float
    center_y_mm: float
    plane: str
    extrusion_mm: float
    width_span: tuple[int, int]
    height_span: tuple[int, int]
    line: int
    variable_chain: list[str]

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("width_span", None)
        data.pop("height_span", None)
        return data


@dataclass
class RectangularBeamModel:
    width_mm: float
    height_mm: float
    length_mm: float
    voids: list[RectVoid]
    source: str

    def public(self) -> dict[str, Any]:
        return {
            "family": "rectangular_beam_rectangular_through_voids",
            "outer_width_mm": self.width_mm,
            "outer_height_mm": self.height_mm,
            "length_mm": self.length_mm,
            "void_count": len(self.voids),
            "voids": [v.public() for v in self.voids],
            "supported_for_cadio_optimization": True,
        }


def _method(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _num(node: ast.AST) -> float | None:
    """Evaluate a tiny arithmetic-only numeric AST; never eval user expressions."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = float(node.value)
        return value if math.isfinite(value) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        val = _num(node.operand)
        if val is None:
            return None
        return -val if isinstance(node.op, ast.USub) else val
    if isinstance(node, ast.BinOp):
        left, right = _num(node.left), _num(node.right)
        if left is None or right is None:
            return None
        try:
            if isinstance(node.op, ast.Add): value = left + right
            elif isinstance(node.op, ast.Sub): value = left - right
            elif isinstance(node.op, ast.Mult): value = left * right
            elif isinstance(node.op, ast.Div): value = left / right
            elif isinstance(node.op, ast.Pow) and abs(right) <= 8: value = left ** right
            else: return None
        except (ZeroDivisionError, OverflowError, ValueError):
            return None
        return float(value) if math.isfinite(value) else None
    return None


def _num_resolved(node: ast.AST, assignments: dict[str, ast.AST], seen: set[str] | None = None, depth: int = 0) -> float | None:
    """Resolve numeric constants through simple assignments, never evaluate Python."""
    seen = set() if seen is None else seen
    if depth > 40:
        return None
    if isinstance(node, ast.Name):
        if node.id in seen or node.id not in assignments:
            return None
        seen.add(node.id)
        return _num_resolved(assignments[node.id], assignments, seen, depth + 1)
    if isinstance(node, ast.Constant):
        return _num(node)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _num_resolved(node.operand, assignments, seen, depth + 1)
        if value is None:
            return None
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left = _num_resolved(node.left, assignments, set(seen), depth + 1)
        right = _num_resolved(node.right, assignments, set(seen), depth + 1)
        if left is None or right is None:
            return None
        try:
            if isinstance(node.op, ast.Add): value = left + right
            elif isinstance(node.op, ast.Sub): value = left - right
            elif isinstance(node.op, ast.Mult): value = left * right
            elif isinstance(node.op, ast.Div): value = left / right
            elif isinstance(node.op, ast.Pow) and abs(right) <= 8: value = left ** right
            else: return None
        except (ZeroDivisionError, OverflowError, ValueError):
            return None
        return float(value) if math.isfinite(value) else None
    return None


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    result: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            result[child] = parent
    return result


def _assignments(tree: ast.AST) -> dict[str, ast.AST]:
    result: dict[str, ast.AST] = {}
    nodes = sorted(
        (n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AnnAssign))),
        key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
    )
    for stmt in nodes:
        value = stmt.value
        if value is None:
            continue
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        for target in targets:
            if isinstance(target, ast.Name):
                result[target.id] = value
    return result


def _resolve(expr: ast.AST, assignments: dict[str, ast.AST], names=None, seen=None, calls=None, depth=0):
    names = [] if names is None else names
    seen = set() if seen is None else seen
    calls = [] if calls is None else calls
    if depth > 80:
        return calls, names
    if isinstance(expr, ast.Name):
        if expr.id in assignments and expr.id not in seen:
            seen.add(expr.id)
            names.append(expr.id)
            _resolve(assignments[expr.id], assignments, names, seen, calls, depth + 1)
        return calls, names
    if isinstance(expr, ast.Call):
        calls.append(expr)
        if isinstance(expr.func, ast.Attribute):
            _resolve(expr.func.value, assignments, names, seen, calls, depth + 1)
        for arg in expr.args:
            _resolve(arg, assignments, names, seen, calls, depth + 1)
        for kw in expr.keywords:
            _resolve(kw.value, assignments, names, seen, calls, depth + 1)
        return calls, names
    if isinstance(expr, ast.Attribute):
        _resolve(expr.value, assignments, names, seen, calls, depth + 1)
    return calls, names


def _span(source: str, node: ast.AST) -> tuple[int, int]:
    lines = source.splitlines(keepends=True)

    def char_col(line_no: int, byte_col: int) -> int:
        line = lines[line_no - 1]
        return len(line.encode("utf-8")[:byte_col].decode("utf-8"))

    start = sum(len(line) for line in lines[: node.lineno - 1]) + char_col(node.lineno, node.col_offset)
    end = sum(len(line) for line in lines[: node.end_lineno - 1]) + char_col(node.end_lineno, node.end_col_offset)
    return start, end


def _workplane(calls: list[ast.Call]) -> tuple[str | None, tuple[float, float] | None]:
    for node in calls:
        if _method(node) != "Workplane":
            continue
        if len(node.args) != 1 or any(kw.arg != "origin" for kw in node.keywords):
            raise ValueError("Workplane() должен иметь одну строку плоскости и, при необходимости, только origin=(x,y,z).")
        arg = node.args[0]
        if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
            continue
        plane = arg.value.upper()
        origin = (0.0, 0.0)
        for kw in node.keywords:
            if kw.arg == "origin" and isinstance(kw.value, (ast.Tuple, ast.List)) and len(kw.value.elts) == 3:
                vals = [_num(v) for v in kw.value.elts]
                if any(v is None for v in vals):
                    return plane, None
                if plane == "XY":
                    origin = (float(vals[0]), float(vals[1]))
                elif plane == "YZ":
                    origin = (float(vals[1]), float(vals[2]))
                elif plane == "XZ":
                    origin = (float(vals[0]), float(vals[2]))
        return plane, origin
    return None, None


def _center(calls: list[ast.Call], origin: tuple[float, float] | None) -> tuple[float, float] | None:
    result = origin or (0.0, 0.0)
    centers = [c for c in calls if _method(c) == "center"]
    if len(centers) > 1:
        return None
    if centers:
        c = centers[0]
        if len(c.args) != 2 or c.keywords:
            return None
        vals = [_num(a) for a in c.args]
        if any(v is None for v in vals):
            return None
        result = (result[0] + float(vals[0]), result[1] + float(vals[1]))
    return result


def _inside_cut(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    current = node
    while current in parents:
        current = parents[current]
        if _method(current) in {"cut", "cutBlind", "cutThruAll"}:
            return True
    return False


def inspect_source(code: str) -> dict[str, Any]:
    """Return AST-only feature inventory and explain the supported family boundary."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"parse_ok": False, "error": f"Строка {exc.lineno}: {exc.msg}", "optimization_family": None}

    assignments = _assignments(tree)
    parents = _parents(tree)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    cuts = [n for n in calls if _method(n) in {"cut", "cutBlind", "cutThruAll"}]
    feature_counts: dict[str, int] = {}
    for n in calls:
        m = _method(n)
        if m:
            feature_counts[m] = feature_counts.get(m, 0) + 1

    profiles: list[dict[str, Any]] = []
    unique: set[int] = set()
    for cut in cuts:
        cut_name = _method(cut)
        if cut_name == "cut":
            operands = list(cut.args)
        elif isinstance(cut.func, ast.Attribute):
            # cutBlind/cutThruAll sketches are chained on the receiver, not
            # passed as positional arguments like cut(tool).
            operands = [cut.func.value]
        else:
            operands = []
        for operand in operands:
            resolved, names = _resolve(operand, assignments)
            plane, origin = _workplane(resolved)
            extrusions = [_num(c.args[0]) for c in resolved if _method(c) == "extrude" and c.args]
            for call in resolved:
                m = _method(call)
                if m not in {"circle", "rect", "slot2D", "ellipse", "polygon", "polyline", "spline"} or id(call) in unique:
                    continue
                unique.add(id(call))
                args = [_num(v) for v in call.args]
                center = _center(resolved, origin)
                profiles.append({
                    "type": m,
                    "line": call.lineno,
                    "plane": plane,
                    "center_local_global": list(center) if center is not None else None,
                    "literal_args": args,
                    "all_args_literal": all(v is not None for v in args),
                    "extrusion_mm": next((float(v) for v in extrusions if v is not None), None),
                    "via_variable": isinstance(operand, ast.Name),
                    "variable_chain": names[:20],
                    "in_cut": True,
                })

    boxes = [c for c in calls if _method(c) == "box"]
    report = {
        "parse_ok": True,
        "cut_operations": len(cuts),
        "feature_counts": feature_counts,
        "profiles_in_cuts": profiles,
        "profile_count": len(profiles),
        "profile_types": sorted({p["type"] for p in profiles}),
        "workplanes": sorted({p["plane"] for p in profiles if p["plane"]}),
        "box_count": len(boxes),
        "potentially_parameterizable_rectangular_beam": False,
        "limits": [
            "Автоматическая оптимизация произвольной топологии не выполняется.",
            "Для автоматической параметризации в CADio 0.4.1 поддержан ограниченный шаблон: один центрированный box на XY и прямоугольные сквозные вырезы rect().",
        ],
    }

    try:
        model = extract_rectangular_beam(code, validate=False)
        report["potentially_parameterizable_rectangular_beam"] = True
        report["rectangular_beam"] = model.public()
        report["recommendation"] = "Обнаружен поддерживаемый шаблон прямоугольной балки с прямоугольными полостями; можно построить задачу с фиксированной площадью полостей."
    except ValueError as exc:
        report["recommendation"] = str(exc)
    return report


def extract_rectangular_beam(code: str, *, validate: bool = True) -> RectangularBeamModel:
    """Extract only a deliberately narrow, auditable beam family from CadQuery AST."""
    if validate:
        validate_source(code)
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ValueError(f"Синтаксическая ошибка в строке {exc.lineno}: {exc.msg}") from exc
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assignments = _assignments(tree)

    method_names = {_method(n) for n in calls if _method(n)}
    allowed_methods = {"Workplane", "box", "rect", "extrude", "center", "cut"}
    unexpected = sorted(method_names - allowed_methods)
    if unexpected:
        raise ValueError("В коде есть дополнительные CAD-операции, которые текущая параметризация не сохраняет: " + ", ".join(unexpected) + ".")

    boxes = [n for n in calls if _method(n) == "box"]
    if len(boxes) != 1:
        raise ValueError(f"Для текущего семейства нужна ровно одна внешняя операция box(); обнаружено: {len(boxes)}.")
    box = boxes[0]
    unsupported_box_keywords = [kw.arg for kw in box.keywords if kw.arg != "centered"]
    if len(box.args) < 3 or unsupported_box_keywords:
        raise ValueError("Внешний box() должен иметь три числовых позиционных размера; допустим только centered=True.")
    for kw in box.keywords:
        if kw.arg == "centered" and not (isinstance(kw.value, ast.Constant) and kw.value.value is True):
            raise ValueError("Внешний box() должен оставаться центрированным.")
    dims = [_num_resolved(arg, assignments) for arg in box.args[:3]]
    if any(v is None or v <= 0 for v in dims):
        raise ValueError("Размеры внешнего box() должны быть положительными числовыми литералами.")
    if len(box.args) != 3:
        raise ValueError("Внешний box() должен иметь ровно три аргумента: width, height, length.")

    # Require a centered XY workplane immediately upstream of box().
    base_calls: list[ast.Call] = []
    if isinstance(box.func, ast.Attribute):
        _resolve(box.func.value, assignments, calls=base_calls)
    plane, origin = _workplane(base_calls)
    if plane != "XY" or origin not in {(0.0, 0.0), None}:
        raise ValueError("Внешняя балка должна строиться на центрированной плоскости XY.")
    for kw in box.keywords:
        if kw.arg == "centered" and isinstance(kw.value, ast.Constant) and kw.value.value is not True:
            raise ValueError("Внешний box() должен быть центрирован относительно начала координат.")

    cut_calls = [n for n in calls if _method(n) == "cut"]
    all_cut_style_calls = [n for n in calls if _method(n) in {"cutBlind", "cutThruAll"}]
    if all_cut_style_calls:
        raise ValueError("Поддерживается только отдельный сквозной инструмент в cut(tool); cutBlind()/cutThruAll() требуют другой карты глубины и плоскости.")

    void_calls: list[tuple[ast.Call, list[str], list[ast.Call]]] = []
    seen: set[int] = set()
    expected_call_ids: set[int] = set(id(n) for n in base_calls)
    expected_call_ids.add(id(box))
    for cut in cut_calls:
        if cut.keywords or len(cut.args) != 1:
            raise ValueError("Каждая операция cut() должна иметь ровно один инструмент и не иметь keyword-аргументов.")
        expected_call_ids.add(id(cut))
        operand = cut.args[0]
        resolved, names = _resolve(operand, assignments)
        expected_call_ids.update(id(n) for n in resolved)
        rects = [node for node in resolved if _method(node) == "rect"]
        other_profiles = [node for node in resolved if _method(node) in {
            "circle", "slot2D", "ellipse", "polygon", "polyline", "spline"
        }]
        if other_profiles:
            kinds = sorted({_method(node) or "unknown" for node in other_profiles})
            raise ValueError("Поддерживаются только прямоугольные rect()-полости; обнаружены типы: " + ", ".join(kinds) + ".")
        if len(rects) != 1:
            raise ValueError("Для каждой операции cut() требуется ровно один прямоугольный rect()-профиль в инструменте.")
        rect = rects[0]
        if id(rect) not in seen:
            seen.add(id(rect))
            void_calls.append((rect, names, resolved))
    if not void_calls:
        raise ValueError("В аргументах cut() не найдены прямоугольные профили rect().")

    # Prove that every CAD operation in the source is represented by the
    # semantic map. This prevents silently dropping unrelated features when
    # the canonical parametric model is regenerated.
    all_method_calls = {id(n) for n in calls if _method(n) is not None}
    if all_method_calls != expected_call_ids:
        extra_count = len(all_method_calls - expected_call_ids)
        raise ValueError(f"В исходном коде найдено {extra_count} CAD-вызов(ов), не вошедших в параметрическую карту; автоматическая перепись остановлена.")

    all_profile_calls = {id(n) for n in calls if _method(n) in {"circle", "rect", "slot2D", "ellipse", "polygon", "polyline", "spline"}}
    if all_profile_calls != seen:
        raise ValueError("Найдены профили вне распознанных прямоугольных полостей; нельзя гарантировать сохранение всей геометрии.")

    voids: list[RectVoid] = []
    for index, (rect, names, resolved) in enumerate(sorted(void_calls, key=lambda x: (x[0].lineno, x[0].col_offset))):
        if len(rect.args) != 2 or rect.keywords:
            raise ValueError(f"Полость {index}: rect() должен содержать ровно два числовых позиционных аргумента.")
        w, h = (_num_resolved(a, assignments) for a in rect.args)
        if w is None or h is None or w <= 0 or h <= 0:
            raise ValueError(f"Полость {index}: размеры rect() должны быть положительными числовыми литералами.")
        wp_plane, origin = _workplane(resolved)
        if wp_plane != "XY":
            raise ValueError(f"Полость {index}: поддерживается только плоскость XY, обнаружено {wp_plane!r}.")
        center = _center(resolved, origin)
        if center is None:
            raise ValueError(f"Полость {index}: центр должен задаваться числовым .center(x,y) или известным origin.")
        extrudes = [c for c in resolved if _method(c) == "extrude"]
        if len(extrudes) != 1 or len(extrudes[0].args) != 1:
            raise ValueError(f"Полость {index}: требуется одна операция extrude(число).")
        if any(kw.arg != "both" for kw in extrudes[0].keywords):
            raise ValueError(f"Полость {index}: поддерживается только keyword both=... в extrude().")
        for kw in extrudes[0].keywords:
            if not isinstance(kw.value, ast.Constant) or type(kw.value.value) not in (bool, int) or kw.value.value not in (0, 1, False, True):
                raise ValueError(f"Полость {index}: extrude(both=...) должен быть True или False.")
        ext = _num_resolved(extrudes[0].args[0], assignments)
        if ext is None or ext <= 0:
            raise ValueError(f"Полость {index}: длина extrude должна быть положительным числом.")
        # Explicit transforms would require a more general semantic frame.
        for transform in {"rotate", "translate", "mirror", "scale", "revolve", "sweep", "loft"}:
            if any(_method(c) == transform for c in resolved):
                raise ValueError(f"Полость {index}: операция {transform}() требует отдельной карты координат.")
        voids.append(RectVoid(
            index=index,
            width_mm=float(w), height_mm=float(h), area_mm2=float(w * h),
            center_x_mm=float(center[0]), center_y_mm=float(center[1]),
            plane=wp_plane, extrusion_mm=float(ext),
            width_span=_span(code, rect.args[0]), height_span=_span(code, rect.args[1]),
            line=rect.lineno, variable_chain=names[:20],
        ))

    b, h, length = (float(v) for v in dims)
    if any(v.extrusion_mm < length for v in voids):
        raise ValueError("Не все прямоугольные вырезы имеют extrude() не короче длины балки; сквозность не подтверждена.")
    return RectangularBeamModel(width_mm=b, height_mm=h, length_mm=length, voids=voids, source=code)
